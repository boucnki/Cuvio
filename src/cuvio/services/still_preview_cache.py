"""Pre-scaled copies of still images for the live preview (V0.4.7.4).

Each Play/seek starts a new FFmpeg preview process.  For a smartphone photo
(12-50 Mpx JPEG/HEIC) that process used to decode the full image and run a
Lanczos downscale before producing its first frame: 250-500 ms on every Play,
seek or edit.  The live preview only ever needs the image at its working size,
so the result of that exact step (``format=rgba`` + Lanczos scale) is stored
once as a fast PNG and reused by every following session.

The cache is content-addressed (path, size, mtime, target dimensions), never
modifies the user's file and silently falls back to the original source on
any failure.
"""
from __future__ import annotations

import hashlib
import os
import subprocess
import tempfile
import threading
from pathlib import Path

from cuvio.core.models import MediaAsset
from cuvio.infrastructure.ffmpeg_tools import HIDDEN_PROCESS_FLAGS

CACHE_VERSION = 1


class StillPreviewCache:
    def __init__(self, ffmpeg: str | None, root: Path | None = None) -> None:
        self.ffmpeg = ffmpeg
        self.root = root or Path(tempfile.gettempdir()) / "cuvio-still-previews"
        self._lock = threading.Lock()
        self._key_locks: dict[str, threading.Lock] = {}
        self._failed: set[str] = set()

    def _key(self, media: MediaAsset, width: int, height: int) -> str | None:
        try:
            source = Path(media.source_path).resolve()
            stat = source.stat()
        except OSError:
            return None
        payload = (
            f"{CACHE_VERSION}|{os.path.normcase(str(source))}|{stat.st_size}|"
            f"{stat.st_mtime_ns}|{int(width)}x{int(height)}"
        )
        return hashlib.sha1(payload.encode("utf-8")).hexdigest()

    def scaled_source(
        self,
        media: MediaAsset,
        width: int,
        height: int,
    ) -> Path | None:
        """Return a PNG of ``media`` at exactly ``width``×``height`` or None."""
        width, height = int(width), int(height)
        if (
            not self.ffmpeg
            or not media.is_image
            or width < 2
            or height < 2
            or (width, height) == (int(media.width), int(media.height))
        ):
            return None
        key = self._key(media, width, height)
        if key is None or key in self._failed:
            return None
        output = self.root / f"{key}.png"
        if output.is_file():
            return output
        with self._lock:
            key_lock = self._key_locks.setdefault(key, threading.Lock())
        with key_lock:
            if output.is_file():
                return output
            try:
                self.root.mkdir(parents=True, exist_ok=True)
                temporary = output.with_name(f".{key}.{threading.get_ident()}.png")
                completed = subprocess.run(
                    [
                        self.ffmpeg, "-hide_banner", "-loglevel", "error",
                        "-nostdin", "-y", "-i", str(media.source_path),
                        "-frames:v", "1",
                        "-vf", f"format=rgba,scale={width}:{height}:flags=lanczos",
                        "-compression_level", "1",
                        str(temporary),
                    ],
                    capture_output=True,
                    timeout=60,
                    creationflags=HIDDEN_PROCESS_FLAGS,
                )
                if completed.returncode != 0 or not temporary.is_file():
                    temporary.unlink(missing_ok=True)
                    self._failed.add(key)
                    return None
                os.replace(temporary, output)
                return output
            except (OSError, subprocess.SubprocessError):
                self._failed.add(key)
                return None
