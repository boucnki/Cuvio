from __future__ import annotations

import hashlib
import json
import os
import subprocess
import numpy as np
from uuid import uuid4
from math import ceil
from pathlib import Path

from cuvio.core.models import MediaAsset
from cuvio.infrastructure.ffmpeg_tools import HIDDEN_PROCESS_FLAGS, FFmpegTools


class WaveformService:
    """Generates compact audio peaks and caches them outside the project."""

    SCHEMA_VERSION = 2
    SAMPLE_RATE = 8_000

    def __init__(
        self,
        tools: FFmpegTools | None = None,
        cache_root: str | Path | None = None,
        target_peaks: int = 2_000,
    ) -> None:
        self.tools = tools or FFmpegTools.locate()
        self.cache_root = (
            Path(cache_root) if cache_root is not None else self._default_cache_root()
        )
        self.target_peaks = max(100, int(target_peaks))

    def load_or_generate(self, media: MediaAsset) -> list[float]:
        if not media.has_audio or not media.is_online or not self.tools.ffmpeg:
            return []
        cache_path = self.cache_path(media)
        cached = self._read_cache(cache_path)
        if cached is not None:
            return cached
        peaks = self._generate(media)
        if peaks:
            self._write_cache(cache_path, peaks)
        return peaks

    def cache_path(self, media: MediaAsset) -> Path:
        source = Path(media.source_path).resolve()
        try:
            stat = source.stat()
            signature = (
                f"{source}|{stat.st_size}|{stat.st_mtime_ns}|"
                f"{media.duration_us}|{self.target_peaks}"
            )
        except OSError:
            signature = f"{source}|missing|{media.duration_us}|{self.target_peaks}"
        digest = hashlib.sha256(signature.encode("utf-8")).hexdigest()[:32]
        return self.cache_root / f"{digest}.waveform.json"

    def _generate(self, media: MediaAsset) -> list[float]:
        duration_seconds = max(0.001, media.duration_us / 1_000_000)
        # À 90 px/s, 2 000 crêtes pour une demi-heure laissaient plus de
        # 80 pixels entre deux traits. Plafond de mémoire pour les concerts.
        target = max(self.target_peaks, min(160_000, ceil(duration_seconds * 100)))
        samples_per_peak = max(1, ceil(duration_seconds * self.SAMPLE_RATE / target))
        bytes_per_peak = samples_per_peak * 2
        command = [
            self.tools.ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-i",
            media.source_path,
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(self.SAMPLE_RATE),
            "-f",
            "s16le",
            "pipe:1",
        ]
        try:
            process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=HIDDEN_PROCESS_FLAGS
                | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0),
            )
        except OSError:
            return []
        assert process.stdout is not None
        peaks: list[float] = []
        pending = bytearray()
        try:
            while chunk := process.stdout.read(65_536):
                pending.extend(chunk)
                size = len(pending) // bytes_per_peak * bytes_per_peak
                if size:
                    peaks.extend(_pcm_peaks(pending[:size], samples_per_peak))
                    del pending[:size]
            if pending:
                usable_bytes = len(pending) - len(pending) % 2
                if usable_bytes:
                    peaks.extend(_pcm_peaks(pending[:usable_bytes], usable_bytes // 2))
            return_code = process.wait()
            return peaks if return_code == 0 else []
        finally:
            process.stdout.close()
            if process.poll() is None:
                process.terminate()
                process.wait()

    def _read_cache(self, path: Path) -> list[float] | None:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if payload.get("schema_version") != self.SCHEMA_VERSION:
                return None
            return [max(0.0, min(1.0, float(value))) for value in payload["peaks"]]
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _write_cache(self, path: Path, peaks: list[float]) -> None:
        temporary = path.with_suffix("." + uuid4().hex + ".tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "schema_version": self.SCHEMA_VERSION,
                "sample_rate": self.SAMPLE_RATE,
                "peaks": [round(value, 5) for value in peaks],
            }
            temporary.write_text(
                json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                encoding="utf-8",
            )
            os.replace(temporary, path)
        except OSError:
            temporary.unlink(missing_ok=True)

    @staticmethod
    def _default_cache_root() -> Path:
        if os.name == "nt":
            base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
            return base / "Cuvio" / "Waveforms"
        return Path.home() / ".cache" / "Cuvio" / "waveforms"


def _pcm_peaks(data, samples_per_peak: int) -> list[float]:
    # Convertir avant abs : -32768 ne peut pas être représenté en positif en int16.
    samples = np.frombuffer(data, dtype="<i2").astype(np.int32)
    return (np.abs(samples.reshape(-1, samples_per_peak)).max(axis=1) / 32768).tolist()
