"""Vumètre stéréo à côté du lecteur (V0.13.5).

Deux barres (gauche, droite) de −60 à 0 dBFS : RMS en couleur pleine, crête
en trait clair, crête maximale retenue 1,5 s ; rouge au-dessus de −1 dBFS
(le son sature). Un clic remet le témoin de saturation à zéro.
"""

from __future__ import annotations

import time

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from cuvio.services.audio_levels import AUDIO_LEVELS, MIN_DB

HOLD_S = 1.5
FALL_DB_PER_S = 24.0


class LevelMeter(QWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setFixedWidth(30)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        self.setToolTip("Niveau du son (dBFS) : vert, jaune vers −12, rouge au-dessus "
                        "de −1 (saturation). Clic : remettre à zéro.")
        self._rms = [MIN_DB, MIN_DB]
        self._peak = [MIN_DB, MIN_DB]
        self._hold = [MIN_DB, MIN_DB]
        self._hold_time = [0.0, 0.0]
        self._clipped = False
        self._last = time.monotonic()

    def levels(self) -> tuple[list[float], list[float], list[float]]:
        return list(self._rms), list(self._peak), list(self._hold)

    @property
    def clipped(self) -> bool:
        return self._clipped

    def show_at(self, timeline_us: int) -> None:
        """Niveau du son joué à cet instant de la timeline."""

        found = AUDIO_LEVELS.at(int(timeline_us))
        now = time.monotonic()
        elapsed = max(0.0, now - self._last)
        self._last = now
        fall = FALL_DB_PER_S * elapsed
        values = found or (MIN_DB, MIN_DB, MIN_DB, MIN_DB)
        for side in (0, 1):
            peak, rms = values[side], values[2 + side]
            # Monte d'un coup, redescend doucement (lisible à l'œil).
            self._peak[side] = max(peak, self._peak[side] - fall)
            self._rms[side] = max(rms, self._rms[side] - fall)
            if peak >= self._hold[side] or now - self._hold_time[side] > HOLD_S:
                self._hold[side] = peak
                self._hold_time[side] = now
            if peak > -1.0:
                self._clipped = True
        self.update()

    def silence(self) -> None:
        self._rms = [MIN_DB, MIN_DB]
        self._peak = [MIN_DB, MIN_DB]
        self._hold = [MIN_DB, MIN_DB]
        self.update()

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt naming
        self._clipped = False
        self.update()
        super().mousePressEvent(event)

    @staticmethod
    def _y(rect: QRectF, db: float) -> float:
        ratio = (max(MIN_DB, min(0.0, db)) - MIN_DB) / -MIN_DB
        return rect.bottom() - ratio * rect.height()

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt naming
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#0d121a"))
        top = 12.0
        area = QRectF(3.0, top, self.width() - 6.0, self.height() - top - 4.0)
        painter.fillRect(QRectF(3.0, 2.0, self.width() - 6.0, 7.0),
                         QColor("#e5484d") if self._clipped else QColor("#2a3342"))
        width = (area.width() - 2.0) / 2.0
        for side in (0, 1):
            bar = QRectF(area.left() + side * (width + 2.0), area.top(), width, area.height())
            painter.fillRect(bar, QColor("#161d29"))
            level = self._rms[side]
            for low, high, color in ((MIN_DB, -12.0, "#3ccf7a"), (-12.0, -3.0, "#f2c94c"),
                                     (-3.0, 0.0, "#e5484d")):
                if level <= low:
                    continue
                y_top = self._y(bar, min(level, high))
                y_bottom = self._y(bar, low)
                painter.fillRect(QRectF(bar.left(), y_top, bar.width(), y_bottom - y_top),
                                 QColor(color))
            painter.setPen(QPen(QColor("#e8f0ff"), 1.2))
            y_peak = self._y(bar, self._peak[side])
            painter.drawLine(int(bar.left()), int(y_peak), int(bar.right()), int(y_peak))
            painter.setPen(QPen(QColor("#ffb347"), 1.0))
            y_hold = self._y(bar, self._hold[side])
            if self._hold[side] > MIN_DB:
                painter.drawLine(int(bar.left()), int(y_hold), int(bar.right()), int(y_hold))
        painter.setPen(QColor("#5b6b82"))
        for db in (-6, -12, -24, -48):
            y = self._y(area, db)
            painter.drawLine(int(area.left()), int(y), int(area.left() + 2), int(y))
        painter.end()


__all__ = ["LevelMeter"]
