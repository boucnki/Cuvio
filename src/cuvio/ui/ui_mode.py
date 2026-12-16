"""Mode Simple / Avancé (V0.14.2).

Simple par défaut : l'écran montre l'essentiel de chaque outil, le reste se
range derrière un bouton « Avancé ▸ ». En mode Avancé, tout est visible et le
bouton disparaît. Le choix est mémorisé pour l'utilisateur (QSettings
``ui/mode``) ; un seul objet :func:`ui_mode` prévient toute l'interface quand
il change.
"""

from __future__ import annotations

from PySide6.QtCore import QObject, QSettings, Qt, Signal
from PySide6.QtWidgets import QToolButton, QVBoxLayout, QWidget

_MODE_KEY = "ui/mode"
SIMPLE = "simple"
# V0.14.6 : désactivé à la demande de Clément, à reprendre plus tard.
SIMPLE_MODE_AVAILABLE = False
ADVANCED = "advanced"


class UiMode(QObject):
    changed = Signal(bool)   # True : Simple

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._simple = self._load()

    @staticmethod
    def _load() -> bool:
        # V0.14.6 : le mode Simple est retiré pour l'instant (pas encore au
        # point) ; tout est toujours visible, quel que soit le réglage gardé.
        return False

    @property
    def simple(self) -> bool:
        return self._simple

    @property
    def advanced(self) -> bool:
        return not self._simple

    @property
    def label(self) -> str:
        return "Simple" if self._simple else "Avancé"

    def set_simple(self, simple: bool, *, save: bool = True) -> None:
        simple = False if not SIMPLE_MODE_AVAILABLE else bool(simple)
        if simple == self._simple:
            return
        self._simple = simple
        if save:
            try:
                QSettings().setValue(_MODE_KEY, SIMPLE if simple else ADVANCED)
            except Exception:  # noqa: BLE001
                pass
        self.changed.emit(simple)

    def toggle(self) -> None:
        self.set_simple(not self._simple)


_MODE: UiMode | None = None


def ui_mode() -> UiMode:
    global _MODE
    if _MODE is None:
        _MODE = UiMode()
    return _MODE


def reset_ui_mode_for_tests() -> None:
    """Oublie l'objet partagé (les tests changent de QSettings)."""

    global _MODE
    _MODE = None


class AdvancedGroup(QWidget):
    """« Avancé ▸ » : les réglages qu'on n'a pas besoin de voir tout le temps.

    En mode Simple, le contenu est replié derrière le bouton ; cliquer dessus
    le déplie pour cette fois. En mode Avancé, le contenu est toujours visible
    et le bouton n'apparaît pas.
    """

    def __init__(self, title: str = "Avancé", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._title = title
        self.header = QToolButton()
        self.header.setObjectName("advancedGroupHeader")
        self.header.setCheckable(True)
        self.header.setChecked(False)
        self.header.setCursor(Qt.CursorShape.PointingHandCursor)
        self.header.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.header.setAutoRaise(True)
        self.header.setStyleSheet(
            "QToolButton#advancedGroupHeader{color:#9fb0cb;border:none;padding:4px 2px;"
            "text-align:left;font-weight:600;}"
            "QToolButton#advancedGroupHeader:hover{color:#e8eefb;}"
        )
        self.body = QWidget()
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        self.body_layout.setSpacing(8)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(self.header)
        layout.addWidget(self.body)
        self.header.toggled.connect(lambda _on: self._apply())
        ui_mode().changed.connect(lambda _simple: self._apply())
        self._apply()

    # -- contenu ------------------------------------------------------------------

    def add(self, widget: QWidget) -> QWidget:
        """Déplace ``widget`` dans le groupe (il quitte sa disposition d'origine)."""

        parent_layout = widget.parentWidget().layout() if widget.parentWidget() else None
        if parent_layout is not None:
            parent_layout.removeWidget(widget)
        self.body_layout.addWidget(widget)
        return widget

    def add_layout(self, layout) -> None:
        self.body_layout.addLayout(layout)

    def widgets(self) -> list[QWidget]:
        found = []
        for index in range(self.body_layout.count()):
            item = self.body_layout.itemAt(index)
            if item is not None and item.widget() is not None:
                found.append(item.widget())
        return found

    # -- état ---------------------------------------------------------------------

    @property
    def expanded(self) -> bool:
        return self.body.isVisibleTo(self)

    def reveal(self) -> None:
        """Montre le contenu (même en mode Simple), par exemple quand un outil
        de la timeline ouvre un réglage avancé."""

        if ui_mode().simple:
            self.header.setChecked(True)
        self._apply()

    def _apply(self) -> None:
        simple = ui_mode().simple
        if simple:
            shown = self.header.isChecked()
            self.header.setVisible(True)
            self.header.setText(("▾ " if shown else "▸ ") + self._title)
            self.body.setVisible(shown)
        else:
            self.header.setVisible(False)
            self.body.setVisible(True)


__all__ = ["ADVANCED", "AdvancedGroup", "SIMPLE", "UiMode", "reset_ui_mode_for_tests", "ui_mode"]
