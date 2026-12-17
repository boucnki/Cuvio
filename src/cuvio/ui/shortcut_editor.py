"""Éditeur de raccourcis clavier (V0.14.1) : chaque commande du registre, son
raccourci principal et un alternatif, avec détection des conflits.

Les choix sont mémorisés pour l'utilisateur (réglages de Windows) et s'appliquent
tout de suite aux menus, à la palette Ctrl+K et aux infobulles.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QKeySequence
from PySide6.QtWidgets import (
    QTextBrowser, QDialog, QHBoxLayout, QKeySequenceEdit, QLabel, QLineEdit, QMessageBox, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QHeaderView, QAbstractItemView,
)

from cuvio.core.commands import Command, fold, normalize_shortcut
from cuvio.ui.command_center import CommandCenter


def shortcut_display(shortcuts) -> str:
    return "   ·   ".join(str(item) for item in shortcuts)


class ShortcutEditor(QDialog):
    def __init__(self, center: CommandCenter, parent=None) -> None:
        super().__init__(parent)
        self.center = center
        self.setWindowTitle("Raccourcis clavier")
        __import__("cuvio.ui.screen_fit", fromlist=["x"]).fit_window(self, 760, 560)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Chercher une commande ou un raccourci…")
        self.search.setClearButtonEnabled(True)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Commande", "Groupe", "Raccourcis"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)

        self.primary = QKeySequenceEdit()
        self.primary.setMaximumSequenceLength(1)
        self.alternate = QKeySequenceEdit()
        self.alternate.setMaximumSequenceLength(1)
        self.apply_button = QPushButton("Appliquer")
        self.clear_button = QPushButton("Retirer")
        self.reset_button = QPushButton("Rétablir")
        self.reset_all_button = QPushButton("Tout rétablir")
        self.message = QLabel("")
        self.message.setWordWrap(True)
        self.message.setStyleSheet("color:#9fb0cb;")
        self.hint = QLabel(
            "Choisis une commande, appuie sur la nouvelle combinaison de touches dans "
            "« Principal » (ou « Alternatif »), puis Appliquer."
        )
        self.hint.setWordWrap(True)
        self.hint.setStyleSheet("color:#8796ad;")

        form = QHBoxLayout()
        form.addWidget(QLabel("Principal"))
        form.addWidget(self.primary, 1)
        form.addWidget(QLabel("Alternatif"))
        form.addWidget(self.alternate, 1)
        buttons = QHBoxLayout()
        buttons.addWidget(self.apply_button)
        buttons.addWidget(self.clear_button)
        buttons.addWidget(self.reset_button)
        buttons.addStretch(1)
        buttons.addWidget(self.reset_all_button)
        layout = QVBoxLayout(self)
        layout.addWidget(self.search)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.hint)
        layout.addLayout(form)
        layout.addLayout(buttons)
        layout.addWidget(self.message)

        self.search.textChanged.connect(self._fill)
        self.table.itemSelectionChanged.connect(self._load_selected)
        self.apply_button.clicked.connect(self.apply_selected)
        self.clear_button.clicked.connect(self.clear_selected)
        self.reset_button.clicked.connect(self.reset_selected)
        self.reset_all_button.clicked.connect(self.reset_all)
        self._fill()

    # -- tableau ----------------------------------------------------------------

    def _rows(self) -> list[Command]:
        query = fold(self.search.text()).strip()
        tokens = query.split()
        found = []
        for command in self.center.registry:
            haystack = fold(
                f"{command.label} {command.group} {command.keywords} "
                f"{shortcut_display(command.shortcuts)}"
            )
            if all(token in haystack for token in tokens):
                found.append(command)
        return found

    def _fill(self, _text: str = "") -> None:
        keep = self.selected_id()
        commands = self._rows()
        self.table.setRowCount(len(commands))
        defaults = self.center.registry.default_shortcuts
        for row, command in enumerate(commands):
            changed = tuple(normalize_shortcut(s) for s in command.shortcuts) != tuple(
                normalize_shortcut(s) for s in defaults.get(command.id, command.shortcuts))
            cells = (command.label, command.group, shortcut_display(command.shortcuts))
            for column, value in enumerate(cells):
                item = QTableWidgetItem(value)
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, command.id)
                if column == 2 and changed:
                    item.setForeground(QColor("#f5c76b"))
                    item.setToolTip("Modifié (par défaut : "
                                    f"{shortcut_display(defaults.get(command.id, ())) or 'aucun'})")
                self.table.setItem(row, column, item)
            if command.id == keep:
                self.table.selectRow(row)

    def selected_id(self) -> str:
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        if not rows:
            return ""
        item = self.table.item(rows[0].row(), 0)
        return str(item.data(Qt.ItemDataRole.UserRole)) if item is not None else ""

    def select_command(self, command_id: str) -> None:
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item is not None and item.data(Qt.ItemDataRole.UserRole) == command_id:
                self.table.selectRow(row)
                return

    def _load_selected(self) -> None:
        command = self.center.registry.get(self.selected_id())
        shortcuts = list(command.shortcuts) if command is not None else []
        self.primary.setKeySequence(QKeySequence(shortcuts[0]) if shortcuts else QKeySequence())
        self.alternate.setKeySequence(
            QKeySequence(shortcuts[1]) if len(shortcuts) > 1 else QKeySequence())
        self.message.setText("")

    # -- actions ---------------------------------------------------------------------

    def _sequences(self) -> list[str]:
        values = []
        for edit in (self.primary, self.alternate):
            text = edit.keySequence().toString(QKeySequence.SequenceFormat.PortableText)
            if text:
                values.append(text)
        return values

    def apply_selected(self, *, confirm: bool = True) -> bool:
        command_id = self.selected_id()
        if not command_id:
            self.message.setText("Choisis d’abord une commande dans la liste.")
            return False
        sequences = self._sequences()
        conflicts = self.center.assign_shortcuts(command_id, sequences)
        if conflicts:
            names = ", ".join(f"{shortcut} → {label}" for shortcut, label in conflicts)
            if not confirm:
                self.message.setText(f"Déjà utilisé : {names}.")
                return False
            answer = QMessageBox.question(
                self, "Raccourci déjà utilisé",
                f"{names}.\n\nLe retirer de l’autre commande et l’affecter ici ?",
            )
            if answer != QMessageBox.StandardButton.Yes:
                self.message.setText("Aucun changement.")
                return False
            self.center.assign_shortcuts(command_id, sequences, replace=True)
        self.message.setText("Raccourci enregistré.")
        self._fill()
        return True

    def clear_selected(self) -> None:
        command_id = self.selected_id()
        if command_id:
            self.center.set_shortcuts(command_id, [])
            self.message.setText("Raccourci retiré.")
            self._fill()
            self._load_selected()

    def reset_selected(self) -> None:
        command_id = self.selected_id()
        if command_id:
            self.center.reset_shortcuts(command_id)
            self.message.setText("Raccourci d’origine rétabli.")
            self._fill()
            self._load_selected()

    def reset_all(self) -> None:
        self.center.reset_shortcuts()
        self.message.setText("Tous les raccourcis d’origine sont rétablis.")
        self._fill()
        self._load_selected()


def cheatsheet_html(center: CommandCenter) -> str:
    """Les raccourcis actuels (personnalisés compris), rangés par groupe."""

    from html import escape

    groups: dict[str, list[Command]] = {}
    for command in center.registry:
        if command.shortcuts:
            groups.setdefault(command.group, []).append(command)
    order = ["Lecture", "Timeline", "Édition", "Texte", "Affichage", "Médias", "Sous-titres",
             "Fichier", "Aide"]
    names = [g for g in order if g in groups] + [g for g in groups if g not in order]
    parts = ["<style>td{padding:2px 14px 2px 0}h3{margin:10px 0 2px}"
             "td.k{color:#f5c76b;white-space:nowrap}</style>"]
    for name in names:
        parts.append(f"<h3>{escape(name)}</h3><table>")
        for command in groups[name]:
            keys = " ou ".join(escape(item) for item in command.shortcuts)
            parts.append(f"<tr><td class='k'>{keys}</td><td>{escape(command.label)}</td></tr>")
        parts.append("</table>")
    return "".join(parts)


class ShortcutSheet(QDialog):
    """Aide-mémoire (touche ? ou F1) : toutes les touches, avec un lien vers l'éditeur."""

    def __init__(self, center: CommandCenter, parent=None) -> None:
        super().__init__(parent)
        self.center = center
        self.edit_requested = False
        self.setWindowTitle("Aide-mémoire des raccourcis")
        __import__("cuvio.ui.screen_fit", fromlist=["x"]).fit_window(self, 560, 620)
        self.view = QTextBrowser()
        self.view.setHtml(cheatsheet_html(center))
        edit = QPushButton("Modifier les raccourcis…")
        close = QPushButton("Fermer")
        edit.clicked.connect(self._edit)
        close.clicked.connect(self.accept)
        row = QHBoxLayout()
        row.addWidget(edit)
        row.addStretch(1)
        row.addWidget(close)
        layout = QVBoxLayout(self)
        layout.addWidget(self.view, 1)
        layout.addLayout(row)

    def _edit(self) -> None:
        self.edit_requested = True
        self.accept()


__all__ = ["ShortcutEditor", "ShortcutSheet", "cheatsheet_html", "shortcut_display"]
