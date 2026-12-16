"""Niveaux du son joué, pour le vumètre (V0.13.5).

Le fil audio de la lecture mesure chaque morceau de son envoyé à la carte
son (crête et RMS par canal) et le range avec son instant sur la timeline.
Le vumètre lit le niveau de l'instant affiché, pas celui du son mis en
mémoire d'avance : l'aiguille suit ce qu'on entend.
"""

from __future__ import annotations

import threading
from bisect import bisect_right
from collections import deque

import numpy as np

MIN_DB = -60.0


def _db(value: float) -> float:
    return max(MIN_DB, 20.0 * float(np.log10(max(value, 1e-6))))


def pcm_levels(chunk: bytes, pcm_format: str, channels: int) -> tuple[float, float, float, float]:
    """(crête G, crête D, RMS G, RMS D) en dBFS d'un morceau de son entrelacé."""

    if pcm_format == "f32":
        samples = np.frombuffer(chunk[: len(chunk) - len(chunk) % 4], np.float32)
    else:
        samples = np.frombuffer(chunk[: len(chunk) - len(chunk) % 2], np.int16) / 32768.0
    channels = max(1, int(channels))
    usable = len(samples) - len(samples) % channels
    if usable <= 0:
        return MIN_DB, MIN_DB, MIN_DB, MIN_DB
    frames = samples[:usable].reshape(-1, channels).astype(np.float64)
    left = frames[:, 0]
    right = frames[:, 1] if channels > 1 else left
    return (_db(np.abs(left).max()), _db(np.abs(right).max()),
            _db(np.sqrt(np.mean(left * left))), _db(np.sqrt(np.mean(right * right))))


class AudioLevels:
    def __init__(self, capacity: int = 4000) -> None:
        self._times: deque[int] = deque(maxlen=capacity)
        self._values: deque[tuple[float, float, float, float]] = deque(maxlen=capacity)
        self._lock = threading.Lock()
        self.generation = 0

    def reset(self, generation: int = 0) -> None:
        with self._lock:
            self._times.clear()
            self._values.clear()
            self.generation = int(generation)

    def push(self, timeline_us: int, levels: tuple[float, float, float, float],
             generation: int = 0) -> None:
        with self._lock:
            if generation != self.generation:
                self._times.clear()
                self._values.clear()
                self.generation = int(generation)
            if self._times and timeline_us < self._times[-1]:
                self._times.clear()
                self._values.clear()
            self._times.append(int(timeline_us))
            self._values.append(levels)

    def at(self, timeline_us: int) -> tuple[float, float, float, float] | None:
        """Niveau du morceau joué à cet instant (None : rien de connu)."""

        with self._lock:
            if not self._times:
                return None
            times = list(self._times)
            index = bisect_right(times, int(timeline_us)) - 1
            if index < 0 or int(timeline_us) - times[index] > 200_000:
                return None
            return self._values[index]


AUDIO_LEVELS = AudioLevels()

__all__ = ["AUDIO_LEVELS", "AudioLevels", "MIN_DB", "pcm_levels"]
