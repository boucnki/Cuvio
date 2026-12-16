"""Palette de commandes Ctrl+K (V0.14.0) : on tape ce qu'on veut faire.

Recherche floue (sans accents), récentes en haut quand rien n'est tapé,
raccourci affiché à droite, commande indisponible grisée avec sa raison.
Entrée lance la commande ; si elle est grisée, la raison s'affiche.
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QSize, Qt
from PySide6.QtGui import QColor, QKeyEvent
from PySide6.QtWidgets import (
    QDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QStyle,
    QStyledItemDelegate, QVBoxLayout,
)

from cuvio.core.commands import Command
from cuvio.ui.command_center import CommandCenter


SHORTCUT_ROLE = Qt.ItemDataRole.UserRole + 1


class _RowDelegate(QStyledItemDelegate):
    """Libellé à gauche, raccourci à droite ; grisé quand la commande ne peut pas partir."""

    def paint(self, painter, option, index) -> None:  # noqa: D401 - Qt
        painter.save()
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        if selected:
            painter.fillRect(option.rect, QColor("#50249b"))
        grey = index.data(Qt.ItemDataRole.ForegroundRole)
        painter.setPen(grey.color() if grey is not None and not selected else QColor("#e8eefb"))
        rect = option.rect.adjusted(10, 0, -10, 0)
        shortcut = str(index.data(SHORTCUT_ROLE) or "")
        if shortcut:
            painter.setPen(QColor("#9fb0cb") if selected else QColor("#6f7f98"))
            painter.drawText(rect, int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                             shortcut)
            painter.setPen(grey.color() if grey is not None and not selected else QColor("#e8eefb"))
        painter.drawText(rect, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                         str(index.data(Qt.ItemDataRole.DisplayRole) or ""))
        painter.restore()


class CommandPalette(QDialog):
    def __init__(self, center: CommandCenter, parent=None) -> None:
        super().__init__(parent)
        self.center = center
        self.setWindowTitle("Commandes")
        self.setModal(True)
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        self.setMinimumWidth(560)
        self.setStyleSheet(
            "CommandPalette{background:#181424;border:1px solid #3c325b;border-radius:10px;}"
            "QLineEdit{background:#100d19;border:1px solid #312948;border-radius:6px;"
            "padding:8px 10px;font-size:11pt;}"
            "QListWidget{background:transparent;border:none;outline:0;}"
            "QListWidget::item{padding:6px 8px;border-radius:5px;}"
            "QListWidget::item:selected{background:#50249b;}"
        )
        self.edit = QLineEdit()
        self.edit.setPlaceholderText("Que veux-tu faire ?  (ex. exporter, couper, sous-titres…)")
        self.edit.setClearButtonEnabled(True)
        self.list = QListWidget()
        self.list.setUniformItemSizes(True)
        self.list.setItemDelegate(_RowDelegate(self.list))
        self.list.setMinimumHeight(300)
        self.hint = QLabel("")
        self.hint.setStyleSheet("color:#8796ad;padding:2px 4px;")
        self.hint.setWordWrap(True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 10)
        layout.setSpacing(8)
        layout.addWidget(self.edit)
        layout.addWidget(self.list, 1)
        layout.addWidget(self.hint)
        self.edit.textChanged.connect(self._refill)
        self.list.itemActivated.connect(lambda _item: self._run_current())
        self.list.currentItemChanged.connect(lambda *_: self._show_hint())
        self.edit.installEventFilter(self)

    # -- affichage ---------------------------------------------------------------

    def open_palette(self) -> None:
        self.center.refresh()
        self.edit.clear()
        self._refill()
        parent = self.parentWidget()
        if parent is not None:
            width = max(self.minimumWidth(), min(680, parent.width() - 80))
            self.resize(width, 420)
            top = parent.mapToGlobal(parent.rect().topLeft())
            self.move(top.x() + (parent.width() - width) // 2, top.y() + 80)
        self.show()
        self.raise_()
        self.edit.setFocus()

    def commands_shown(self) -> list[Command]:
        shown = []
        for row in range(self.list.count()):
            command = self.list.item(row).data(Qt.ItemDataRole.UserRole)
            if isinstance(command, Command):
                shown.append(command)
        return shown

    def _refill(self, _text: str = "") -> None:
        self.list.clear()
        query = self.edit.text()
        results = self.center.registry.search(query)
        recent = set(self.center.registry.recent) if not query.strip() else set()
        for command in results:
            reason = self.center.availability(command)
            shortcut = command.shortcut_text()
            star = "↻ " if command.id in recent else ""
            text = f"{star}{command.current_label()}"
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, command)
            item.setData(SHORTCUT_ROLE, shortcut)
            item.setToolTip(reason or command.group)
            if reason:
                item.setForeground(QColor("#6f7f98"))
            item.setSizeHint(QSize(0, 30))
            self.list.addItem(item)
        if self.list.count():
            self.list.setCurrentRow(0)
        else:
            self.hint.setText("Aucune commande ne correspond.")
        self._show_hint()

    def _current_command(self) -> Command | None:
        item = self.list.currentItem()
        command = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        return command if isinstance(command, Command) else None

    def _show_hint(self) -> None:
        command = self._current_command()
        if command is None:
            return
        reason = self.center.availability(command)
        shortcut = f"  ·  {command.shortcut_text()}" if command.shortcut_text() else ""
        self.hint.setText(
            f"{command.group}{shortcut}" if not reason else f"Indisponible : {reason}"
        )

    # -- clavier -----------------------------------------------------------------------

    def eventFilter(self, watched, event) -> bool:  # noqa: D401 - Qt
        if watched is self.edit and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if key in (Qt.Key.Key_Down, Qt.Key.Key_Up):
                step = 1 if key == Qt.Key.Key_Down else -1
                row = max(0, min(self.list.count() - 1, self.list.currentRow() + step))
                self.list.setCurrentRow(row)
                return True
            if key in (Qt.Key.Key_PageDown, Qt.Key.Key_PageUp):
                step = 8 if key == Qt.Key.Key_PageDown else -8
                row = max(0, min(self.list.count() - 1, self.list.currentRow() + step))
                self.list.setCurrentRow(row)
                return True
        return super().eventFilter(watched, event)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: D401 - Qt
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._run_current()
            return
        super().keyPressEvent(event)

    def _run_current(self) -> None:
        command = self._current_command()
        if command is None:
            return
        reason = self.center.availability(command)
        if reason:
            self.hint.setText(f"Indisponible : {reason}")
            return
        self.accept()
        self.center.trigger(command.id)


__all__ = ["CommandPalette"]
