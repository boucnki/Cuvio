"""Images fixes du lecteur gardées en mémoire (V0.11.1).

Chaque image affichée à l'arrêt coûtait un passage FFmpeg complet (150 à
350 ms chez Clément, parfois 1 à 2 s).  Les images déjà calculées sont
gardées ici, avec une taille totale bornée, la plus ancienne partant en
premier.  La clé est la « signature » du rendu : le projet tel qu'il est
rendu, la taille de l'aperçu et les proxies utilisés.  Toute modification du
montage change la signature, donc une image périmée n'est jamais réaffichée.
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections import OrderedDict
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class StoredFrame:
    data: bytes
    width: int
    height: int


class FrameMemory:
    DEFAULT_BUDGET = 96 * 1024 * 1024

    def __init__(self, budget_bytes: int = DEFAULT_BUDGET) -> None:
        self.budget_bytes = max(1, int(budget_bytes))
        self._frames: OrderedDict[tuple[str, int], StoredFrame] = OrderedDict()
        self._bytes = 0
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    @property
    def size_bytes(self) -> int:
        with self._lock:
            return self._bytes

    def __len__(self) -> int:
        with self._lock:
            return len(self._frames)

    def get(self, signature: str, position_us: int) -> StoredFrame | None:
        key = (signature, int(position_us))
        with self._lock:
            frame = self._frames.get(key)
            if frame is None:
                self.misses += 1
                return None
            self._frames.move_to_end(key)
            self.hits += 1
            return frame

    def contains(self, signature: str, position_us: int) -> bool:
        with self._lock:
            return (signature, int(position_us)) in self._frames

    def put(self, signature: str, position_us: int, data: bytes, width: int, height: int) -> None:
        size = len(data)
        if size > self.budget_bytes:
            return
        key = (signature, int(position_us))
        with self._lock:
            old = self._frames.pop(key, None)
            if old is not None:
                self._bytes -= len(old.data)
            self._frames[key] = StoredFrame(bytes(data), int(width), int(height))
            self._bytes += size
            while self._bytes > self.budget_bytes and self._frames:
                _key, dropped = self._frames.popitem(last=False)
                self._bytes -= len(dropped.data)

    def clear(self) -> None:
        with self._lock:
            self._frames.clear()
            self._bytes = 0


def render_signature(project_dict: dict, *extra: object) -> str:
    """Empreinte du rendu (projet sérialisé + réglages de l'aperçu)."""

    payload = json.dumps(
        [project_dict, *extra], sort_keys=True, separators=(",", ":"), default=str
    )
    return hashlib.blake2b(payload.encode("utf-8"), digest_size=16).hexdigest()


__all__ = ["FrameMemory", "StoredFrame", "render_signature"]
