"""Quota-managed proxy cache with cross-process usage leases."""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import re
import time
from uuid import uuid4


class _FileLock:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._file = path.open("a+b")
        try:
            if path.stat().st_size == 0:
                self._file.write(b"0")
                self._file.flush()
            self._file.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(self._file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(
                    self._file.fileno(),
                    fcntl.LOCK_EX | fcntl.LOCK_NB,
                )
        except BaseException:
            self._file.close()
            raise

    def close(self) -> None:
        self._file.close()


class CacheLease:
    def __init__(self, lock: _FileLock, marker: Path) -> None:
        self._lock = lock
        self._marker = marker

    @classmethod
    def acquire(cls, path: Path) -> CacheLease | None:
        gate: _FileLock | None = None
        try:
            gate = _FileLock(path.with_name(path.name + ".gate"))
            if not path.is_file():
                return None
            marker = (
                path.with_name(path.name + ".leases")
                / f"{uuid4().hex}.lock"
            )
            lease = cls(_FileLock(marker), marker)
            path.touch()
            return lease
        except OSError:
            return None
        finally:
            if gate is not None:
                gate.close()

    def close(self) -> None:
        self._lock.close()
        try:
            self._marker.unlink(missing_ok=True)
        except OSError:
            pass


@contextmanager
def leased_sources(sources: dict[str, str]):
    leases: list[CacheLease] = []
    usable: dict[str, str] = {}
    try:
        for media_id, source in sources.items():
            lease = CacheLease.acquire(Path(source))
            if lease is not None:
                leases.append(lease)
                usable[media_id] = source
        yield usable
    finally:
        for lease in leases:
            lease.close()


class ProxyCacheManager:
    """Evicts old generated proxies without touching active or source files."""

    FILE_PATTERN = re.compile(
        r"[0-9a-f]{24}\.preview(?:\.[0-9a-f]{32}\.tmp)?\.mp4"
    )

    def __init__(
        self,
        root: Path,
        quota_bytes: int = 5 * 1024**3,
    ) -> None:
        self.root = root
        self.quota_bytes = max(0, int(quota_bytes))

    def prune(self) -> dict[str, int]:
        candidates: list[tuple[float, Path, int]] = []
        if self.root.exists():
            for path in self.root.iterdir():
                if not self.FILE_PATTERN.fullmatch(path.name):
                    continue
                try:
                    stat = path.stat()
                    candidates.append((stat.st_mtime, path, stat.st_size))
                except OSError:
                    pass
        total = sum(size for _, _, size in candidates)
        removed = 0
        for modified, path, size in sorted(candidates):
            temporary = ".tmp.mp4" in path.name
            if temporary and time.time() - modified < 24 * 3600:
                continue
            if not temporary and total <= self.quota_bytes:
                continue
            gate: _FileLock | None = None
            try:
                gate = _FileLock(path.with_name(path.name + ".gate"))
                lease_folder = path.with_name(path.name + ".leases")
                if self._has_active_lease(lease_folder):
                    continue
                path.unlink(missing_ok=True)
                total -= size
                removed += size
            except OSError:
                pass
            finally:
                if gate is not None:
                    gate.close()
        return {
            "quota_bytes": self.quota_bytes,
            "remaining_bytes": total,
            "removed_bytes": removed,
            "over_quota_bytes": max(0, total - self.quota_bytes),
        }

    @staticmethod
    def _has_active_lease(folder: Path) -> bool:
        for marker in folder.glob("*.lock"):
            try:
                stale = _FileLock(marker)
            except OSError:
                return True
            else:
                stale.close()
                marker.unlink(missing_ok=True)
        return False
