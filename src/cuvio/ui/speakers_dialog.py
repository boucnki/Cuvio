"""Fenêtre « Qui parle ? » (V0.13.3) : reconnaître les personnes, les nommer,
choisir leur couleur, fusionner deux voix, colorer les sous-titres."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from cuvio.core.models import Project


def _duration_text(value_us: int) -> str:
    seconds = round(value_us / 1_000_000)
    minutes, seconds = divmod(seconds, 60)
    return f"{minutes} min {seconds:02d} s" if minutes else f"{seconds} s"


class SpeakersDialog(QDialog):
    detectRequested = Signal(object)          # nombre de personnes ou None (auto)
    cancelRequested = Signal()
    renameRequested = Signal(str, str)
    colorRequested = Signal(str, str)
    mergeRequested = Signal(str, str)         # personne retirée, personne gardée
    colorsToggled = Signal(bool)
    forgetRequested = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent, Qt.WindowType.Window)
        self.setWindowTitle("Qui parle ? — Cuvio")
        self.setModal(False)
        self.resize(640, 480)
        self._project: Project | None = None
        self._running = False

        intro = QLabel(
            "Cuvio écoute les voix de la transcription et reconnaît chaque personne "
            "(hors ligne). Les sous-titres sont coupés quand la personne change.")
        intro.setWordWrap(True)
        intro.setStyleSheet("color:#aab8cf;")
        self.count_combo = QComboBox()
        self.count_combo.addItem("Automatique", None)
        for count in range(1, 9):
            self.count_combo.addItem(f"{count} personne" + ("s" if count > 1 else ""), count)
        self.count_combo.setToolTip(
            "Nombre de personnes qui parlent. Si l’automatique en trouve une de trop "
            "(ou pas assez), indiquez-le ici et relancez.")
        self.detect_button = QPushButton("Reconnaître qui parle")
        self.detect_button.setProperty("accent", True)
        self.cancel_button = QPushButton("Annuler")
        self.cancel_button.setEnabled(False)
        top = QHBoxLayout()
        top.addWidget(QLabel("Personnes"))
        top.addWidget(self.count_combo)
        top.addWidget(self.detect_button, 1)
        top.addWidget(self.cancel_button)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.hide()
        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet("color:#91a4c0;")

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Couleur", "Nom", "Parle", "Même personne que…"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)

        self.colors_checkbox = QCheckBox("Colorer les sous-titres par personne")
        self.colors_checkbox.setToolTip(
            "Le texte de chaque sous-titre prend la couleur de la personne qui parle "
            "(lecteur et export).")
        self.forget_button = QPushButton("Oublier les personnes")
        bottom = QHBoxLayout()
        bottom.addWidget(self.colors_checkbox)
        bottom.addStretch(1)
        bottom.addWidget(self.forget_button)

        layout = QVBoxLayout(self)
        layout.addWidget(intro)
        layout.addLayout(top)
        layout.addWidget(self.progress_bar)
        layout.addWidget(self.status_label)
        layout.addWidget(self.table, 1)
        layout.addLayout(bottom)

        self.detect_button.clicked.connect(
            lambda: self.detectRequested.emit(self.count_combo.currentData()))
        self.cancel_button.clicked.connect(self.cancelRequested.emit)
        self.colors_checkbox.toggled.connect(self._colors_toggled)
        self.forget_button.clicked.connect(self.forgetRequested.emit)

    # ------------------------------------------------------------------ état
    def set_project(self, project: Project) -> None:
        from cuvio.services.speaker_assign import speaking_time

        self._project = project
        self.colors_checkbox.blockSignals(True)
        self.colors_checkbox.setChecked(bool(project.subtitle_speaker_colors))
        self.colors_checkbox.blockSignals(False)
        speakers = list(project.speakers)
        times = speaking_time(project.subtitles)
        self.table.setRowCount(len(speakers))
        for row, speaker in enumerate(speakers):
            color = QPushButton("")
            color.setFixedSize(46, 22)
            color.setStyleSheet(f"background:{speaker.color};border:1px solid #333;"
                                "border-radius:4px;")
            color.setToolTip("Changer la couleur")
            color.clicked.connect(lambda _c=False, s=speaker: self._pick_color(s.id, s.color))
            self.table.setCellWidget(row, 0, self._centered(color))
            name = QLineEdit(speaker.name)
            name.setMaxLength(60)
            name.editingFinished.connect(
                lambda s=speaker, field=name: self._renamed(s.id, s.name, field.text()))
            self.table.setCellWidget(row, 1, name)
            self.table.setCellWidget(row, 2, QLabel(" " + _duration_text(times.get(speaker.id, 0))))
            merge = QComboBox()
            merge.addItem("—", "")
            for other in speakers:
                if other.id != speaker.id:
                    merge.addItem(other.name, other.id)
            merge.setEnabled(len(speakers) > 1)
            merge.setToolTip("Deux voix reconnues séparément sont la même personne : "
                             "réunissez-les.")
            merge.activated.connect(
                lambda _i, s=speaker, box=merge: self._merge(s.id, box.currentData()))
            self.table.setCellWidget(row, 3, merge)
        can_detect = bool(project.subtitles) and not project.subtitle_translated_from
        self.detect_button.setEnabled(can_detect and not self._running)
        self.colors_checkbox.setEnabled(bool(speakers))
        self.forget_button.setEnabled(bool(speakers))
        if not self._running:
            if not project.subtitles:
                self.status_label.setText("Transcrivez d’abord le montage.")
            elif project.subtitle_translated_from:
                self.status_label.setText(
                    "La piste affichée est une traduction : affichez la langue d’origine.")
            elif not speakers:
                self.status_label.setText("Aucune personne reconnue pour l’instant.")
            else:
                self.status_label.setText(
                    "Renommez les personnes ici ; changez la personne d’un sous-titre "
                    "dans la fenêtre Sous-titres (colonne « Personne »).")

    @staticmethod
    def _centered(widget: QWidget) -> QWidget:
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(4, 2, 4, 2)
        row.addWidget(widget)
        return holder

    def set_running(self) -> None:
        self._running = True
        self._last_message = ""
        self.detect_button.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self.progress_bar.setValue(0)
        self.progress_bar.show()
        self.status_label.setText("Écoute des voix…")

    def set_progress(self, percent: int, message: str) -> None:
        self.progress_bar.setValue(max(0, min(100, int(percent))))
        self.status_label.setText(str(message))

    def set_finished(self, message: str = "") -> None:
        self._running = False
        self.cancel_button.setEnabled(False)
        self.progress_bar.hide()
        if self._project is not None:
            self.set_project(self._project)
        if message:
            self._last_message = message
        if getattr(self, "_last_message", ""):
            self.status_label.setText(self._last_message)

    # ---------------------------------------------------------- actions
    def _pick_color(self, speaker_id: str, current: str) -> None:
        color = QColorDialog.getColor(QColor(current), self, "Couleur de la personne")
        if color.isValid():
            self.colorRequested.emit(speaker_id, color.name())

    def _renamed(self, speaker_id: str, old: str, new: str) -> None:
        new = new.strip()
        if new and new != old:
            self.renameRequested.emit(speaker_id, new)

    def _merge(self, drop_id: str, keep_id) -> None:
        if keep_id:
            self.mergeRequested.emit(drop_id, str(keep_id))

    def _colors_toggled(self, enabled: bool) -> None:
        self.colorsToggled.emit(bool(enabled))


__all__ = ["SpeakersDialog"]
