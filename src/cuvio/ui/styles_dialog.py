"""Fenêtres de la V0.14.4 : « Mes styles » et « Chapitres YouTube »."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication, QDialog, QHBoxLayout, QInputDialog, QLabel, QListWidget, QListWidgetItem,
    QMessageBox, QPlainTextEdit, QPushButton, QVBoxLayout, QFileDialog,
)

from cuvio.services import my_styles


class MyStylesDialog(QDialog):
    """Enregistrer l'habillage du projet, ou appliquer un style enregistré."""

    def __init__(self, controller, parent=None, *, title_id: str | None = None,
                 clip_id: str | None = None) -> None:
        super().__init__(parent)
        self.controller = controller
        self.title_id = title_id
        self.clip_id = clip_id
        self.applied: dict | None = None
        self.setWindowTitle("Mes styles")
        self.resize(520, 420)
        self.hint = QLabel(
            "Un style = sous-titres (style, position, mots), style de titre, effets d’un clip "
            "et voix propre. Enregistre celui de ce projet, ou applique un style enregistré "
            "(un seul Ctrl+Z)."
        )
        self.hint.setWordWrap(True)
        self.hint.setStyleSheet("color:#9fb0cb;")
        self.list = QListWidget()
        self.list.itemDoubleClicked.connect(lambda _item: self.apply_selected())
        self.save_button = QPushButton("Enregistrer le style de ce projet…")
        self.apply_button = QPushButton("Appliquer")
        self.delete_button = QPushButton("Supprimer")
        self.close_button = QPushButton("Fermer")
        self.save_button.clicked.connect(self.save_current)
        self.apply_button.clicked.connect(self.apply_selected)
        self.delete_button.clicked.connect(self.delete_selected)
        self.close_button.clicked.connect(self.accept)
        self.preview = QLabel("")
        self.preview.setWordWrap(True)
        self.preview.setStyleSheet("color:#b8c4d8;")
        self.list.currentItemChanged.connect(lambda *_: self._show_preview())
        row = QHBoxLayout()
        row.addWidget(self.apply_button)
        row.addWidget(self.delete_button)
        row.addStretch(1)
        row.addWidget(self.close_button)
        layout = QVBoxLayout(self)
        layout.addWidget(self.hint)
        layout.addWidget(self.save_button)
        layout.addWidget(self.list, 1)
        layout.addWidget(self.preview)
        layout.addLayout(row)
        self.refresh()

    def refresh(self) -> None:
        self.list.clear()
        for bundle in my_styles.load_bundles():
            item = QListWidgetItem(f"{bundle['name']}  —  {my_styles.bundle_summary(bundle)}")
            item.setData(Qt.ItemDataRole.UserRole, bundle["name"])
            self.list.addItem(item)
        has = self.list.count() > 0
        self.apply_button.setEnabled(has)
        self.delete_button.setEnabled(has)
        if has:
            self.list.setCurrentRow(0)
        self._show_preview()

    def selected_name(self) -> str:
        item = self.list.currentItem()
        return str(item.data(Qt.ItemDataRole.UserRole)) if item is not None else ""

    def _show_preview(self) -> None:
        bundle = my_styles.bundle(self.selected_name()) if self.selected_name() else None
        if bundle is None:
            self.preview.setText("Aucun style enregistré pour l’instant." if not self.list.count() else "")
            return
        self.preview.setText("Contient : " + my_styles.bundle_summary(bundle) + ".")

    def save_current(self, name: str | None = None) -> bool:
        if name is None:
            name, ok = QInputDialog.getText(
                self, "Enregistrer le style", "Nom du style :",
                text=self.controller.project.name or "Mon style")
            if not ok:
                return False
        name = str(name).strip()
        if not name:
            return False
        bundle = self.controller.capture_style_bundle(
            name, title_id=self.title_id, clip_id=self.clip_id)
        my_styles.save_bundle(bundle)
        self.refresh()
        self.list.setCurrentRow(0)
        return True

    def apply_selected(self) -> bool:
        bundle = my_styles.bundle(self.selected_name()) if self.selected_name() else None
        if bundle is None:
            return False
        self.applied = self.controller.apply_style_bundle(bundle)
        self.accept()
        return True

    def delete_selected(self, *, confirm: bool = True) -> bool:
        name = self.selected_name()
        if not name:
            return False
        if confirm and QMessageBox.question(
                self, "Supprimer le style", f"Supprimer « {name} » de Mes styles ?") \
                != QMessageBox.StandardButton.Yes:
            return False
        my_styles.delete_bundle(name)
        self.refresh()
        return True


class ChaptersDialog(QDialog):
    """Le texte des chapitres YouTube, prêt à coller dans la description."""

    def __init__(self, result, parent=None) -> None:
        super().__init__(parent)
        self.result = result
        self.setWindowTitle("Chapitres YouTube")
        self.resize(480, 420)
        hint = QLabel(
            "Colle ce texte dans la description YouTube : les chapitres apparaissent sous la vidéo. "
            "Un marqueur = un chapitre (touche M, double-clic sur le marqueur pour le nommer)."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#9fb0cb;")
        self.text = QPlainTextEdit()
        self.text.setPlainText(result.text)
        self.text.setReadOnly(False)
        self.warnings = QLabel("\n".join("• " + w for w in result.warnings))
        self.warnings.setWordWrap(True)
        self.warnings.setStyleSheet("color:#f5c76b;")
        self.warnings.setVisible(bool(result.warnings))
        self.copy_button = QPushButton("Copier")
        self.save_button = QPushButton("Enregistrer en .txt…")
        self.close_button = QPushButton("Fermer")
        self.copy_button.clicked.connect(self.copy)
        self.save_button.clicked.connect(self.save)
        self.close_button.clicked.connect(self.accept)
        self.copy_button.setEnabled(bool(result.lines))
        self.save_button.setEnabled(bool(result.lines))
        row = QHBoxLayout()
        row.addWidget(self.copy_button)
        row.addWidget(self.save_button)
        row.addStretch(1)
        row.addWidget(self.close_button)
        layout = QVBoxLayout(self)
        layout.addWidget(hint)
        layout.addWidget(self.text, 1)
        layout.addWidget(self.warnings)
        layout.addLayout(row)

    def copy(self) -> None:
        QApplication.clipboard().setText(self.text.toPlainText())
        self.copy_button.setText("Copié ✓")

    def save(self) -> None:
        filename, _ = QFileDialog.getSaveFileName(
            self, "Enregistrer les chapitres", "chapitres.txt", "Texte (*.txt)")
        if filename:
            with open(filename, "w", encoding="utf-8") as handle:
                handle.write(self.text.toPlainText() + "\n")


__all__ = ["ChaptersDialog", "MyStylesDialog"]
