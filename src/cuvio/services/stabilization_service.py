"""Video stabilisation: motion analysis (OpenCV) and render filters (V0.7.0).

Analysis decodes the clip's source range once, small and in grey, measures
the camera motion between frames and stores it in a cache file.  Rendering
(preview and export alike) reads that file, follows a smoothed camera path and
sends one correction per frame to a rotate + crop pair through ``sendcmd``.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

from cuvio.services.hardware_profile import decode_hwaccel_arguments
from cuvio.core.exceptions import AnalysisCancelled, AnalysisError
from cuvio.core.models import MediaAsset, TimelineClip
from cuvio.engines.ai.stabilization import (
    STABILIZE_MODES,
    MotionAnalysis,
    StabilizationPlan,
    automatic_zoom,
    command_lines,
    render_filters,
    stabilization_plan,
)
from cuvio.infrastructure.ffmpeg_tools import FFmpegTools, spawn_ffmpeg_process
from cuvio.services.diagnostic_service import diagnostic_log

ANALYSIS_WIDTH = 480
RANGE_MARGIN_US = 1_000_000
_SHOWINFO = re.compile(rb"n:\s*(\d+)\s+pts:\s*-?\d+\s+pts_time:(-?[0-9.]+).*?\ss:(\d+)x(\d+)")

_memory_lock = threading.Lock()
_analysis_memory: dict[str, MotionAnalysis] = {}
_plan_memory: dict[tuple[str, str, float], StabilizationPlan] = {}
_warned_missing: set[str] = set()


def default_cache_root() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
        return base / "Cuvio" / "AI" / "Stabilisation"
    return Path.home() / ".cache" / "Cuvio" / "ai" / "stabilisation"


def analysis_range(clip: TimelineClip, media: MediaAsset) -> tuple[int, int]:
    """Source range analysed for a clip: the clip plus one second each side."""

    start = max(0, int(clip.source_in_us) - RANGE_MARGIN_US)
    end = int(clip.source_out_us) + RANGE_MARGIN_US
    if media.duration_us > 0:
        end = min(end, int(media.duration_us))
    return start, max(start + 1, end)


def _escape_filter_path(value: str) -> str:
    normalized = str(value).replace("\\", "/")
    return normalized.replace(":", "\\:").replace("'", "\\'\\''")


def _instance_name(text: str) -> str:
    return "stab" + re.sub(r"[^A-Za-z0-9]", "", str(text))[:24]


class StabilizationService:
    CACHE_VERSION = "cutdeck-stabilisation-v2"

    def __init__(
        self,
        tools: FFmpegTools | None = None,
        cache_root: str | Path | None = None,
    ) -> None:
        self.tools = tools or FFmpegTools.locate()
        self.cache_root = Path(cache_root) if cache_root is not None else default_cache_root()
        self._process_lock = threading.Lock()
        self._active_process: subprocess.Popen[bytes] | None = None

    # ------------------------------------------------------------- cache
    def cache_key(self, media: MediaAsset, start_us: int, end_us: int) -> str:
        source = Path(media.source_path).resolve()
        try:
            stat = source.stat()
            identity = f"{source}|{stat.st_size}|{stat.st_mtime_ns}"
        except OSError:
            identity = f"{source}|missing"
        signature = f"{self.CACHE_VERSION}|{identity}|{int(start_us)}|{int(end_us)}"
        return hashlib.sha256(signature.encode("utf-8")).hexdigest()[:40]

    def path_for_key(self, key: str) -> Path:
        return self.cache_root / f"{key}.motion.json"

    def load_analysis(self, key: str) -> MotionAnalysis | None:
        """The analysis is found by its key (stored on the clip), never by the
        media path: the preview may read a proxy file instead of the source."""

        if not key:
            return None
        path = self.path_for_key(key)
        key = str(path)
        with _memory_lock:
            cached = _analysis_memory.get(key)
        if cached is not None:
            return cached
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if payload.get("cache_version") != self.CACHE_VERSION:
                return None
            analysis = MotionAnalysis.from_dict(payload["analysis"])
        except (OSError, ValueError, KeyError, TypeError):
            return None
        with _memory_lock:
            _analysis_memory[key] = analysis
        return analysis

    def _write_analysis(self, path: Path, analysis: MotionAnalysis) -> None:
        temporary = path.with_suffix(path.suffix + ".tmp")
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_text(
            json.dumps(
                {"cache_version": self.CACHE_VERSION, "analysis": analysis.to_dict()},
                separators=(",", ":"),
            ),
            encoding="utf-8",
        )
        os.replace(temporary, path)
        with _memory_lock:
            _analysis_memory[str(path)] = analysis

    # ---------------------------------------------------------- analysis
    def analyze(
        self,
        media: MediaAsset,
        clip: TimelineClip,
        *,
        progress: Callable[[int], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> tuple[MotionAnalysis, str]:
        """Return (analysis, cache key); cached when possible."""

        report = progress or (lambda _value: None)
        cancelled = cancel_event or threading.Event()
        if not media.has_video or media.is_image or clip.is_freeze_frame:
            raise AnalysisError("La stabilisation demande un clip vidéo.")
        if not media.is_online:
            raise AnalysisError(f"Le fichier source est introuvable : {media.filename}")
        if not self.tools.ffmpeg:
            raise AnalysisError("FFmpeg est introuvable. Relancez INSTALLER_CUVIO.bat.")
        start_us, end_us = analysis_range(clip, media)
        key = self.cache_key(media, start_us, end_us)
        cached = self.load_analysis(key)
        if cached is not None:
            report(100)
            diagnostic_log("stabilization_cache_hit", clip_id=clip.id, frames=len(cached.times_us))
            return cached, key
        try:
            import cv2  # type: ignore  # noqa: F401
            import numpy  # type: ignore  # noqa: F401
        except (ImportError, OSError) as exc:
            diagnostic_log("stabilization_dependency_missing", level="WARNING", error=repr(exc))
            raise AnalysisError(
                "OpenCV est indisponible : relancez INSTALLER_CUVIO.bat."
            ) from exc

        started = time.monotonic()
        diagnostic_log(
            "stabilization_analysis_start", clip_id=clip.id, media=media.filename,
            start_us=start_us, end_us=end_us,
        )
        try:
            analysis = self._decode_and_measure(
                media, start_us, end_us, hardware=True, progress=report, cancel_event=cancelled
            )
        except AnalysisError:
            if cancelled.is_set():
                raise
            diagnostic_log("stabilization_hardware_fallback", clip_id=clip.id)
            analysis = self._decode_and_measure(
                media, start_us, end_us, hardware=False, progress=report, cancel_event=cancelled
            )
        self._write_analysis(self.path_for_key(key), analysis)
        report(100)
        diagnostic_log(
            "stabilization_analysis_complete",
            clip_id=clip.id,
            frames=len(analysis.times_us),
            size=[analysis.width, analysis.height],
            shake_percent=round(analysis.shake_score(), 3),
            duration_ms=round((time.monotonic() - started) * 1000),
        )
        return analysis, key

    def _command(self, media: MediaAsset, start_us: int, end_us: int, hardware: bool) -> list[str]:
        command = [self.tools.ffmpeg, "-hide_banner", "-loglevel", "info", "-nostdin"]
        if hardware:
            command.extend(decode_hwaccel_arguments(media.video_codec))
        command.extend([
            "-ss", f"{start_us / 1_000_000:.6f}",
            "-t", f"{(end_us - start_us) / 1_000_000:.6f}",
            "-i", str(media.source_path),
            "-an", "-sn",
            "-vf", f"scale={ANALYSIS_WIDTH}:-2:flags=area,format=gray,showinfo",
            "-fps_mode", "passthrough",
            "-pix_fmt", "gray", "-f", "rawvideo", "pipe:1",
        ])
        return command

    def _decode_and_measure(
        self,
        media: MediaAsset,
        start_us: int,
        end_us: int,
        *,
        hardware: bool,
        progress: Callable[[int], None],
        cancel_event: threading.Event,
    ) -> MotionAnalysis:
        import cv2  # type: ignore
        import numpy as np  # type: ignore

        command = self._command(media, start_us, end_us, hardware)
        try:
            process = spawn_ffmpeg_process(command)
        except OSError as exc:
            raise AnalysisError(f"Impossible de lancer l’analyse : {exc}") from exc
        with self._process_lock:
            self._active_process = process
        frame_info: dict[int, tuple[float, int, int]] = {}
        size_ready = threading.Event()
        tail: list[bytes] = []

        def drain() -> None:
            assert process.stderr is not None
            for line in iter(process.stderr.readline, b""):
                match = _SHOWINFO.search(line)
                if match:
                    index = int(match.group(1))
                    frame_info[index] = (
                        float(match.group(2)), int(match.group(3)), int(match.group(4))
                    )
                    size_ready.set()
                else:
                    tail.append(line)
                    del tail[:-20]
            size_ready.set()

        reader = threading.Thread(target=drain, daemon=True)
        reader.start()
        duration = max(1, end_us - start_us)
        dx: list[float] = []
        dy: list[float] = []
        da: list[float] = []
        width = height = 0
        try:
            while not size_ready.wait(0.2):
                if cancel_event.is_set():
                    raise AnalysisCancelled()
            if not frame_info:
                raise AnalysisError(_failure(tail))
            _pts, width, height = frame_info[min(frame_info)]
            frame_size = width * height
            centre = np.array([width / 2.0, height / 2.0], dtype=np.float32)
            previous = None
            assert process.stdout is not None
            while True:
                if cancel_event.is_set():
                    raise AnalysisCancelled()
                data = _read_exactly(process.stdout, frame_size)
                if len(data) < frame_size:
                    break
                gray = np.frombuffer(data, dtype=np.uint8).reshape(height, width)
                if previous is None:
                    dx.append(0.0)
                    dy.append(0.0)
                    da.append(0.0)
                else:
                    motion = _frame_motion(cv2, np, previous, gray, centre)
                    dx.append(motion[0])
                    dy.append(motion[1])
                    da.append(motion[2])
                previous = gray
                info = frame_info.get(len(dx) - 1)
                if info is not None:
                    progress(min(96, 3 + round(info[0] * 1_000_000 / duration * 93)))
            code = process.wait(timeout=15)
            reader.join(timeout=5)
            if cancel_event.is_set():
                raise AnalysisCancelled()
            if code != 0 or len(dx) < 2:
                raise AnalysisError(_failure(tail))
        finally:
            if process.poll() is None:
                try:
                    process.kill()
                    process.wait(timeout=2)
                except (OSError, subprocess.SubprocessError):
                    pass
            reader.join(timeout=1)
            for stream in (process.stdout, process.stderr):
                if stream is not None:
                    stream.close()
            with self._process_lock:
                if self._active_process is process:
                    self._active_process = None
        count = len(dx)
        times = []
        interval = None
        for index in range(count):
            info = frame_info.get(index)
            if info is not None:
                times.append(start_us + round(info[0] * 1_000_000))
            else:
                if interval is None:
                    known = sorted(value[0] for value in frame_info.values())
                    steps = [b - a for a, b in zip(known, known[1:]) if b > a]
                    interval = (sorted(steps)[len(steps) // 2] if steps else 1 / 30) * 1_000_000
                times.append((times[-1] if times else start_us) + round(interval))
        for index in range(1, count):  # strictly increasing
            if times[index] <= times[index - 1]:
                times[index] = times[index - 1] + 1
        return MotionAnalysis(width, height, tuple(times), tuple(dx), tuple(dy), tuple(da))

    def cancel(self) -> None:
        with self._process_lock:
            process = self._active_process
        if process is not None and process.poll() is None:
            try:
                process.terminate()
            except OSError:
                pass

    # ------------------------------------------------------------ render
    def plan_for(self, clip: TimelineClip, media: MediaAsset) -> StabilizationPlan | None:
        mode = clip.stabilize_mode
        if mode not in STABILIZE_MODES or clip.is_freeze_frame or media.is_image:
            return None
        if not clip.stabilize_key:
            return None
        path = str(self.path_for_key(clip.stabilize_key))
        key = (path, mode, round(float(clip.stabilize_zoom), 4))
        with _memory_lock:
            plan = _plan_memory.get(key)
        if plan is not None:
            return plan
        analysis = self.load_analysis(clip.stabilize_key)
        if analysis is None:
            if path not in _warned_missing:
                _warned_missing.add(path)
                diagnostic_log("stabilization_analysis_missing", level="WARNING", clip_id=clip.id)
            return None
        plan = stabilization_plan(analysis, mode, clip.stabilize_zoom)
        with _memory_lock:
            if len(_plan_memory) > 32:
                _plan_memory.clear()
            _plan_memory[key] = plan
        return plan

    def filters_for(
        self, clip: TimelineClip, media: MediaAsset, *, seek_start_us: int, name: str
    ) -> list[str]:
        """Filters for a clip input opened with ``-ss seek_start_us``."""

        try:
            plan = self.plan_for(clip, media)
        except Exception as exc:  # noqa: BLE001 - never break playback/export
            diagnostic_log("stabilization_plan_error", level="ERROR", error=repr(exc))
            return []
        if plan is None:
            return []
        instance = _instance_name(name)
        lines = command_lines(
            plan,
            seek_start_us=int(seek_start_us),
            first_us=int(clip.source_in_us),
            last_us=int(clip.source_out_us),
            name=instance,
        )
        if not lines:
            return []
        content = "\n".join(lines) + "\n"
        digest = hashlib.sha1(content.encode("utf-8")).hexdigest()[:24]
        folder = self.cache_root / "commandes"
        target = folder / f"{digest}.cmd"
        try:
            if not target.is_file():
                folder.mkdir(parents=True, exist_ok=True)
                _prune(folder)
                temporary = target.with_suffix(".tmp")
                temporary.write_text(content, encoding="utf-8")
                os.replace(temporary, target)
        except OSError as exc:
            diagnostic_log("stabilization_command_file_error", level="ERROR", error=repr(exc))
            return []
        return render_filters(plan, _escape_filter_path(str(target)), instance)


def _estimate(cv2, np, previous, current, centre, mask):
    """Similarity transform of the tracked points, or None."""

    points = cv2.goodFeaturesToTrack(
        previous, maxCorners=220, qualityLevel=0.01, minDistance=10, blockSize=3, mask=mask
    )
    if points is None or len(points) < 8:
        return None, 0
    moved, status, _error = cv2.calcOpticalFlowPyrLK(previous, current, points, None)
    if moved is None or status is None:
        return None, 0
    keep = status.reshape(-1) == 1
    if int(keep.sum()) < 8:
        return None, 0
    before = points.reshape(-1, 2)[keep] - centre
    after = moved.reshape(-1, 2)[keep] - centre
    matrix, inliers = cv2.estimateAffinePartial2D(
        before, after, method=cv2.RANSAC, ransacReprojThreshold=2.0
    )
    if matrix is None or inliers is None:
        return None, 0
    return matrix, int(inliers.sum())


_MASKS: dict[tuple[int, int], object] = {}


def _background_mask(np, shape):
    """Frame edges only: the filmed person is usually in the middle (V0.7.2)."""

    key = (int(shape[0]), int(shape[1]))
    mask = _MASKS.get(key)
    if mask is None:
        height, width = key
        mask = np.zeros(key, dtype=np.uint8)
        mask[:, : int(width * 0.22)] = 255
        mask[:, int(width * 0.75):] = 255
        mask[: int(height * 0.18), :] = 255
        _MASKS[key] = mask
    return mask


def _frame_motion(cv2, np, previous, current, centre) -> tuple[float, float, float]:
    # V0.7.2: the camera motion is read on the background (frame edges) so the
    # movements of the filmed person do not pollute it; whole frame if the
    # edges have too few details.
    matrix, count = _estimate(cv2, np, previous, current, centre, _background_mask(np, previous.shape))
    if matrix is None or count < 12:
        matrix, _count = _estimate(cv2, np, previous, current, centre, None)
    if matrix is None:
        return 0.0, 0.0, 0.0
    angle = math.atan2(float(matrix[1, 0]), float(matrix[0, 0]))
    shift_x, shift_y = float(matrix[0, 2]), float(matrix[1, 2])
    # A scene cut or a huge jump is not shake: ignore it.
    if abs(shift_x) > previous.shape[1] * 0.25 or abs(shift_y) > previous.shape[0] * 0.25:
        return 0.0, 0.0, 0.0
    if abs(angle) > 0.2:
        angle = 0.0
    return shift_x, shift_y, angle


def _failure(tail: list[bytes]) -> str:
    detail = b"".join(tail).decode("utf-8", errors="replace").strip()
    last = detail.splitlines()[-1] if detail else ""
    return f"Impossible d’analyser le mouvement : {last or 'le décodage vidéo a échoué'}"


def _read_exactly(stream, size: int) -> bytes:
    buffer = bytearray()
    while len(buffer) < size:
        chunk = stream.read(size - len(buffer))
        if not chunk:
            break
        buffer.extend(chunk)
    return bytes(buffer)


def _prune(folder: Path, keep_seconds: float = 3 * 24 * 3600) -> None:
    limit = time.time() - keep_seconds
    try:
        for item in folder.glob("*.cmd"):
            if item.stat().st_mtime < limit:
                item.unlink(missing_ok=True)
    except OSError:
        pass


_SHARED: StabilizationService | None = None


def shared_service() -> StabilizationService:
    global _SHARED
    if _SHARED is None:
        _SHARED = StabilizationService()
    return _SHARED


# Clips shown « before » (without stabilisation) in the viewer only.
PREVIEW_BYPASS: set[str] = set()


def stabilization_filters(
    clip: TimelineClip,
    media: MediaAsset,
    *,
    seek_start_us: int,
    name: str,
    preview: bool = False,
) -> list[str]:
    """Shortcut used by the preview and export graphs."""

    if not getattr(clip, "stabilize_mode", ""):
        return []
    if preview and clip.id in PREVIEW_BYPASS:
        return []
    return shared_service().filters_for(clip, media, seek_start_us=seek_start_us, name=name)


__all__ = [
    "PREVIEW_BYPASS",
    "StabilizationService",
    "analysis_range",
    "automatic_zoom",
    "default_cache_root",
    "shared_service",
    "stabilization_filters",
]
