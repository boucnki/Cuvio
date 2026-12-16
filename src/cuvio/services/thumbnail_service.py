"""Persistent thumbnails used by the media browser and the timeline.

The service deliberately stays outside Qt: workers generate/cache small PNG files
and widgets only turn those files into ``QPixmap`` objects on the GUI thread.
This keeps imports and timeline rebuilds responsive even with 4K/HEVC media.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import subprocess
import threading
from uuid import uuid4

from cuvio.core.models import MediaAsset
from cuvio.engines.render_plan import hdr_to_sdr_filters
from cuvio.infrastructure.ffmpeg_tools import FFmpegTools, spawn_ffmpeg_process


class ThumbnailService:
    SCHEMA_VERSION = 1
    WIDTH = 320
    HEIGHT = 180

    def __init__(
        self,
        tools: FFmpegTools | None = None,
        cache_root: str | Path | None = None,
    ) -> None:
        self.tools = tools or FFmpegTools.locate()
        self.cache_root = (
            Path(cache_root) if cache_root is not None else self._default_cache_root()
        )
        self._locks_guard = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}

    @staticmethod
    def representative_position_us(media: MediaAsset) -> int:
        """Pick a recognisable browser frame without drifting too far into a clip."""
        if media.is_image or media.duration_us <= 1:
            return 0
        duration = max(1, int(media.duration_us))
        # Avoid the exact first frame (often black) but do not jump several scenes
        # into a short vlog shot.
        candidate = max(250_000, min(1_500_000, duration // 5))
        return max(0, min(candidate, duration - 1))

    @staticmethod
    def normalized_position_us(media: MediaAsset, position_us: int | None) -> int:
        if media.is_image:
            return 0
        if position_us is None:
            return ThumbnailService.representative_position_us(media)
        duration = max(1, int(media.duration_us))
        return max(0, min(int(position_us), duration - 1))

    def cache_key(self, media: MediaAsset, position_us: int | None = None) -> str:
        return self.key_from_source(media, position_us, self.source_signature(media))

    @staticmethod
    def source_signature(media: MediaAsset) -> tuple[str, bool]:
        source = Path(media.source_path).expanduser()
        try:
            resolved = source.resolve()
        except OSError:
            resolved = source.absolute()
        try:
            stat = resolved.stat()
            return f"{resolved}|{stat.st_size}|{stat.st_mtime_ns}", True
        except OSError:
            return f"{resolved}|missing", False

    def key_from_source(self, media: MediaAsset, position_us: int | None, source: tuple[str, bool]) -> str:
        identifier, online = source
        position = self.normalized_position_us(media, position_us)
        signature = f"v{self.SCHEMA_VERSION}|{identifier}|{position}|{self.WIDTH}x{self.HEIGHT}"
        if online:
            signature += f"|{media.width}x{media.height}|{media.color_transfer}|{media.color_primaries}"
        return hashlib.sha256(signature.encode("utf-8")).hexdigest()[:32]

    def cached_key_path(self, key: str) -> Path | None:
        path = self.cache_root / f"{key}.thumb.png"
        return path if path.is_file() else None

    def cache_path(self, media: MediaAsset, position_us: int | None = None) -> Path:
        return self.cache_root / f"{self.cache_key(media, position_us)}.thumb.png"

    def cached_path(self, media: MediaAsset, position_us: int | None = None) -> Path | None:
        path = self.cache_path(media, position_us)
        return path if path.is_file() else None

    def load_or_generate(
        self,
        media: MediaAsset,
        position_us: int | None = None,
    ) -> str:
        """Return a cached thumbnail path, generating it when necessary."""
        if not media.has_video or not media.is_online or not self.tools.ffmpeg:
            return ""
        key = self.cache_key(media, position_us)
        target = self.cache_root / f"{key}.thumb.png"
        if target.is_file():
            try:
                target.touch()
            except OSError:
                pass
            return str(target)

        lock = self._lock_for(key)
        with lock:
            if target.is_file():
                return str(target)
            if self._generate(media, position_us, target):
                return str(target)
        return ""

    def _lock_for(self, key: str) -> threading.Lock:
        with self._locks_guard:
            return self._locks.setdefault(key, threading.Lock())

    def _generate(
        self,
        media: MediaAsset,
        position_us: int | None,
        target: Path,
    ) -> bool:
        target.parent.mkdir(parents=True, exist_ok=True)
        source_position = self.normalized_position_us(media, position_us)
        filters = list(hdr_to_sdr_filters(media))
        filters.extend(
            [
                (
                    f"scale={self.WIDTH}:{self.HEIGHT}:"
                    "force_original_aspect_ratio=decrease:flags=fast_bilinear"
                ),
                (
                    f"pad={self.WIDTH}:{self.HEIGHT}:"
                    "(ow-iw)/2:(oh-ih)/2:color=0x10141b"
                ),
                "setsar=1",
            ]
        )
        temporary = target.with_name(
            target.name + f".{os.getpid()}.{uuid4().hex}.tmp.png"
        )
        command = [
            self.tools.ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            # V0.9.3 : un seul fil de décodage, en arrière-plan.
            "-threads",
            "1",
        ]
        if not media.is_image and source_position > 0:
            command.extend(["-ss", f"{source_position / 1_000_000:.6f}"])
        command.extend(
            [
                "-i",
                media.source_path,
                "-an",
                "-sn",
                "-dn",
                "-vf",
                ",".join(filters),
                "-frames:v",
                "1",
                "-compression_level",
                "3",
                "-y",
                str(temporary),
            ]
        )
        process = None
        try:
            process = spawn_ffmpeg_process(
                command,
                extra_creation_flags=getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0),
            )
            _stdout, _stderr = process.communicate(timeout=20)
            if process.returncode != 0 or not temporary.is_file():
                temporary.unlink(missing_ok=True)
                return False
            os.replace(temporary, target)
            return True
        except subprocess.TimeoutExpired:
            if process is not None:
                try:
                    process.kill()
                    process.communicate()
                except OSError:
                    pass
            temporary.unlink(missing_ok=True)
            return False
        except OSError:
            temporary.unlink(missing_ok=True)
            return False

    @staticmethod
    def _default_cache_root() -> Path:
        if os.name == "nt":
            base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
            return base / "Cuvio" / "Thumbnails"
        return Path.home() / ".cache" / "Cuvio" / "thumbnails"
