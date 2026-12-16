"""Aperçu visuel des lignes d'un sous-titre (V0.13.10).

Les mots sont dessinés en pastilles, ligne par ligne, comme ils apparaîtront
dans la vidéo. Un clic choisit un mot (contour jaune) ; Entrée l'envoie à la
ligne du dessous, Suppr à la ligne du dessus, ← → passent au mot voisin.
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFontMetricsF, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

_PAD_X = 10.0
_PAD_Y = 4.0
_GAP = 6.0
_LINE_GAP = 8.0
_MARGIN = 10.0


class WordLayoutPreview(QWidget):
    wordChosen = Signal(int)
    moveRequested = Signal(int)      # +1 : ligne du dessous, -1 : ligne du dessus

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._words: list[str] = []
        self._lines: list[list[int]] = []
        self._chosen: int | None = None
        self._pending = False
        self._rects: dict[int, QRectF] = {}
        self.setMinimumHeight(104)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setToolTip(
            "Les mots comme ils s'affichent, ligne par ligne.\n"
            "Clique un mot, puis Entrée (ligne du dessous) ou Suppr (ligne du dessus)."
        )

    # -- données ---------------------------------------------------------------

    def set_layout(self, words: list[str], lines: list[list[int]], *,
                   pending: bool = False) -> None:
        self._words = list(words)
        self._lines = [list(line) for line in lines if line]
        self._pending = bool(pending)
        if self._chosen is not None and self._chosen >= len(self._words):
            self._chosen = None
        self.update()

    def chosen(self) -> int | None:
        return self._chosen

    def set_chosen(self, index: int | None) -> None:
        if index is not None and not 0 <= index < len(self._words):
            index = None
        if index == self._chosen:
            return
        self._chosen = index
        self.update()

    def lines(self) -> list[list[int]]:
        return [list(line) for line in self._lines]

    # -- géométrie ---------------------------------------------------------------

    def _chip_size(self, metrics: QFontMetricsF, word: str) -> tuple[float, float]:
        return metrics.horizontalAdvance(word) + 2 * _PAD_X, metrics.height() + 2 * _PAD_Y

    def _layout_rects(self) -> dict[int, QRectF]:
        metrics = QFontMetricsF(self.font())
        rects: dict[int, QRectF] = {}
        sizes = [[self._chip_size(metrics, self._words[i]) for i in line]
                 for line in self._lines]
        total = sum(max((h for _w, h in row), default=0.0) for row in sizes)
        total += _LINE_GAP * max(0, len(sizes) - 1)
        top = max(_MARGIN, (self.height() - total) / 2.0)
        for line, row in zip(self._lines, sizes):
            width = sum(w for w, _h in row) + _GAP * max(0, len(row) - 1)
            left = max(_MARGIN, (self.width() - width) / 2.0)
            height = max((h for _w, h in row), default=0.0)
            for index, (w, h) in zip(line, row):
                rects[index] = QRectF(left, top + (height - h) / 2.0, w, h)
                left += w + _GAP
            top += height + _LINE_GAP
        return rects

    def chip_rects(self) -> dict[int, QRectF]:
        return self._layout_rects()

    def chip_at(self, point: QPointF) -> int | None:
        rects = self._layout_rects()
        for index, rect in rects.items():
            if rect.contains(point):
                return index
        # Entre deux pastilles : la plus proche sur la même ligne.
        best, distance = None, None
        for index, rect in rects.items():
            padded = rect.adjusted(-_GAP, -_LINE_GAP / 2, _GAP, _LINE_GAP / 2)
            if padded.contains(point):
                value = abs(rect.center().x() - point.x())
                if distance is None or value < distance:
                    best, distance = index, value
        return best

    # -- dessin ---------------------------------------------------------------------

    def paintEvent(self, _event) -> None:  # noqa: D401 - Qt
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor("#312948"), 1.0))
        painter.setBrush(QColor("#100d19"))
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 8, 8)
        if not self._words:
            painter.setPen(QColor("#6f7f98"))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter,
                             "Choisis un sous-titre : ses lignes apparaissent ici")
            return
        rects = self._layout_rects()
        for number, line in enumerate(self._lines, start=1):
            first = rects.get(line[0])
            if first is None:
                continue
            painter.setPen(QColor("#564c74"))
            painter.drawText(QRectF(2, first.top(), _MARGIN + 6, first.height()),
                             Qt.AlignmentFlag.AlignCenter, str(number))
        for index, rect in rects.items():
            chosen = index == self._chosen
            painter.setPen(QPen(QColor("#f2c94c") if chosen else QColor("#443964"),
                                2.0 if chosen else 1.0))
            painter.setBrush(QColor(242, 201, 76, 46) if chosen else QColor("#211a36"))
            painter.drawRoundedRect(rect, 6, 6)
            painter.setPen(QColor("#ffffff") if chosen else QColor("#dfe6f2"))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._words[index])
        if self._pending:
            painter.setPen(QColor("#6f7f98"))
            painter.drawText(QRectF(self.rect()).adjusted(0, 0, -8, -4),
                             Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom,
                             "mise en page…")

    # -- souris et clavier ------------------------------------------------------------

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: D401 - Qt
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        index = self.chip_at(event.position())
        if index is not None:
            self._chosen = index
            self.update()
            self.wordChosen.emit(index)
        event.accept()

    def _key_action(self, key) -> str:
        if self._chosen is None:
            return ""
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            return "down"
        if key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            return "up"
        if key == Qt.Key.Key_Left:
            return "previous"
        if key == Qt.Key.Key_Right:
            return "next"
        if key == Qt.Key.Key_Escape:
            return "clear"
        return ""

    def event(self, event) -> bool:  # noqa: D401 - Qt
        if event.type() == QEvent.Type.ShortcutOverride and self._key_action(event.key()):
            # Suppr / Entrée vont au mot choisi, pas aux raccourcis de la fenêtre.
            event.accept()
            return True
        return super().event(event)

    def keyPressEvent(self, event) -> None:  # noqa: D401 - Qt
        action = self._key_action(event.key())
        if not action:
            super().keyPressEvent(event)
            return
        event.accept()
        if action in ("down", "up"):
            self.moveRequested.emit(1 if action == "down" else -1)
        elif action == "clear":
            self._chosen = None
            self.update()
        else:
            step = -1 if action == "previous" else 1
            index = max(0, min(len(self._words) - 1, int(self._chosen) + step))
            self._chosen = index
            self.update()
            self.wordChosen.emit(index)


__all__ = ["WordLayoutPreview"]
