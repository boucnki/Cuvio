"""Visite guidée en 5 étapes (V0.14.5).

Un voile sombre couvre la fenêtre, la zone expliquée reste éclairée, une bulle
dit quoi faire. Suivant / Précédent / Passer, Échap pour quitter, ← → pour
avancer. Proposée au premier lancement (QSettings ``tour/done``), relancée
depuis Aide › Visite guidée ou Ctrl+K.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QEvent, QPoint, QRect, QSettings, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

TOUR_DONE_KEY = "tour/done"


@dataclass
class TourStep:
    title: str
    text: str
    target: Callable[[], QWidget | None]
    # Prépare l'écran avant l'étape (ex. ouvrir l'onglet Assistant).
    prepare: Callable[[], None] | None = None
    # Bouton d'action facultatif dans la bulle : (libellé, action).
    action: tuple[str, Callable[[], None]] | None = None


def tour_done() -> bool:
    try:
        return str(QSettings().value(TOUR_DONE_KEY, "false")).lower() in ("true", "1")
    except Exception:  # noqa: BLE001
        return True


def set_tour_done(done: bool = True) -> None:
    try:
        QSettings().setValue(TOUR_DONE_KEY, bool(done))
    except Exception:  # noqa: BLE001
        pass


class GuidedTour(QWidget):
    finished = Signal(bool)       # True : visite allée au bout

    def __init__(self, window: QWidget, steps: list[TourStep]) -> None:
        super().__init__(window)
        self.window_ = window
        self.steps = list(steps)
        self.index = 0
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.bubble = QFrame(self)
        self.bubble.setObjectName("tourBubble")
        self.bubble.setStyleSheet(
            "QFrame#tourBubble{background:#1f1932;border:1px solid #7a4fc4;border-radius:10px;}"
            "QLabel{border:none;}"
            "QPushButton{padding:5px 12px;border-radius:6px;background:#2c214b;"
            "border:1px solid #4f3b8c;color:#eef4ff;}"
            "QPushButton#tourNext{background:#50249b;border-color:#672fc8;font-weight:650;}"
        )
        self.counter = QLabel("")
        self.counter.setStyleSheet("color:#8796ad;")
        self.title = QLabel("")
        self.title.setStyleSheet("font-size:12pt;font-weight:700;color:#eef4ff;")
        self.text = QLabel("")
        self.text.setWordWrap(True)
        self.text.setStyleSheet("color:#d9e1ef;")
        self.action_button = QPushButton("")
        self.skip_button = QPushButton("Passer")
        self.back_button = QPushButton("Précédent")
        self.next_button = QPushButton("Suivant")
        self.next_button.setObjectName("tourNext")
        self.skip_button.clicked.connect(lambda: self.close_tour(False))
        self.back_button.clicked.connect(self.back)
        self.next_button.clicked.connect(self.next)
        self.action_button.clicked.connect(self._run_action)
        buttons = QHBoxLayout()
        buttons.addWidget(self.skip_button)
        buttons.addStretch(1)
        buttons.addWidget(self.back_button)
        buttons.addWidget(self.next_button)
        layout = QVBoxLayout(self.bubble)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(6)
        layout.addWidget(self.counter)
        layout.addWidget(self.title)
        layout.addWidget(self.text)
        layout.addWidget(self.action_button)
        layout.addLayout(buttons)
        self.bubble.setFixedWidth(340)
        window.installEventFilter(self)
        self.hide()

    # -- navigation ----------------------------------------------------------------

    def start(self, index: int = 0) -> None:
        self.setGeometry(self.window_.rect())
        self.show()
        self.raise_()
        self.setFocus()
        self.go(index)

    def go(self, index: int) -> None:
        self.index = max(0, min(len(self.steps) - 1, int(index)))
        step = self.steps[self.index]
        if step.prepare is not None:
            try:
                step.prepare()
            except Exception:  # noqa: BLE001 - une étape ne doit jamais bloquer la visite
                pass
        self.counter.setText(f"Étape {self.index + 1} sur {len(self.steps)}")
        self.title.setText(step.title)
        self.text.setText(step.text)
        self.action_button.setVisible(step.action is not None)
        if step.action is not None:
            self.action_button.setText(step.action[0])
        self.back_button.setEnabled(self.index > 0)
        last = self.index == len(self.steps) - 1
        self.next_button.setText("Terminer" if last else "Suivant")
        self._place()
        self.update()

    def next(self) -> None:
        if self.index >= len(self.steps) - 1:
            self.close_tour(True)
            return
        self.go(self.index + 1)

    def back(self) -> None:
        if self.index > 0:
            self.go(self.index - 1)

    def close_tour(self, completed: bool) -> None:
        set_tour_done(True)
        self.hide()
        self.finished.emit(bool(completed))

    def _run_action(self) -> None:
        step = self.steps[self.index]
        if step.action is not None:
            step.action[1]()
            self.go(self.index)

    # -- géométrie ----------------------------------------------------------------------

    def target_rect(self) -> QRect:
        widget = self.steps[self.index].target() if self.steps else None
        if widget is None or not widget.isVisible():
            return QRect()
        top_left = widget.mapTo(self.window_, QPoint(0, 0))
        return QRect(top_left, widget.size()).adjusted(-4, -4, 4, 4)

    def _place(self) -> None:
        self.bubble.adjustSize()
        hole = self.target_rect()
        area = self.rect()
        size = self.bubble.sizeHint()
        width, height = self.bubble.width(), max(size.height(), self.bubble.height())
        if hole.isNull():
            x, y = (area.width() - width) // 2, (area.height() - height) // 2
        else:
            candidates = [
                (hole.right() + 14, hole.top()),                       # à droite
                (hole.left() - width - 14, hole.top()),                # à gauche
                (hole.left(), hole.bottom() + 14),                     # dessous
                (hole.left(), hole.top() - height - 14),               # dessus
            ]
            x, y = candidates[-1]
            for cx, cy in candidates:
                if 0 <= cx and cx + width <= area.width() and 0 <= cy + 0 and cy + height <= area.height():
                    x, y = cx, cy
                    break
            else:
                x = (area.width() - width) // 2
                y = (area.height() - height) // 2
        x = max(8, min(area.width() - width - 8, x))
        y = max(8, min(area.height() - height - 8, y))
        self.bubble.move(x, y)

    def paintEvent(self, event) -> None:  # noqa: D401 - Qt
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        veil = QPainterPath()
        veil.addRect(self.rect().toRectF() if hasattr(self.rect(), "toRectF") else self.rect())
        hole = self.target_rect()
        if not hole.isNull():
            spot = QPainterPath()
            spot.addRoundedRect(hole.toRectF() if hasattr(hole, "toRectF") else hole, 8, 8)
            veil = veil.subtracted(spot)
        painter.fillPath(veil, QColor(8, 6, 14, 175))
        if not hole.isNull():
            painter.setPen(QPen(QColor("#935eef"), 2))
            painter.drawRoundedRect(hole, 8, 8)

    # -- clavier et redimensionnement ------------------------------------------------------

    _KEYS = (Qt.Key.Key_Escape, Qt.Key.Key_Right, Qt.Key.Key_Left, Qt.Key.Key_Return,
             Qt.Key.Key_Enter, Qt.Key.Key_Space)

    def event(self, event) -> bool:  # noqa: D401 - Qt
        # Espace, ← → appartiennent à la visite, pas aux commandes de lecture.
        if event.type() == QEvent.Type.ShortcutOverride and event.key() in self._KEYS:
            event.accept()
            return True
        return super().event(event)

    def keyPressEvent(self, event) -> None:  # noqa: D401 - Qt
        key = event.key()
        if key == Qt.Key.Key_Escape:
            self.close_tour(False)
        elif key in (Qt.Key.Key_Right, Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.next()
        elif key == Qt.Key.Key_Left:
            self.back()
        else:
            event.accept()

    def mousePressEvent(self, event) -> None:  # noqa: D401 - Qt
        event.accept()          # le voile bloque les clics pendant la visite

    def eventFilter(self, watched, event) -> bool:  # noqa: D401 - Qt
        if watched is self.window_ and event.type() == QEvent.Type.Resize and self.isVisible():
            self.setGeometry(self.window_.rect())
            self._place()
        return False


__all__ = ["GuidedTour", "TOUR_DONE_KEY", "TourStep", "set_tour_done", "tour_done"]
