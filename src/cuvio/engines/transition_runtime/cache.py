from __future__ import annotations

"""Content-addressed atomic cache for off-screen transition frames."""

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import time
import threading
from typing import Iterator
from uuid import uuid4
import zlib

from .program import TransitionProgram


MAGIC = b"CDTR19\0"
CACHE_SCHEMA_VERSION = 2


class TransitionFrameCache:
    def __init__(
        self, root: str | Path, *, max_bytes: int = 512 * 1024 * 1024,
        prune_interval_s: float = 5.0, prune_every_writes: int = 64,
    ) -> None:
        self.root = Path(root)
        self.max_bytes = max(1, int(max_bytes))
        self.root.mkdir(parents=True, exist_ok=True)
        self._prune_interval_s = max(0.25, float(prune_interval_s))
        self._prune_every_writes = max(1, int(prune_every_writes))
        self._last_prune = time.monotonic()
        self._writes_since_prune = 0
        self._state_lock = threading.RLock()
        # Striped locks prevent two preview/export workers from rendering the
        # same content-addressed frame at the same time, without serialising
        # unrelated transition frames.
        self._key_locks = tuple(threading.RLock() for _ in range(256))
        # Updating mtime on every cache hit is surprisingly expensive on
        # Windows/antivirus-heavy systems. Hot entries are touched at most once
        # every few seconds while still remaining recent for LRU pruning.
        self._touch_times: dict[str, float] = {}
        self._touch_interval_s = 10.0

    def key(
        self,
        program: TransitionProgram,
        *,
        source_a_identity: str,
        source_b_identity: str,
        frame_index: int,
        frame_count: int,
        assets_identity: str = "",
    ) -> str:
        payload = {
            "cache_schema": CACHE_SCHEMA_VERSION,
            "program": program.fingerprint,
            "a": str(source_a_identity),
            "b": str(source_b_identity),
            "frame_index": int(frame_index),
            "frame_count": int(frame_count),
            "assets": str(assets_identity),
        }
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        return hashlib.sha256(encoded).hexdigest()

    def path_for(self, key: str) -> Path:
        safe = "".join(character for character in str(key).lower() if character in "0123456789abcdef")
        if len(safe) != 64:
            raise ValueError("Clé de cache de transition invalide.")
        return self.root / safe[:2] / f"{safe}.cdtr"

    def get(self, key: str, *, expected_bytes: int) -> bytes | None:
        path = self.path_for(key)
        try:
            data = path.read_bytes()
            if not data.startswith(MAGIC):
                return None
            decoded = zlib.decompress(data[len(MAGIC):])
            if len(decoded) != int(expected_bytes):
                return None
            now = time.monotonic()
            with self._state_lock:
                previous = self._touch_times.get(key, 0.0)
                should_touch = now - previous >= self._touch_interval_s
                if should_touch:
                    self._touch_times[key] = now
            if should_touch:
                try:
                    os.utime(path, None)
                except OSError:
                    pass
            return decoded
        except (OSError, zlib.error):
            # Invalid/truncated cache entries are disposable. Removing them here
            # avoids retrying decompression on every subsequent frame request.
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            return None

    def put(self, key: str, frame: bytes) -> Path:
        path = self.path_for(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{uuid4().hex}.partial")
        try:
            # Level 1 is materially faster for preview frames while the cache
            # remains strictly bounded by max_bytes. Losslessness is unchanged.
            temporary.write_bytes(MAGIC + zlib.compress(frame, level=1))
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
        self._maybe_prune()
        return path

    @contextmanager
    def key_lock(self, key: str) -> Iterator[None]:
        """Serialise duplicate work for one cache key only."""
        try:
            bucket = int(str(key)[:8], 16) % len(self._key_locks)
        except ValueError:
            bucket = hash(str(key)) % len(self._key_locks)
        with self._key_locks[bucket]:
            yield

    @contextmanager
    def lease(self, key: str) -> Iterator[None]:
        path = self.path_for(key)
        marker = path.with_name(
            f"{path.name}.use.{os.getpid()}.{threading.get_ident()}.{uuid4().hex}"
        )
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(f"{os.getpid()}:{threading.get_ident()}", encoding="ascii")
        try:
            yield
        finally:
            marker.unlink(missing_ok=True)

    def _maybe_prune(self) -> None:
        now = time.monotonic()
        with self._state_lock:
            self._writes_since_prune += 1
            due = (
                self._writes_since_prune >= self._prune_every_writes
                or now - self._last_prune >= self._prune_interval_s
            )
            if not due:
                return
            self._writes_since_prune = 0
            self._last_prune = now
        self.prune()

    def _leased(self, path: Path) -> bool:
        if path.with_suffix(path.suffix + ".use").exists():
            return True
        try:
            next(path.parent.glob(path.name + ".use.*"))
            return True
        except StopIteration:
            return False

    def prune(self) -> int:
        entries: list[tuple[float, int, Path]] = []
        total = 0
        for path in self.root.glob("*/*.cdtr"):
            try:
                stat = path.stat()
            except OSError:
                continue
            total += stat.st_size
            entries.append((stat.st_mtime, stat.st_size, path))
        removed = 0
        for _, size, path in sorted(entries):
            if total <= self.max_bytes:
                break
            if self._leased(path):
                continue
            try:
                path.unlink()
            except OSError:
                continue
            total -= size
            removed += 1
        # Interrupted atomic writes are never valid cache entries.
        deadline = time.time() - 3600
        for partial in self.root.glob("*/.*.partial"):
            try:
                if partial.stat().st_mtime < deadline:
                    partial.unlink()
            except OSError:
                pass
        for marker in self.root.glob("*/*.cdtr.use.*"):
            try:
                if marker.stat().st_mtime < deadline:
                    marker.unlink()
            except OSError:
                pass

        # The in-memory touch throttle is only advisory. Without maintenance it
        # could retain one string for every cache key seen during a very long
        # editing session even after those files were pruned. Keep only keys
        # that still exist when the disk cache itself is maintained.
        with self._state_lock:
            if len(self._touch_times) > 4096:
                self._touch_times = {
                    key: touched
                    for key, touched in self._touch_times.items()
                    if self.path_for(key).is_file()
                }
        return removed
