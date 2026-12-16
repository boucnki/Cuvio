"""Surveillance du fil de l'interface (V0.13.9).

Un battement Qt toutes les 100 ms ; un fil à part regarde s'il arrive. Si
l'interface reste bloquée plus de ``STALL_MS``, l'endroit exact du code où
elle attend est noté dans le diagnostic (« ui_stall »), avec la durée totale
à la fin du blocage. Les chutes d'images de lecture deviennent mesurables
au lieu d'être devinées.
"""

from __future__ import annotations

import sys
import threading
import time
import traceback

from PySide6.QtCore import QObject, QTimer

from cuvio.services.diagnostic_service import diagnostic_log

BEAT_MS = 100
STALL_MS = 400
MAX_REPORTS = 25


class UiWatchdog(QObject):
    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._main_id = threading.main_thread().ident
        self._last_beat = time.monotonic()
        self._stall_started: float | None = None
        self._reports = 0
        self._stop = threading.Event()
        self._timer = QTimer(self)
        self._timer.setInterval(BEAT_MS)
        self._timer.timeout.connect(self._beat)
        self._thread = threading.Thread(target=self._watch, name="cuvio-ui-watchdog",
                                        daemon=True)

    def start(self) -> None:
        self._last_beat = time.monotonic()
        self._timer.start()
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._timer.stop()

    def _beat(self) -> None:
        now = time.monotonic()
        started = self._stall_started
        if started is not None:
            self._stall_started = None
            diagnostic_log("ui_stall_end", blocked_ms=round((now - started) * 1000.0))
        self._last_beat = now

    def _watch(self) -> None:
        while not self._stop.wait(BEAT_MS / 1000.0):
            late = time.monotonic() - self._last_beat
            if late * 1000.0 < STALL_MS or self._stall_started is not None:
                continue
            self._stall_started = self._last_beat
            if self._reports >= MAX_REPORTS:
                continue
            self._reports += 1
            frame = sys._current_frames().get(self._main_id)  # noqa: SLF001
            stack = traceback.format_stack(frame)[-12:] if frame is not None else []
            diagnostic_log(
                "ui_stall", level="WARNING", blocked_ms=round(late * 1000.0),
                stack="".join(stack)[-3500:],
            )


__all__ = ["UiWatchdog"]
