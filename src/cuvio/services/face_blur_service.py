"""Face detection, face tracks and face-blur render filters (V0.8.0).

Analysis decodes the clip's source range once (about 10 images per second,
640 px), detects faces with OpenCV (YuNet model, Haar cascade as a fallback),
links them into tracks and stores everything, thumbnails included, in a cache
folder.  Rendering (preview and export alike) reads that file and blurs the
tracks chosen on the clip through ``sendcmd``-driven crop/overlay pairs.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

from cuvio.core.exceptions import AnalysisCancelled, AnalysisError
from cuvio.core.models import MediaAsset, TimelineClip
from cuvio.engines.ai.face_blur import (
    BLUR_STYLES,
    FaceAnalysis,
    FaceSample,
    active_spans,
    blur_windows,
    build_tracks,
    command_lines,
    render_filters,
    suppress_nested,
    _iou,
)
from cuvio.infrastructure.ffmpeg_tools import FFmpegTools, spawn_ffmpeg_process
from cuvio.services.analysis_source import analysis_input
from cuvio.services.diagnostic_service import diagnostic_log

ANALYSIS_SIZE = 640
SAMPLE_FPS = 10
RANGE_MARGIN_US = 2_000_000
YUNET_FILE = "face_detection_yunet_2023mar.onnx"
SFACE_FILE = "face_recognition_sface_2021dec_int8.onnx"
# Faces narrower than this (analysis pixels) give unreliable signatures.
SIGNATURE_MIN_WIDTH = 22
_SHOWINFO = re.compile(rb"n:\s*(\d+)\s+pts:\s*-?\d+\s+pts_time:(-?[0-9.]+).*?\ss:(\d+)x(\d+)")

_memory_lock = threading.Lock()
_analysis_memory: dict[str, FaceAnalysis] = {}
_warned_missing: set[str] = set()


def analysis_time_skew_us(analysis_fps: float, source_fps: float) -> int:
    """Écart moyen entre l'image réellement analysée et l'horodatage de sa case ``fps``."""

    if analysis_fps <= 0 or source_fps <= analysis_fps:
        return 0
    return int(round(0.5e6 * (1.0 / analysis_fps - 1.0 / source_fps)))


def default_cache_root() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
        return base / "Cuvio" / "AI" / "Visages"
    return Path.home() / ".cache" / "Cuvio" / "ai" / "visages"


def model_path(name: str = YUNET_FILE) -> Path:
    from cuvio.services.bundled_fonts import resource_root

    return resource_root() / "models" / name


def analysis_range(clip: TimelineClip, media: MediaAsset) -> tuple[int, int]:
    start = max(0, int(clip.source_in_us) - RANGE_MARGIN_US)
    end = int(clip.source_out_us) + RANGE_MARGIN_US
    if media.duration_us > 0:
        end = min(end, int(media.duration_us))
    return start, max(start + 1, end)


def _escape_filter_path(value: str) -> str:
    normalized = str(value).replace("\\", "/")
    return normalized.replace(":", "\\:").replace("'", "\\'\\''")


def _instance_name(text: str) -> str:
    return "fb" + re.sub(r"[^A-Za-z0-9]", "", str(text))[:24]


class _Detector:
    """YuNet when available (faces of profile, small faces), Haar otherwise."""

    def __init__(self, cv2, width: int, height: int) -> None:
        self.cv2 = cv2
        self.name = ""
        self._yunet = None
        self._haar = None
        self._recognizer = None
        path = model_path()
        if hasattr(cv2, "FaceDetectorYN") and path.is_file():
            try:
                self._yunet = cv2.FaceDetectorYN.create(str(path), "", (width, height), 0.6, 0.3, 5000)
                self.name = "yunet"
            except Exception as exc:  # noqa: BLE001 - OpenCV build without DNN
                diagnostic_log("face_detector_yunet_failed", level="WARNING", error=repr(exc))
                self._yunet = None
        recognizer_path = model_path(SFACE_FILE)
        if self._yunet is not None and hasattr(cv2, "FaceRecognizerSF") and recognizer_path.is_file():
            try:
                self._recognizer = cv2.FaceRecognizerSF.create(str(recognizer_path), "")
                self.name = "yunet+sface"
            except Exception as exc:  # noqa: BLE001 - people simply not grouped
                diagnostic_log("face_recognizer_failed", level="WARNING", error=repr(exc))
                self._recognizer = None
        if self._yunet is None:
            cascade = Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"
            self._haar = cv2.CascadeClassifier(str(cascade))
            if self._haar.empty():
                raise AnalysisError("Le détecteur de visages OpenCV est introuvable.")
            self.name = "haar"

    def detect(self, frame, width: int, height: int, signatures: bool = True,
               steady: list[FaceSample] | None = None) -> list[tuple[FaceSample, object]]:
        """(sample, face signature or None) for every face of one image.

        ``signatures=False`` skips the (slower) recognition only for faces
        that sit still on a face of the previous image (``steady``): a face
        that moved, appeared or may have changed person is always recognised.
        """

        found: list[tuple[float, float, float, float, float, object]] = []
        if self._yunet is not None:
            _ok, faces = self._yunet.detect(frame)
            if faces is not None:
                for row in faces:
                    found.append((float(row[0]), float(row[1]), float(row[2]),
                                  float(row[3]), float(row[-1]), row))
        else:
            gray = self.cv2.equalizeHist(self.cv2.cvtColor(frame, self.cv2.COLOR_BGR2GRAY))
            boxes = self._haar.detectMultiScale(
                gray, scaleFactor=1.1, minNeighbors=5,
                minSize=(max(20, width // 30), max(20, height // 30)),
            )
            for x, y, w, h in boxes:
                found.append((float(x), float(y), float(w), float(h), 0.85, None))
        items = []
        for x, y, w, h, score, row in found:
            # V0.8.1: a face cut by the edge keeps its real (unclipped) box,
            # so the blur stays centred on it.
            visible_w = min(float(width), x + w) - max(0.0, x)
            visible_h = min(float(height), y + h) - max(0.0, y)
            if visible_w < 4 or visible_h < 4:
                continue
            sample = FaceSample(0, x / width, y / height, w / width, h / height, score)
            items.append((sample, row))
        kept = suppress_nested(items)
        result = []
        for sample, row in kept:
            signature = None
            wanted = signatures or not any(_iou(sample, other) >= 0.5 for other in (steady or ()))
            if wanted and self._recognizer is not None and row is not None \
                    and sample.w * width >= SIGNATURE_MIN_WIDTH:
                try:
                    aligned = self._recognizer.alignCrop(frame, row)
                    signature = [float(v) for v in self._recognizer.feature(aligned).flatten()]
                except Exception:  # noqa: BLE001 - one bad crop is not fatal
                    signature = None
            result.append((sample, signature))
        return result


class FaceBlurService:
    CACHE_VERSION = "cutdeck-visages-v3"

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
        return self.cache_root / f"{key}.faces.json"

    def thumbnail_path(self, key: str, track_id: int) -> Path:
        return self.cache_root / "vignettes" / f"{key}_{int(track_id)}.jpg"

    def load_analysis(self, key: str) -> FaceAnalysis | None:
        if not key:
            return None
        with _memory_lock:
            cached = _analysis_memory.get(key)
        if cached is not None:
            return cached
        try:
            payload = json.loads(self.path_for_key(key).read_text(encoding="utf-8"))
            if payload.get("cache_version") != self.CACHE_VERSION:
                return None
            analysis = FaceAnalysis.from_dict(payload["analysis"])
        except (OSError, ValueError, KeyError, TypeError):
            return None
        with _memory_lock:
            if len(_analysis_memory) > 16:
                _analysis_memory.clear()
            _analysis_memory[key] = analysis
        return analysis

    def _write_analysis(self, key: str, analysis: FaceAnalysis) -> None:
        path = self.path_for_key(key)
        temporary = path.with_suffix(".tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_text(
                json.dumps({"cache_version": self.CACHE_VERSION, "analysis": analysis.to_dict()},
                           separators=(",", ":")),
                encoding="utf-8",
            )
            os.replace(temporary, path)
        except OSError as exc:
            temporary.unlink(missing_ok=True)
            diagnostic_log("face_blur_cache_write_failed", level="WARNING", error=repr(exc))
        with _memory_lock:
            _analysis_memory[key] = analysis

    # ----------------------------------------------------------- analysis
    def analyze(
        self,
        media: MediaAsset,
        clip: TimelineClip,
        *,
        progress: Callable[[int], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> tuple[FaceAnalysis, str]:
        report = progress or (lambda _value: None)
        cancelled = cancel_event or threading.Event()
        if not media.has_video or media.is_image or clip.is_freeze_frame:
            raise AnalysisError("La détection de visages demande un clip vidéo.")
        if not media.is_online:
            raise AnalysisError(f"Le fichier source est introuvable : {media.filename}")
        if not self.tools.ffmpeg:
            raise AnalysisError("FFmpeg est introuvable. Relancez INSTALLER_CUVIO.bat.")
        start_us, end_us = analysis_range(clip, media)
        key = self.cache_key(media, start_us, end_us)
        cached = self.load_analysis(key)
        if cached is not None:
            report(100)
            diagnostic_log("face_blur_cache_hit", clip_id=clip.id, tracks=len(cached.tracks))
            return cached, key
        try:
            import cv2  # type: ignore  # noqa: F401
            import numpy  # type: ignore  # noqa: F401
        except (ImportError, OSError) as exc:
            raise AnalysisError("OpenCV est indisponible : relancez INSTALLER_CUVIO.bat.") from exc
        started = time.monotonic()
        diagnostic_log("face_blur_analysis_start", clip_id=clip.id, media=media.filename,
                       start_us=start_us, end_us=end_us)
        analysis = self._decode_and_detect(media, key, start_us, end_us, report, cancelled)
        self._write_analysis(key, analysis)
        report(100)
        diagnostic_log(
            "face_blur_analysis_complete", clip_id=clip.id, detector=analysis.detector,
            size=[analysis.width, analysis.height],
            tracks=[{"id": t.track_id, "samples": len(t.samples), "score": round(t.score, 3),
                     "confident": t.confident} for t in analysis.tracks],
            duration_ms=round((time.monotonic() - started) * 1000),
        )
        return analysis, key

    def _command(self, media: MediaAsset, start_us: int, end_us: int,
                 hardware: bool | None = None) -> list[str]:
        size = ANALYSIS_SIZE
        # V0.8.3.1 : proxy d'aperçu ou décodage matériel pour les sources lourdes (4K HEVC).
        source = analysis_input(media, size)
        return [
            self.tools.ffmpeg, "-hide_banner", "-loglevel", "info", "-nostdin",
            "-ss", f"{start_us / 1_000_000:.6f}",
            "-t", f"{(end_us - start_us) / 1_000_000:.6f}",
            *source.input_args(hardware),
            "-an", "-sn",
            "-vf", (
                f"fps={SAMPLE_FPS},"
                f"scale='if(gte(iw,ih),{size},-2)':'if(gte(iw,ih),-2,{size})':flags=area,"
                "showinfo"
            ),
            "-pix_fmt", "bgr24", "-f", "rawvideo", "pipe:1",
        ]

    def _decode_and_detect(
        self,
        media: MediaAsset,
        key: str,
        start_us: int,
        end_us: int,
        progress: Callable[[int], None],
        cancel_event: threading.Event,
    ) -> FaceAnalysis:
        source = analysis_input(media, ANALYSIS_SIZE)
        diagnostic_log("face_analysis_source", proxy=source.proxy, hardware=source.hardware)
        try:
            return self._decode_and_detect_once(media, key, start_us, end_us, progress,
                                                cancel_event, None)
        except AnalysisError:
            if not source.hardware or cancel_event.is_set():
                raise
            diagnostic_log("face_analysis_hardware_fallback", media=media.filename)
            return self._decode_and_detect_once(media, key, start_us, end_us, progress,
                                                cancel_event, False)

    def _decode_and_detect_once(
        self,
        media: MediaAsset,
        key: str,
        start_us: int,
        end_us: int,
        progress: Callable[[int], None],
        cancel_event: threading.Event,
        hardware: bool | None,
    ) -> FaceAnalysis:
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
                    frame_info[int(match.group(1))] = (
                        float(match.group(2)), int(match.group(3)), int(match.group(4))
                    )
                    size_ready.set()
                else:
                    tail.append(line)
                    del tail[:-20]
            size_ready.set()

        reader = threading.Thread(target=drain, daemon=True)
        reader.start()
        interval = round(1_000_000 / SAMPLE_FPS)
        duration = max(1, end_us - start_us)
        # V0.8.3.2 : le filtre fps garde, pour chaque case de 1/10 s, la dernière image
        # source avant la mi-case : l'image analysée est en moyenne 33 ms plus tard que
        # l'horodatage de la case (mesuré). On rétablit l'heure réelle de l'image.
        skew_us = analysis_time_skew_us(SAMPLE_FPS, media.fps)
        frames: list[tuple[int, list[FaceSample]]] = []
        previous_faces: list[FaceSample] = []
        width = height = 0
        detector = None
        try:
            while not size_ready.wait(0.2):
                if cancel_event.is_set():
                    raise AnalysisCancelled()
            if not frame_info:
                raise AnalysisError(_failure(tail))
            _pts, width, height = frame_info[min(frame_info)]
            detector = _Detector(cv2, width, height)
            frame_size = width * height * 3
            assert process.stdout is not None
            index = 0
            while True:
                if cancel_event.is_set():
                    raise AnalysisCancelled()
                data = _read_exactly(process.stdout, frame_size)
                if len(data) < frame_size:
                    break
                frame = np.frombuffer(data, dtype=np.uint8).reshape(height, width, 3)
                info = frame_info.get(index)
                time_us = start_us + (round(info[0] * 1_000_000) if info else index * interval) + skew_us
                found = detector.detect(frame, width, height, signatures=index % 2 == 0,
                                        steady=previous_faces)
                faces = [FaceSample(time_us, f.x, f.y, f.w, f.h, f.score) for f, _sig in found]
                previous_faces = faces
                frames.append((time_us, faces, [sig for _f, sig in found]))
                index += 1
                progress(min(95, 2 + round((time_us - start_us) / duration * 92)))
            code = process.wait(timeout=15)
            reader.join(timeout=5)
            if cancel_event.is_set():
                raise AnalysisCancelled()
            if code != 0 or not frames:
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
        tracks = build_tracks(frames)
        analysis = FaceAnalysis(width, height, start_us, end_us, interval, tuple(tracks),
                                detector.name if detector else "")
        self._write_thumbnails(cv2, np, media, key, analysis, cancel_event)
        return analysis

    def _grab_frame(self, np, media: MediaAsset, time_us: int, width: int, height: int):
        command = [
            self.tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
            "-ss", f"{max(0, time_us) / 1_000_000:.6f}", "-i", str(media.source_path),
            "-an", "-sn", "-frames:v", "1", "-vf", f"scale={width}:{height}:flags=area",
            "-pix_fmt", "bgr24", "-f", "rawvideo", "pipe:1",
        ]
        try:
            process = spawn_ffmpeg_process(command)
            data, _err = process.communicate(timeout=20)
        except (OSError, subprocess.SubprocessError):
            return None
        if len(data) < width * height * 3:
            return None
        return np.frombuffer(data[: width * height * 3], dtype=np.uint8).reshape(height, width, 3)

    def _write_thumbnails(self, cv2, np, media, key, analysis: FaceAnalysis, cancel_event) -> None:
        """One small picture per track (its best detection), read again from
        the source so the analysis never keeps whole frames in memory."""

        folder = self.cache_root / "vignettes"
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            return
        # One picture per person (its best view), stored under that track id.
        jobs = [(person.best_track(), person.best_sample()) for person in analysis.persons()]
        for track, sample in jobs[:40]:
            if cancel_event.is_set():
                return
            frame = self._grab_frame(np, media, sample.time_us, analysis.width, analysis.height)
            if frame is None:
                continue
            h, w = frame.shape[:2]
            side = max(sample.w * w, sample.h * h) * 1.35
            cx, cy = sample.cx * w, sample.cy * h
            left, top = int(max(0, cx - side / 2)), int(max(0, cy - side / 2))
            right, bottom = int(min(w, cx + side / 2)), int(min(h, cy + side / 2))
            if right - left < 4 or bottom - top < 4:
                continue
            crop = cv2.resize(frame[top:bottom, left:right], (96, 96), interpolation=cv2.INTER_AREA)
            try:
                cv2.imwrite(str(self.thumbnail_path(key, track.track_id)), crop,
                            [int(cv2.IMWRITE_JPEG_QUALITY), 88])
            except Exception:  # noqa: BLE001 - thumbnails are optional
                pass

    def cancel(self) -> None:
        with self._process_lock:
            process = self._active_process
        if process is not None and process.poll() is None:
            try:
                process.terminate()
            except OSError:
                pass

    # ------------------------------------------------------------ render
    def filters_for(
        self, clip: TimelineClip, media: MediaAsset, *, seek_start_us: int, name: str
    ) -> list[str]:
        if not clip.face_blur_tracks or media.is_image or clip.is_freeze_frame:
            return []
        try:
            analysis = self.load_analysis(clip.face_blur_key)
            if analysis is None:
                path = str(self.path_for_key(clip.face_blur_key))
                if path not in _warned_missing:
                    _warned_missing.add(path)
                    diagnostic_log("face_blur_analysis_missing", level="WARNING", clip_id=clip.id)
                return []
            fps = media.fps if media.fps > 1 else 30.0
            interval = 1_000_000 / fps
            windows = blur_windows(analysis, clip.face_blur_tracks, interval)
            instance = _instance_name(name)
            lines = command_lines(
                windows, seek_start_us=int(seek_start_us), first_us=int(clip.source_in_us),
                last_us=int(clip.source_out_us), name=instance, frame_interval_us=interval,
            )
        except Exception as exc:  # noqa: BLE001 - never break playback/export
            diagnostic_log("face_blur_plan_error", level="ERROR", error=repr(exc))
            return []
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
            diagnostic_log("face_blur_command_file_error", level="ERROR", error=repr(exc))
            return []
        style = clip.face_blur_style if clip.face_blur_style in BLUR_STYLES else "flou"
        spans = active_spans(windows, int(seek_start_us), interval)
        return render_filters(windows, _escape_filter_path(str(target)), instance, style, spans)


def _failure(tail: list[bytes]) -> str:
    detail = b"".join(tail).decode("utf-8", errors="replace").strip()
    last = detail.splitlines()[-1] if detail else ""
    return f"Impossible d’analyser les visages : {last or 'le décodage vidéo a échoué'}"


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


_SHARED: FaceBlurService | None = None


def shared_service() -> FaceBlurService:
    global _SHARED
    if _SHARED is None:
        _SHARED = FaceBlurService()
    return _SHARED


# Clips shown without blur in the viewer only (« voir l'original »).
PREVIEW_BYPASS: set[str] = set()


def face_blur_filters(
    clip: TimelineClip,
    media: MediaAsset,
    *,
    seek_start_us: int,
    name: str,
    preview: bool = False,
) -> list[str]:
    """Shortcut used by the preview and export graphs."""

    if not getattr(clip, "face_blur_tracks", ()):
        return []
    if preview and clip.id in PREVIEW_BYPASS:
        return []
    return shared_service().filters_for(clip, media, seek_start_us=seek_start_us, name=name)


__all__ = [
    "FaceBlurService",
    "PREVIEW_BYPASS",
    "analysis_range",
    "default_cache_root",
    "face_blur_filters",
    "model_path",
    "shared_service",
]
