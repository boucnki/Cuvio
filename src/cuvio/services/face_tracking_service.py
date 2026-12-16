from __future__ import annotations

import hashlib
import json
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable

from cuvio.core.exceptions import AnalysisCancelled
from cuvio.core.models import MediaAsset, TimelineClip
from cuvio.engines.ai.face_tracking import (
    FaceTrackPoint,
    FaceTrackingResult,
    stabilize_face_track,
)
from cuvio.infrastructure.ffmpeg_tools import FFmpegTools, spawn_ffmpeg_process
from cuvio.services.diagnostic_service import diagnostic_log


class FaceTrackingService:
    """Sample a clip with FFmpeg and follow its main face with OpenCV."""

    CACHE_VERSION = "cutdeck-face-track-v2-locked-stable"
    SAMPLE_FPS = 1
    MAX_WIDTH = 480
    MAX_HEIGHT = 270
    SWITCH_AFTER_MISSES = 3

    def __init__(
        self,
        tools: FFmpegTools | None = None,
        cache_root: str | Path | None = None,
    ) -> None:
        self.tools = tools or FFmpegTools.locate()
        self.cache_root = (
            Path(cache_root) if cache_root is not None else self._default_cache_root()
        )
        self._process_lock = threading.Lock()
        self._active_process: subprocess.Popen[bytes] | None = None

    def analyze(
        self,
        media: MediaAsset,
        clip: TimelineClip,
        *,
        progress: Callable[[int], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> FaceTrackingResult:
        started_at = time.monotonic()
        cancelled = cancel_event or threading.Event()
        report = progress or (lambda _value: None)
        cached = self._read_cache(self.cache_path(media, clip))
        if cached is not None:
            report(100)
            diagnostic_log(
                "face_tracking_cache_hit",
                clip_id=clip.id,
                sampled_frames=cached.sampled_frames,
                detected_frames=cached.detected_frames,
                duration_ms=round((time.monotonic() - started_at) * 1_000),
                result=cached.to_dict(),
            )
            return cached

        if cancelled.is_set():
            raise AnalysisCancelled()
        if not self.tools.ffmpeg:
            return self._unavailable(clip, "FFmpeg introuvable pour l’analyse vidéo.")

        try:
            import cv2  # type: ignore
            import numpy as np  # type: ignore
        except (ImportError, OSError) as exc:
            diagnostic_log("face_tracking_dependency_missing", level="WARNING", error=repr(exc))
            return self._unavailable(
                clip,
                "OpenCV indisponible ; autozoom centré appliqué sans suivi du visage.",
            )

        width, height = _fit_inside(
            max(2, media.width),
            max(2, media.height),
            self.MAX_WIDTH,
            self.MAX_HEIGHT,
        )
        command = self._command(media, clip, width, height)
        cascade_path = str(
            Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"
        )
        diagnostic_log(
            "face_tracking_start",
            clip_id=clip.id,
            media=media.filename,
            sample_fps=self.SAMPLE_FPS,
            analysis_size=[width, height],
            source_size=[media.width, media.height],
            opencv_version=getattr(cv2, "__version__", "inconnue"),
            cascade=cascade_path,
            source_in_us=clip.source_in_us,
            source_out_us=clip.source_out_us,
            command=command,
        )
        try:
            process = spawn_ffmpeg_process(command)
        except OSError as exc:
            return self._unavailable(clip, f"Analyse visage impossible : {exc}")
        with self._process_lock:
            self._active_process = process

        assert process.stdout is not None
        assert process.stderr is not None
        detector = cv2.CascadeClassifier(cascade_path)
        if detector.empty():
            self._terminate(process)
            return self._unavailable(clip, "Le détecteur de visage OpenCV est introuvable.")

        frame_size = width * height * 3
        expected_frames = max(1, int(clip.duration_us / 1_000_000 * self.SAMPLE_FPS) + 1)
        sampled = 0
        detections: list[FaceTrackPoint] = []
        previous: tuple[float, float] | None = None
        missing_samples = 0
        maximum_faces = 0
        face_switches = 0
        try:
            while True:
                if cancelled.is_set():
                    raise AnalysisCancelled()
                data = _read_exact(process.stdout, frame_size)
                if len(data) < frame_size:
                    break
                frame = np.frombuffer(data, dtype=np.uint8).reshape((height, width, 3))
                gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                gray = cv2.equalizeHist(gray)
                faces = detector.detectMultiScale(
                    gray,
                    scaleFactor=1.12,
                    minNeighbors=5,
                    minSize=(max(24, width // 18), max(24, height // 18)),
                )
                maximum_faces = max(maximum_faces, len(faces))
                selected = _select_face(
                    faces,
                    width,
                    height,
                    previous,
                    allow_switch=missing_samples >= self.SWITCH_AFTER_MISSES,
                )
                time_us = min(clip.duration_us, round(sampled * 1_000_000 / self.SAMPLE_FPS))
                sampled += 1
                if selected is not None:
                    center_x, center_y = selected
                    if (
                        previous is not None
                        and missing_samples >= self.SWITCH_AFTER_MISSES
                        and _distance(previous, selected) > 0.16
                    ):
                        face_switches += 1
                    previous = selected
                    missing_samples = 0
                    detections.append(FaceTrackPoint(time_us, center_x, center_y))
                else:
                    missing_samples += 1
                report(min(96, round(sampled / expected_frames * 96)))

            stderr = process.stderr.read().decode("utf-8", errors="replace").strip()
            return_code = process.wait(timeout=5)
            if cancelled.is_set():
                raise AnalysisCancelled()
            if return_code != 0:
                return self._unavailable(
                    clip,
                    "Le suivi du visage a été ignoré car la vidéo n’a pas pu être analysée."
                    + (f" ({stderr[-180:]})" if stderr else ""),
                )
            stable = stabilize_face_track(detections, duration_us=clip.duration_us)
            result = FaceTrackingResult(
                clip_id=clip.id,
                points=tuple(stable),
                sampled_frames=sampled,
                detected_frames=len(detections),
                detail=(
                    (
                        "Plusieurs visages détectés : cadrage verrouillé sur le "
                        "visage dominant, avec changement seulement après sa disparition."
                        if maximum_faces > 1
                        else "Visage principal verrouillé et stabilisé."
                    )
                    if detections
                    else "Aucun visage suffisamment net n’a été détecté."
                ),
                maximum_faces=maximum_faces,
                face_switches=face_switches,
            )
            self._write_cache(self.cache_path(media, clip), result)
            report(100)
            diagnostic_log(
                "face_tracking_complete",
                clip_id=clip.id,
                sampled_frames=sampled,
                detected_frames=len(detections),
                stabilized_points=len(stable),
                maximum_faces=maximum_faces,
                face_switches=face_switches,
                duration_ms=round((time.monotonic() - started_at) * 1_000),
                detection_ratio=(len(detections) / sampled if sampled else 0.0),
                points=[point.to_dict() for point in stable],
            )
            return result
        except (OSError, ValueError) as exc:
            if cancelled.is_set():
                raise AnalysisCancelled() from exc
            diagnostic_log(
                "face_tracking_read_error",
                level="WARNING",
                clip_id=clip.id,
                error=repr(exc),
                sampled_frames=sampled,
                detected_frames=len(detections),
                duration_ms=round((time.monotonic() - started_at) * 1_000),
            )
            return self._unavailable(
                clip,
                "Le suivi du visage a été ignoré après une erreur de lecture vidéo.",
            )
        finally:
            self._terminate(process)
            with self._process_lock:
                if self._active_process is process:
                    self._active_process = None

    def cancel(self) -> None:
        with self._process_lock:
            process = self._active_process
        if process is not None:
            self._terminate(process)

    def cache_path(self, media: MediaAsset, clip: TimelineClip) -> Path:
        source = Path(media.source_path).resolve()
        try:
            stat = source.stat()
            identity = f"{source}|{stat.st_size}|{stat.st_mtime_ns}"
        except OSError:
            identity = f"{source}|missing"
        signature = (
            f"{self.CACHE_VERSION}|{identity}|{clip.source_in_us}|"
            f"{clip.source_out_us}|{self.SAMPLE_FPS}"
        )
        digest = hashlib.sha256(signature.encode("utf-8")).hexdigest()[:40]
        return self.cache_root / f"{digest}.faces.json"

    def _command(
        self,
        media: MediaAsset,
        clip: TimelineClip,
        width: int,
        height: int,
    ) -> list[str]:
        assert self.tools.ffmpeg
        return [
            self.tools.ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-threads",
            "1",
            "-ss",
            f"{clip.source_in_us / 1_000_000:.6f}",
            "-t",
            f"{clip.duration_us / 1_000_000:.6f}",
            "-i",
            media.source_path,
            "-map",
            "0:v:0",
            "-an",
            "-vf",
            f"fps={self.SAMPLE_FPS},scale={width}:{height}:flags=fast_bilinear",
            "-pix_fmt",
            "bgr24",
            "-f",
            "rawvideo",
            "pipe:1",
        ]

    def _read_cache(self, path: Path) -> FaceTrackingResult | None:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if payload.get("cache_version") != self.CACHE_VERSION:
                return None
            return FaceTrackingResult.from_dict(payload["result"], from_cache=True)
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _write_cache(self, path: Path, result: FaceTrackingResult) -> None:
        temporary = path.with_suffix(path.suffix + ".tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_text(
                json.dumps(
                    {"cache_version": self.CACHE_VERSION, "result": result.to_dict()},
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
                encoding="utf-8",
            )
            os.replace(temporary, path)
        except OSError:
            temporary.unlink(missing_ok=True)

    @staticmethod
    def _terminate(process: subprocess.Popen[bytes]) -> None:
        if process.poll() is None:
            try:
                process.terminate()
                process.wait(timeout=1.5)
            except (OSError, subprocess.SubprocessError):
                try:
                    process.kill()
                    process.wait(timeout=0.5)
                except (OSError, subprocess.SubprocessError):
                    pass
        if process.stdout is not None and not process.stdout.closed:
            process.stdout.close()
        if process.stderr is not None and not process.stderr.closed:
            process.stderr.close()

    @staticmethod
    def _unavailable(clip: TimelineClip, detail: str) -> FaceTrackingResult:
        return FaceTrackingResult(
            clip_id=clip.id,
            points=(),
            sampled_frames=0,
            detected_frames=0,
            available=False,
            detail=detail,
        )

    @staticmethod
    def _default_cache_root() -> Path:
        if os.name == "nt":
            base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
            return base / "Cuvio" / "AI" / "Faces"
        return Path.home() / ".cache" / "Cuvio" / "ai" / "faces"


def _fit_inside(width: int, height: int, max_width: int, max_height: int) -> tuple[int, int]:
    ratio = min(max_width / max(1, width), max_height / max(1, height), 1.0)
    fitted_width = max(2, int(width * ratio) // 2 * 2)
    fitted_height = max(2, int(height * ratio) // 2 * 2)
    return fitted_width, fitted_height


def _read_exact(stream, size: int) -> bytes:
    pending = bytearray()
    while len(pending) < size:
        chunk = stream.read(size - len(pending))
        if not chunk:
            break
        pending.extend(chunk)
    return bytes(pending)


def _select_face(
    faces,
    width: int,
    height: int,
    previous: tuple[float, float] | None,
    *,
    allow_switch: bool = False,
) -> tuple[float, float] | None:
    candidates = []
    frame_area = max(1, width * height)
    for x, y, face_width, face_height in faces:
        center_x = (float(x) + float(face_width) / 2.0) / width - 0.5
        center_y = (float(y) + float(face_height) / 2.0) / height - 0.5
        area = float(face_width * face_height) / frame_area
        candidates.append((area, center_x, center_y))
    if not candidates:
        return None
    if previous is None:
        _area, center_x, center_y = max(candidates, key=lambda item: item[0])
        return center_x, center_y
    nearest = min(
        candidates,
        key=lambda item: _distance(previous, (item[1], item[2])),
    )
    if _distance(previous, (nearest[1], nearest[2])) <= 0.22:
        return nearest[1], nearest[2]
    if not allow_switch:
        return None
    _area, center_x, center_y = max(candidates, key=lambda item: item[0])
    return center_x, center_y


def _distance(
    left: tuple[float, float],
    right: tuple[float, float],
) -> float:
    return ((left[0] - right[0]) ** 2 + (left[1] - right[1]) ** 2) ** 0.5


__all__ = ["FaceTrackingService"]
