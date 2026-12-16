from __future__ import annotations

from collections.abc import Callable
from time import perf_counter_ns


class PlaybackClock:
    """Timeline clock that never depends on a media decoder's state."""

    def __init__(self, now_ns: Callable[[], int] = perf_counter_ns) -> None:
        self._now_ns = now_ns
        self._duration_us = 0
        self._position_us = 0
        self._anchor_position_us = 0
        self._started_ns = 0
        self._running = False

    @property
    def duration_us(self) -> int:
        return self._duration_us

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def position_us(self) -> int:
        if not self._running:
            return self._position_us
        elapsed_us = max(0, (self._now_ns() - self._started_ns) // 1_000)
        return min(
            self._duration_us,
            self._anchor_position_us + elapsed_us,
        )

    def set_duration(self, duration_us: int) -> None:
        current = self.position_us
        self._duration_us = max(0, int(duration_us))
        self.seek(min(current, self._duration_us))

    def play(self) -> None:
        if self._running:
            return
        self._anchor_position_us = self._position_us
        self._started_ns = self._now_ns()
        self._running = True

    def pause(self) -> int:
        self._position_us = self.position_us
        self._running = False
        return self._position_us

    def seek(self, position_us: int) -> int:
        position = max(0, min(int(position_us), self._duration_us))
        self._position_us = position
        self._anchor_position_us = position
        if self._running:
            self._started_ns = self._now_ns()
        return position

    def stop(self) -> None:
        self._running = False
        self._position_us = 0
        self._anchor_position_us = 0
