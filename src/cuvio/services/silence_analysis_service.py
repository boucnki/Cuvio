from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import threading
import time
from array import array
from collections.abc import Callable
from pathlib import Path

from cuvio.core.exceptions import AnalysisCancelled, AnalysisError
from cuvio.core.models import MediaAsset, TimelineClip
from cuvio.engines.ai import (
    SilenceAnalysisConfig,
    SilenceAnalysisResult,
    analyze_frame_levels,
)
from cuvio.engines.ai.silence_detector import rms_dbfs
from cuvio.infrastructure.ffmpeg_tools import FFmpegTools, spawn_ffmpeg_process
from cuvio.services.diagnostic_service import diagnostic_log


class SilenceAnalysisService:
    """Decode one clip's used audio range and detect removable quiet parts."""

    CACHE_VERSION = "cutdeck-silence-v3-timeline-speed"
    SAMPLE_RATE = 16_000
    FRAME_MS = 20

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
        config: SilenceAnalysisConfig,
        *,
        progress: Callable[[int], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> SilenceAnalysisResult:
        started_at = time.monotonic()
        settings = config.normalized()
        cancelled = cancel_event or threading.Event()
        report = progress or (lambda _value: None)

        if not media.has_audio:
            raise AnalysisError("Le clip sélectionné ne possède aucune piste audio.")
        if not media.is_online:
            raise AnalysisError(f"Le fichier source est introuvable : {media.filename}")
        if not self.tools.ffmpeg:
            raise AnalysisError(
                "FFmpeg est introuvable. Relancez INSTALLER_CUVIO.bat."
            )

        cache_path = self.cache_path(media, clip, settings)
        cached = self._read_cache(cache_path)
        if cached is not None:
            report(100)
            diagnostic_log(
                "silence_analysis_cache_hit",
                clip_id=clip.id,
                media=media.filename,
                proposals=len(cached.proposals),
                duration_ms=round((time.monotonic() - started_at) * 1_000),
                result=cached.to_dict(),
            )
            return cached

        if cancelled.is_set():
            raise AnalysisCancelled()

        report(2)
        command = self._command(media, clip)
        diagnostic_log(
            "silence_analysis_start",
            clip_id=clip.id,
            media=media.filename,
            source_in_us=clip.source_in_us,
            source_out_us=clip.source_out_us,
            config=settings.to_dict(),
            command=command,
        )
        try:
            process = spawn_ffmpeg_process(command)
        except OSError as exc:
            raise AnalysisError(f"Impossible de lancer l’analyse audio : {exc}") from exc

        with self._process_lock:
            self._active_process = process

        assert process.stdout is not None
        assert process.stderr is not None
        frame_samples = self.SAMPLE_RATE * self.FRAME_MS // 1_000
        frame_bytes = frame_samples * 2
        expected_bytes = max(1, round(clip.duration_us / 1_000_000 * self.SAMPLE_RATE * 2))
        decoded_bytes = 0
        pending = bytearray()
        levels: list[float] = []
        try:
            while True:
                if cancelled.is_set():
                    raise AnalysisCancelled()
                chunk = process.stdout.read(65_536)
                if not chunk:
                    break
                decoded_bytes += len(chunk)
                pending.extend(chunk)
                while len(pending) >= frame_bytes:
                    block = bytes(pending[:frame_bytes])
                    del pending[:frame_bytes]
                    levels.append(_pcm_level(block))
                report(min(88, 5 + round(decoded_bytes / expected_bytes * 83)))

            if pending:
                usable = len(pending) - len(pending) % 2
                if usable:
                    levels.append(_pcm_level(bytes(pending[:usable])))

            stderr = process.stderr.read().decode("utf-8", errors="replace").strip()
            return_code = process.wait(timeout=5)
            if cancelled.is_set():
                raise AnalysisCancelled()
            if return_code != 0:
                detail = stderr or "le décodage audio a échoué"
                raise AnalysisError(f"Impossible d’analyser le son : {detail}")
            if not levels:
                raise AnalysisError(
                    "Aucun échantillon audio n’a pu être lu dans cette portion du clip."
                )

            report(92)
            result = analyze_frame_levels(
                levels,
                frame_duration_us=self.FRAME_MS * 1_000,
                clip_id=clip.id,
                media_id=media.id,
                timeline_start_us=clip.timeline_start_us,
                source_in_us=clip.source_in_us,
                clip_duration_us=clip.duration_us,
                config=settings,
            )
            self._write_cache(cache_path, result)
            report(100)
            diagnostic_log(
                "silence_analysis_complete",
                clip_id=clip.id,
                media=media.filename,
                proposals=len(result.proposals),
                removable_duration_us=result.removable_duration_us,
                threshold_db=result.effective_threshold_db,
                noise_floor_db=result.noise_floor_db,
                decoded_bytes=decoded_bytes,
                analyzed_frames=len(levels),
                frame_ms=self.FRAME_MS,
                level_db_min=min(levels),
                level_db_max=max(levels),
                level_db_average=sum(levels) / len(levels),
                duration_ms=round((time.monotonic() - started_at) * 1_000),
                proposals_detail=[item.to_dict() for item in result.proposals],
            )
            return result
        except AnalysisCancelled:
            diagnostic_log(
                "silence_analysis_cancelled",
                clip_id=clip.id,
                decoded_bytes=decoded_bytes,
                analyzed_frames=len(levels),
                duration_ms=round((time.monotonic() - started_at) * 1_000),
            )
            raise
        finally:
            process.stdout.close()
            process.stderr.close()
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
        config: SilenceAnalysisConfig,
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
            f"{clip.speed_percent}|"
            f"{json.dumps(config.to_dict(), sort_keys=True)}"
        )
        digest = hashlib.sha256(signature.encode("utf-8")).hexdigest()[:40]
        return self.cache_root / f"{digest}.silence.json"

    def _command(self, media: MediaAsset, clip: TimelineClip) -> list[str]:
        command = [
            self.tools.ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-threads",
            "1",
            "-i",
            media.source_path,
            "-ss",
            f"{clip.source_in_us / 1_000_000:.6f}",
            "-t",
            f"{clip.source_duration_us / 1_000_000:.6f}",
            "-map",
            "0:a:0",
            "-vn",
        ]
        speed_filter = _analysis_speed_filter(clip.speed_percent)
        if speed_filter != "anull":
            command.extend(["-af", speed_filter])
        command.extend([
            "-ac",
            "1",
            "-ar",
            str(self.SAMPLE_RATE),
            "-f",
            "s16le",
            "pipe:1",
        ])
        return command

    def _read_cache(self, path: Path) -> SilenceAnalysisResult | None:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if payload.get("cache_version") != self.CACHE_VERSION:
                return None
            return SilenceAnalysisResult.from_dict(
                payload["result"],
                from_cache=True,
            )
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _write_cache(self, path: Path, result: SilenceAnalysisResult) -> None:
        temporary = path.with_suffix(path.suffix + ".tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_text(
                json.dumps(
                    {
                        "cache_version": self.CACHE_VERSION,
                        "result": result.to_dict(),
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
            return base / "Cuvio" / "AI" / "Silence"
        return Path.home() / ".cache" / "Cuvio" / "ai" / "silence"


def _pcm_level(data: bytes) -> float:
    samples = array("h")
    samples.frombytes(data)
    if sys.byteorder != "little":
        samples.byteswap()
    return rms_dbfs(samples)


def _analysis_speed_filter(speed_percent: float) -> str:
    """Match the clip's timeline clock while measuring its source audio."""

    remaining = max(0.25, min(8.0, float(speed_percent) / 100.0))
    factors: list[float] = []
    while remaining < 0.5 - 1e-9:
        factors.append(0.5)
        remaining /= 0.5
    while remaining > 2.0 + 1e-9:
        factors.append(2.0)
        remaining /= 2.0
    factors.append(remaining)
    return ",".join(
        f"atempo={factor:.9f}"
        for factor in factors
        if abs(factor - 1.0) > 1e-9
    ) or "anull"
