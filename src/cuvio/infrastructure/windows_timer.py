"""Minuterie système précise pendant la lecture (V0.11.0).

Par défaut Windows ne réveille les programmes que tous les 15,6 ms. Les
diagnostics le montraient : les images de la lecture arrivaient avec 15 à
16 ms de retard, ce qui suffisait à en faire sauter ou doubler une sur trois
ou quatre secondes.  Comme les lecteurs vidéo, Cuvio demande une minuterie
à 1 ms, seulement pendant la lecture (pause = réglage normal rendu).
"""

from __future__ import annotations

import sys


class TimerResolution:
    def __init__(self, milliseconds: int = 1) -> None:
        self.milliseconds = max(1, int(milliseconds))
        self.active = False
        self.available = sys.platform == "win32"
        self.failures = 0

    def acquire(self) -> bool:
        if self.active or not self.available:
            return self.active
        try:
            import ctypes

            result = ctypes.windll.winmm.timeBeginPeriod(self.milliseconds)  # type: ignore[attr-defined]
        except (AttributeError, OSError):
            self.available = False
            return False
        self.active = result == 0  # TIMERR_NOERROR
        if not self.active:
            self.failures += 1
        return self.active

    def release(self) -> None:
        if not self.active:
            return
        self.active = False
        try:
            import ctypes

            ctypes.windll.winmm.timeEndPeriod(self.milliseconds)  # type: ignore[attr-defined]
        except (AttributeError, OSError):
            pass


__all__ = ["TimerResolution"]
