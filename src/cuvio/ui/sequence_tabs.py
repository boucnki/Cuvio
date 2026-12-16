"""Onglets des séquences au-dessus de la timeline (V0.14.6), comme Premiere.

Un onglet par séquence ; clic = ouvrir, double-clic = renommer, clic droit =
renommer / dupliquer / supprimer, « + » = nouvelle séquence, glisser un onglet
= changer l'ordre.
"""

from __future__ import annotations

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QMenu, QTabBar, QToolButton, QWidget


class SequenceTabs(QWidget):
    activateRequested = Signal(str)
    newRequested = Signal()
    renameRequested = Signal(str)
    duplicateRequested = Signal(str)
    deleteRequested = Signal(str)
    moveRequested = Signal(str, int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("sequenceTabs")
        self.tab_bar = QTabBar()
        self.tab_bar.setObjectName("sequenceTabBar")
        self.tab_bar.setDocumentMode(True)
        self.tab_bar.setExpanding(False)
        self.tab_bar.setMovable(True)
        self.tab_bar.setUsesScrollButtons(True)
        self.tab_bar.setElideMode(Qt.TextElideMode.ElideRight)
        self.tab_bar.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tab_bar.setStyleSheet(
            "QTabBar#sequenceTabBar::tab{padding:3px 12px;min-width:60px;max-width:220px;"
            "color:#9fb0cb;background:#151b25;border:1px solid #273142;border-bottom:none;"
            "border-top-left-radius:5px;border-top-right-radius:5px;margin-right:2px;}"
            "QTabBar#sequenceTabBar::tab:selected{color:#eef4ff;background:#1f2a3b;"
            "border-color:#3d5a8a;}"
            "QTabBar#sequenceTabBar::tab:hover{color:#e8eefb;}"
        )
        self.add_button = QToolButton()
        self.add_button.setText("+")
        self.add_button.setAutoRaise(True)
        self.add_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.add_button.setToolTip("Nouvelle séquence")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(6, 2, 6, 0)
        layout.setSpacing(4)
        layout.addWidget(self.tab_bar)
        layout.addWidget(self.add_button)
        layout.addStretch(1)
        self._ids: list[str] = []
        self._updating = False
        self.menu_shower = None          # (menu, pos) -> None ; remplacé par les tests
        self.tab_bar.currentChanged.connect(self._current_changed)
        self.tab_bar.tabBarDoubleClicked.connect(self._double_clicked)
        self.tab_bar.tabMoved.connect(self._tab_moved)
        self.tab_bar.customContextMenuRequested.connect(self._context_menu)
        self.add_button.clicked.connect(self.newRequested.emit)

    # -- contenu ----------------------------------------------------------------------

    def set_sequences(self, sequences: list[tuple[str, str]], active_id: str) -> None:
        self._updating = True
        try:
            while self.tab_bar.count():
                self.tab_bar.removeTab(0)
            self._ids = [sequence_id for sequence_id, _name in sequences]
            for sequence_id, name in sequences:
                index = self.tab_bar.addTab(name)
                self.tab_bar.setTabToolTip(index, f"{name} — double-clic pour renommer")
                self.tab_bar.setTabData(index, sequence_id)
            if active_id in self._ids:
                self.tab_bar.setCurrentIndex(self._ids.index(active_id))
        finally:
            self._updating = False

    def sequence_ids(self) -> list[str]:
        return [str(self.tab_bar.tabData(i)) for i in range(self.tab_bar.count())]

    def names(self) -> list[str]:
        return [self.tab_bar.tabText(i) for i in range(self.tab_bar.count())]

    def current_id(self) -> str:
        index = self.tab_bar.currentIndex()
        return str(self.tab_bar.tabData(index)) if index >= 0 else ""

    # -- événements --------------------------------------------------------------------

    def _current_changed(self, index: int) -> None:
        if self._updating or index < 0:
            return
        self.activateRequested.emit(str(self.tab_bar.tabData(index)))

    def _double_clicked(self, index: int) -> None:
        if index >= 0:
            self.renameRequested.emit(str(self.tab_bar.tabData(index)))

    def _tab_moved(self, _from: int, to: int) -> None:
        if self._updating:
            return
        self.moveRequested.emit(str(self.tab_bar.tabData(to)), int(to))

    def context_menu_for(self, index: int) -> QMenu | None:
        if index < 0:
            return None
        sequence_id = str(self.tab_bar.tabData(index))
        menu = QMenu(self)
        menu.addAction("Renommer…", lambda: self.renameRequested.emit(sequence_id))
        menu.addAction("Dupliquer", lambda: self.duplicateRequested.emit(sequence_id))
        menu.addSeparator()
        delete = menu.addAction("Supprimer la séquence", lambda: self.deleteRequested.emit(sequence_id))
        delete.setEnabled(self.tab_bar.count() > 1)
        menu.addSeparator()
        menu.addAction("Nouvelle séquence", self.newRequested.emit)
        return menu

    def _context_menu(self, pos: QPoint) -> None:
        menu = self.context_menu_for(self.tab_bar.tabAt(pos))
        if menu is None:
            return
        global_pos = self.tab_bar.mapToGlobal(pos)
        if self.menu_shower is not None:
            self.menu_shower(menu, global_pos)
        else:
            menu.exec(global_pos)


__all__ = ["SequenceTabs"]
