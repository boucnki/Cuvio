from __future__ import annotations

import hashlib
import json
import math
import os
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

from cuvio.services.hardware_profile import decode_hwaccel_arguments
from cuvio.core.exceptions import AnalysisCancelled, AnalysisError
from cuvio.core.models import MediaAsset, TimelineClip
from cuvio.engines.ai import (
    SceneCut,
    SceneDetectionConfig,
    SceneDetectionResult,
    detect_persistent_scene_changes,
    frame_composition_signature,
    normalized_scene_times,
)
from cuvio.infrastructure.ffmpeg_tools import FFmpegTools, spawn_ffmpeg_process
from cuvio.services.diagnostic_service import diagnostic_log


class SceneDetectionService:
    """Detect durable shot/framing changes in the source range used by a clip."""

    CACHE_VERSION = "cutdeck-scenes-v4-subtle-compositions"
    SAMPLE_FPS = 4.0
    FRAME_WIDTH = 96
    FRAME_HEIGHT = 54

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
        config: SceneDetectionConfig,
        *,
        analysis_path: str | Path | None = None,
        hardware_decode: bool = False,
        progress: Callable[[int], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> SceneDetectionResult:
        started_at = time.monotonic()
        settings = config.normalized()
        cancelled = cancel_event or threading.Event()
        report = progress or (lambda _value: None)
        if not media.has_video:
            raise AnalysisError("Le clip sélectionné ne possède aucune image vidéo.")
        if not media.is_online:
            raise AnalysisError(f"Le fichier source est introuvable : {media.filename}")
        if not self.tools.ffmpeg:
            raise AnalysisError("FFmpeg est introuvable. Relancez INSTALLER_CUVIO.bat.")

        cache_path = self.cache_path(media, clip, settings)
        cached = self._read_cache(cache_path)
        if cached is not None:
            report(100)
            diagnostic_log(
                "scene_detection_cache_hit",
                clip_id=clip.id,
                media=media.filename,
                cuts=len(cached.cuts),
                duration_ms=round((time.monotonic() - started_at) * 1_000),
                result=cached.to_dict(),
                cached_candidates=self._read_cached_candidates(cache_path),
            )
            return cached
        if cancelled.is_set():
            raise AnalysisCancelled()

        source_path = Path(analysis_path) if analysis_path is not None else media.path
        if not source_path.is_file():
            source_path = media.path
        using_proxy = source_path.resolve() != media.path.resolve()
        command = self._command(
            media,
            clip,
            source_path=source_path,
            hardware_decode=bool(hardware_decode and not using_proxy),
        )
        report(2)
        diagnostic_log(
            "scene_detection_start",
            clip_id=clip.id,
            media=media.filename,
            duration_us=clip.duration_us,
            config=settings.to_dict(),
            threshold=settings.composition_threshold,
            analysis_source=str(source_path),
            using_proxy=using_proxy,
            command=command,
        )
        try:
            signatures = self._decode_signatures(
                command,
                clip_duration_us=clip.duration_us,
                progress=report,
                cancel_event=cancelled,
            )
        except AnalysisError:
            if not hardware_decode or using_proxy or cancelled.is_set():
                raise
            diagnostic_log(
                "scene_detection_hardware_fallback",
                clip_id=clip.id,
                analysis_source=str(source_path),
            )
            command = self._command(
                media,
                clip,
                source_path=source_path,
                hardware_decode=False,
            )
            signatures = self._decode_signatures(
                command,
                clip_duration_us=clip.duration_us,
                progress=report,
                cancel_event=cancelled,
            )

        try:
            candidate_diagnostics: list[dict[str, object]] = []
            detected_times = detect_persistent_scene_changes(
                signatures,
                sample_fps=self.SAMPLE_FPS,
                sensitivity_percent=settings.sensitivity_percent,
                minimum_interval_ms=settings.minimum_interval_ms,
                diagnostics=candidate_diagnostics,
            )
            times = normalized_scene_times(
                detected_times,
                clip_duration_us=clip.duration_us,
                minimum_interval_us=settings.minimum_interval_ms * 1_000,
            )
            result = SceneDetectionResult(
                clip_id=clip.id,
                media_id=media.id,
                timeline_start_us=clip.timeline_start_us,
                source_in_us=clip.source_in_us,
                clip_duration_us=clip.duration_us,
                threshold=settings.composition_threshold,
                cuts=tuple(SceneCut(time_us=value) for value in times),
                engine_name="Détection des cadrages durables",
            )
            self._write_cache(cache_path, result, candidate_diagnostics)
            report(100)
            diagnostic_log(
                "scene_detection_candidates",
                clip_id=clip.id,
                media=media.filename,
                sensitivity_percent=settings.sensitivity_percent,
                sample_fps=self.SAMPLE_FPS,
                candidates=candidate_diagnostics,
            )
            diagnostic_log(
                "scene_detection_complete",
                clip_id=clip.id,
                media=media.filename,
                cuts=len(result.cuts),
                sampled_frames=len(signatures),
                threshold=result.threshold,
                duration_ms=round((time.monotonic() - started_at) * 1_000),
                cut_times_us=[item.time_us for item in result.cuts],
                result=result.to_dict(),
            )
            return result
        except AnalysisCancelled:
            diagnostic_log(
                "scene_detection_cancelled",
                clip_id=clip.id,
                duration_ms=round((time.monotonic() - started_at) * 1_000),
            )
            raise

    def _decode_signatures(
        self,
        command: list[str],
        *,
        clip_duration_us: int,
        progress: Callable[[int], None],
        cancel_event: threading.Event,
    ) -> tuple[tuple[float, ...], ...]:
        try:
            process = spawn_ffmpeg_process(command)
        except OSError as exc:
            raise AnalysisError(f"Impossible de lancer la détection : {exc}") from exc
        with self._process_lock:
            self._active_process = process
        assert process.stdout is not None
        assert process.stderr is not None
        stderr_parts: list[bytes] = []

        def drain_stderr() -> None:
            for chunk in iter(lambda: process.stderr.read(4_096), b""):
                stderr_parts.append(chunk)
                if sum(map(len, stderr_parts)) > 32_768:
                    del stderr_parts[0]

        stderr_thread = threading.Thread(target=drain_stderr, daemon=True)
        stderr_thread.start()
        frame_size = self.FRAME_WIDTH * self.FRAME_HEIGHT * 3
        expected_frames = max(
            1,
            math.ceil(max(0, clip_duration_us) / 1_000_000 * self.SAMPLE_FPS),
        )
        signatures: list[tuple[float, ...]] = []
        try:
            while True:
                if cancel_event.is_set():
                    raise AnalysisCancelled()
                frame = _read_exactly(process.stdout, frame_size)
                if not frame:
                    break
                if len(frame) != frame_size:
                    raise AnalysisError("La dernière image analysée est incomplète.")
                signatures.append(
                    frame_composition_signature(
                        frame,
                        width=self.FRAME_WIDTH,
                        height=self.FRAME_HEIGHT,
                    )
                )
                ratio = len(signatures) / expected_frames
                progress(min(94, 4 + round(min(1.0, ratio) * 90)))
            return_code = process.wait(timeout=10)
            stderr_thread.join(timeout=3)
            if cancel_event.is_set():
                raise AnalysisCancelled()
            if return_code != 0:
                detail = b"".join(stderr_parts).decode("utf-8", errors="replace").strip()
                if detail:
                    detail = detail.splitlines()[-1]
                raise AnalysisError(
                    f"Impossible d’analyser les scènes : {detail or 'le décodage vidéo a échoué'}"
                )
            if not signatures:
                raise AnalysisError("Aucune image n’a pu être extraite du clip.")
            progress(96)
            return tuple(signatures)
        finally:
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
            stderr_thread.join(timeout=1)
            process.stdout.close()
            process.stderr.close()
            with self._process_lock:
                if self._active_process is process:
                    self._active_process = None

    def cancel(self) -> None:
        with self._process_lock:
            process = self._active_process
        if process is not None and process.poll() is None:
            try:
                process.terminate()
            except OSError:
                pass

    def cache_path(
        self,
        media: MediaAsset,
        clip: TimelineClip,
        config: SceneDetectionConfig,
    ) -> Path:
        source = Path(media.source_path).resolve()
        try:
            stat = source.stat()
            identity = f"{source}|{stat.st_size}|{stat.st_mtime_ns}"
        except OSError:
            identity = f"{source}|missing"
        signature = (
            f"{self.CACHE_VERSION}|{identity}|{media.id}|{clip.id}|"
            f"{clip.timeline_start_us}|{clip.source_in_us}|{clip.source_out_us}|"
            f"{json.dumps(config.normalized().to_dict(), sort_keys=True)}"
        )
        digest = hashlib.sha256(signature.encode("utf-8")).hexdigest()[:40]
        return self.cache_root / f"{digest}.scenes.json"

    def _command(
        self,
        media: MediaAsset,
        clip: TimelineClip,
        *,
        source_path: str | Path | None = None,
        hardware_decode: bool = False,
    ) -> list[str]:
        video_filter = (
            f"fps={self.SAMPLE_FPS:g},"
            f"scale={self.FRAME_WIDTH}:{self.FRAME_HEIGHT}:flags=fast_bilinear,"
            "format=rgb24"
        )
        command = [
            self.tools.ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-threads",
            "1",
        ]
        if hardware_decode:
            command.extend(decode_hwaccel_arguments(media.video_codec))
        command.extend(
            [
                "-ss",
                f"{clip.source_in_us / 1_000_000:.6f}",
                "-t",
                f"{clip.duration_us / 1_000_000:.6f}",
                "-i",
                str(source_path or media.source_path),
                "-an",
                "-vf",
                video_filter,
                "-pix_fmt",
                "rgb24",
                "-f",
                "rawvideo",
                "pipe:1",
            ]
        )
        return command

    def _read_cache(self, path: Path) -> SceneDetectionResult | None:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if payload.get("cache_version") != self.CACHE_VERSION:
                return None
            return SceneDetectionResult.from_dict(payload["result"], from_cache=True)
        except (OSError, ValueError, KeyError, TypeError):
            return None

    @staticmethod
    def _read_cached_candidates(path: Path) -> list[dict[str, object]]:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            candidates = payload.get("candidate_diagnostics", [])
            return candidates if isinstance(candidates, list) else []
        except (OSError, ValueError, TypeError):
            return []

    def _write_cache(
        self,
        path: Path,
        result: SceneDetectionResult,
        candidate_diagnostics: list[dict[str, object]],
    ) -> None:
        temporary = path.with_suffix(path.suffix + ".tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_text(
                json.dumps(
                    {
                        "cache_version": self.CACHE_VERSION,
                        "result": result.to_dict(),
                        "candidate_diagnostics": candidate_diagnostics,
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
                encoding="utf-8",
            )
            os.replace(temporary, path)
        except OSError:
            temporary.unlink(missing_ok=True)

    @staticmethod
    def _default_cache_root() -> Path:
        if os.name == "nt":
            base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
            return base / "Cuvio" / "AI" / "Scenes"
        return Path.home() / ".cache" / "Cuvio" / "ai" / "scenes"


def _read_exactly(stream, size: int) -> bytes:
    buffer = bytearray()
    while len(buffer) < size:
        chunk = stream.read(size - len(buffer))
        if not chunk:
            break
        buffer.extend(chunk)
    return bytes(buffer)
