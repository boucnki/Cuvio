"""Montage par le texte (V0.13.1).

La transcription s'affiche comme un texte. On sélectionne des mots (ou les
pauses « [pause 1,4 s] ») et on les barre (Suppr) ; « Repérer les euh » et « Repérer les
pauses » barrent d'un coup les hésitations et les silences trop longs.
« Appliquer » coupe les passages barrés dans toute la timeline, après avoir
recalé chaque coupe sur le son réel. Un seul Ctrl+Z annule tout.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, Qt, QThread, Signal
from PySide6.QtGui import QColor, QFont, QKeyEvent, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
)

from cuvio.core.models import Project
from cuvio.services.diagnostic_service import diagnostic_log
from cuvio.services.speech_edit import (
    DEFAULT_AIR_US,
    DEFAULT_PAUSE_US,
    Pause,
    SpokenWord,
    can_edit_by_text,
    find_fillers,
    find_pauses,
    load_envelope,
    refine_ranges,
    removal_ranges,
    spoken_words,
)


class RefineWorker(QThread):
    """Rend le son du montage (16 kHz) et recale les coupes dessus."""

    refined = Signal(object)
    failed = Signal(str)

    def __init__(self, project: Project, ranges, words, parent=None) -> None:
        super().__init__(parent)
        self._project = Project.from_dict(project.to_dict(include_sequences=False))
        self._ranges = list(ranges)
        self._words = list(words)

    def run(self) -> None:
        from cuvio.engines.export_engine import ExportEngine

        try:
            with tempfile.TemporaryDirectory(prefix="cutdeck_texte_", ignore_cleanup_errors=True) as folder:
                path = Path(folder) / "son.wav"
                ExportEngine().render_audio_mix(self._project, path)
                energy = load_envelope(path)
            ranges = refine_ranges(self._ranges, energy, self._words)
        except Exception as exc:  # noqa: BLE001 - sans recalage, on coupe quand même
            diagnostic_log("text_edit_refine_failed", level="WARNING", error=repr(exc))
            ranges = self._ranges
        self.refined.emit(ranges)


class _TextKeys(QObject):
    deletePressed = Signal()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt
        if event.type() == QEvent.Type.KeyPress and isinstance(event, QKeyEvent):
            if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
                self.deletePressed.emit()
                return True
        return False


class TextEditWindow(QDialog):
    applyRequested = Signal(object, int, int)   # passages, mots, pauses
    seekRequested = Signal(object)  # µs au-delà de 35 min 47 s

    def __init__(self, parent=None) -> None:
        super().__init__(parent, Qt.WindowType.Window)
        self.setWindowTitle("Montage par le texte — Cuvio")
        self.setModal(False)
        __import__("cuvio.ui.screen_fit", fromlist=["x"]).fit_window(self, 900, 640)
        self._project: Project | None = None
        self._words: list[SpokenWord] = []
        self._pauses: list[Pause] = []
        self._cut_words: set[int] = set()
        self._cut_pauses: set[int] = set()        # index du mot avant la pause
        self._spans: list[tuple[int, int, str, int]] = []   # début, fin, genre, clé
        self._identity = None
        self._worker: RefineWorker | None = None

        title = QLabel("Montage par le texte")
        title.setStyleSheet("font-size: 20px; font-weight: 700;")
        self.summary_label = QLabel("")
        self.summary_label.setStyleSheet("color: #aab8cf;")
        self.fillers_button = QPushButton("Repérer les « euh »")
        self.fillers_button.setToolTip(
            "Barre les hésitations (euh, hum, um…). Whisper ne les écrit que si la "
            "transcription a été faite avec « Écrire les « euh » ».")
        self.pauses_button = QPushButton("Repérer les pauses de plus de")
        self.pause_input = QDoubleSpinBox()
        self.pause_input.setRange(0.3, 5.0)
        self.pause_input.setSingleStep(0.1)
        self.pause_input.setDecimals(1)
        self.pause_input.setSuffix(" s")
        self.pause_input.setValue(DEFAULT_PAUSE_US / 1_000_000)
        self.air_input = QDoubleSpinBox()
        self.air_input.setRange(0.0, 1.0)
        self.air_input.setSingleStep(0.05)
        self.air_input.setDecimals(2)
        self.air_input.setSuffix(" s")
        self.air_input.setValue(DEFAULT_AIR_US / 1_000_000)
        self.air_input.setToolTip("Silence gardé de chaque côté d’une pause coupée.")
        self.clear_button = QPushButton("Tout garder")
        # V0.13.3 : tout ce que dit une personne (interview : couper les questions).
        self.speaker_combo = QComboBox()
        self.speaker_combo.setToolTip("Barre (ou garde) tout ce que dit une personne.")
        self.speaker_combo.hide()
        tools = QHBoxLayout()
        tools.addWidget(self.fillers_button)
        tools.addSpacing(12)
        tools.addWidget(self.pauses_button)
        tools.addWidget(self.pause_input)
        tools.addWidget(QLabel("en gardant"))
        tools.addWidget(self.air_input)
        tools.addStretch(1)
        tools.addWidget(self.speaker_combo)
        tools.addWidget(self.clear_button)

        self.text = QTextEdit()
        self.text.setReadOnly(True)
        self.text.setFont(QFont("Segoe UI", 12))
        self.text.setStyleSheet("QTextEdit { line-height: 150%; }")
        self._keys = _TextKeys(self)
        self.text.installEventFilter(self._keys)
        hint = QLabel(
            "Sélectionnez des mots puis Suppr (ou « Barrer / garder ») pour les couper ; "
            "recommencez pour les garder. Double-clic : aller à ce mot. "
            "Les pistes verrouillées (musique…) ne sont pas coupées.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #91a4c0;")
        self.toggle_button = QPushButton("Barrer / garder la sélection")
        self.cut_label = QLabel("")
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.hide()
        self.apply_button = QPushButton("Appliquer les coupes")
        self.apply_button.setProperty("accent", True)
        self.apply_button.setMinimumHeight(34)
        bottom = QHBoxLayout()
        bottom.addWidget(self.toggle_button)
        bottom.addWidget(self.cut_label, 1)
        bottom.addWidget(self.progress)
        bottom.addWidget(self.apply_button)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.addWidget(title)
        layout.addWidget(self.summary_label)
        layout.addLayout(tools)
        layout.addWidget(self.text, 1)
        layout.addWidget(hint)
        layout.addLayout(bottom)

        self.fillers_button.clicked.connect(self.mark_fillers)
        self.pauses_button.clicked.connect(self.mark_pauses)
        self.clear_button.clicked.connect(self.clear_marks)
        self.speaker_combo.activated.connect(self._speaker_chosen)
        self.toggle_button.clicked.connect(self.toggle_selection)
        self._keys.deletePressed.connect(self.toggle_selection)
        self.apply_button.clicked.connect(self._apply)
        self.text.viewport().installEventFilter(self)

    # ------------------------------------------------------------ données
    def set_project(self, project: Project) -> None:
        self._project = project
        identity = (id(project.subtitles), tuple(map(id, project.subtitles)),
                    project.subtitle_translated_from,
                    tuple((s.id, s.name, s.color) for s in project.speakers))
        if identity == self._identity:
            return
        self._identity = identity
        possible, reason = can_edit_by_text(project)
        self._words = spoken_words(project) if possible else []
        self._pauses = find_pauses(self._words, self._pause_us()) if possible else []
        self._cut_words.clear()
        self._cut_pauses.clear()
        for widget in (self.fillers_button, self.pauses_button, self.toggle_button,
                       self.clear_button, self.text):
            widget.setEnabled(possible)
        if not possible:
            self.text.setPlainText(reason)
            self.summary_label.setText("")
            self._spans = []
        else:
            from cuvio.core.subtitle_languages import language_name

            self.summary_label.setText(
                f"{language_name(project.subtitle_language)} • {len(self._words)} mots • "
                f"{len(self._pauses)} pause(s) de plus de {self.pause_input.value():.1f} s")
            self._render()
        self._fill_speakers()
        self._update_cut_label()

    def _pause_us(self) -> int:
        return round(self.pause_input.value() * 1_000_000)

    def _air_us(self) -> int:
        return round(self.air_input.value() * 1_000_000)

    # ------------------------------------------------------------- texte
    def _render(self) -> None:
        pauses = {pause.after: pause for pause in self._pauses}
        self.text.clear()
        cursor = self.text.textCursor()
        normal = QTextCharFormat()
        pause_format = QTextCharFormat()
        pause_format.setForeground(QColor("#7f8ea6"))
        self._spans = []
        speakers = {s.id: s for s in (self._project.speakers if self._project else [])}
        current = None
        for word in self._words:
            speaker = speakers.get(word.speaker)
            if speaker is not None and word.speaker != current:
                # Nom de la personne en début de paragraphe (non sélectionnable
                # pour une coupe : ce n'est pas un mot dit).
                if current is not None:
                    cursor.insertText("\n\n", normal)
                label_format = QTextCharFormat()
                label_format.setForeground(QColor(speaker.color))
                label_format.setFontWeight(QFont.Weight.Bold)
                cursor.insertText(f"{speaker.name} : ", label_format)
                current = word.speaker
            start = cursor.position()
            cursor.insertText(word.text, self._format("word", word.index, normal))
            self._spans.append((start, cursor.position(), "word", word.index))
            cursor.insertText(" ", normal)
            pause = pauses.get(word.index)
            if pause is not None:
                label = f"[pause {pause.duration_us / 1_000_000:.1f} s]".replace(".", ",")
                start = cursor.position()
                cursor.insertText(label, self._format("pause", word.index, pause_format))
                self._spans.append((start, cursor.position(), "pause", word.index))
                cursor.insertText(" ", normal)
        self.text.moveCursor(QTextCursor.MoveOperation.Start)

    def _fill_speakers(self) -> None:
        speakers = list(self._project.speakers) if self._project else []
        spoken = {word.speaker for word in self._words}
        speakers = [s for s in speakers if s.id in spoken]
        self.speaker_combo.blockSignals(True)
        self.speaker_combo.clear()
        self.speaker_combo.addItem("Barrer tout ce que dit…", "")
        for speaker in speakers:
            self.speaker_combo.addItem(speaker.name, speaker.id)
        self.speaker_combo.setCurrentIndex(0)
        self.speaker_combo.blockSignals(False)
        self.speaker_combo.setVisible(len(speakers) > 1)

    def _speaker_chosen(self, _index: int) -> None:
        speaker_id = self.speaker_combo.currentData()
        self.speaker_combo.setCurrentIndex(0)
        if not speaker_id:
            return
        indices = {w.index for w in self._words if w.speaker == speaker_id}
        if not indices:
            return
        if indices <= self._cut_words:
            self._cut_words -= indices        # déjà barré : on garde
        else:
            self._cut_words |= indices
        self._repaint([s for s in self._spans if s[2] == "word" and s[3] in indices])
        self._update_cut_label()

    def _format(self, kind: str, key: int, base: QTextCharFormat) -> QTextCharFormat:
        fmt = QTextCharFormat(base)
        cut = key in (self._cut_words if kind == "word" else self._cut_pauses)
        if cut:
            fmt.setFontStrikeOut(True)
            fmt.setForeground(QColor("#ff6b6b"))
            fmt.setBackground(QColor(255, 80, 80, 40))
        elif kind == "pause":
            fmt.setForeground(QColor("#7f8ea6"))
        return fmt

    def _repaint(self, items) -> None:
        cursor = self.text.textCursor()
        base = QTextCharFormat()
        for start, end, kind, key in items:
            cursor.setPosition(start)
            cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
            cursor.setCharFormat(self._format(kind, key, base))

    # ----------------------------------------------------------- actions
    def toggle_selection(self) -> None:
        cursor = self.text.textCursor()
        if not cursor.hasSelection():
            return
        low, high = cursor.selectionStart(), cursor.selectionEnd()
        touched = [span for span in self._spans if span[0] < high and span[1] > low]
        if not touched:
            return
        cut = all(
            (key in self._cut_words) if kind == "word" else (key in self._cut_pauses)
            for _s, _e, kind, key in touched)
        for _s, _e, kind, key in touched:
            target = self._cut_words if kind == "word" else self._cut_pauses
            if cut:
                target.discard(key)
            else:
                target.add(key)
        self._repaint(touched)
        self._update_cut_label()

    def mark_fillers(self) -> None:
        found = set(find_fillers(self._words)) - self._cut_words
        self._cut_words |= found
        self._repaint([s for s in self._spans if s[2] == "word" and s[3] in found])
        self._update_cut_label(extra=f"{len(found)} « euh » repéré(s)." if found else
                               "Aucun « euh » dans la transcription.")

    def mark_pauses(self) -> None:
        self._pauses = find_pauses(self._words, self._pause_us())
        self._cut_pauses = {pause.after for pause in self._pauses}
        self._render()
        self._update_cut_label(extra=f"{len(self._pauses)} pause(s) repérée(s).")

    def clear_marks(self) -> None:
        self._cut_words.clear()
        self._cut_pauses.clear()
        self._repaint(self._spans)
        self._update_cut_label()

    def ranges(self) -> list[tuple[int, int]]:
        pauses = [pause for pause in self._pauses if pause.after in self._cut_pauses]
        return removal_ranges(self._words, set(self._cut_words), pauses, air_us=self._air_us())

    def _update_cut_label(self, extra: str = "") -> None:
        ranges = self.ranges() if self._words else []
        removed = sum(b - a for a, b in ranges)
        text = (f"{len(self._cut_words)} mot(s), {len(self._cut_pauses)} pause(s) à couper • "
                f"{removed / 1_000_000:.1f} s retirée(s)") if ranges else "Rien à couper."
        self.cut_label.setText(text + (f"   {extra}" if extra else ""))
        self.apply_button.setEnabled(bool(ranges) and self._worker is None)

    def _apply(self) -> None:
        ranges = self.ranges()
        if not ranges or self._project is None or self._worker is not None:
            return
        kept = [word for word in self._words if word.index not in self._cut_words]
        self.progress.show()
        self.apply_button.setEnabled(False)
        self.cut_label.setText("Recalage des coupes sur le son…")
        worker = RefineWorker(self._project, ranges, kept, self)
        worker.refined.connect(self._refined)
        worker.finished.connect(self._worker_done)
        self._worker = worker
        worker.start()

    def _refined(self, ranges) -> None:
        self.applyRequested.emit(list(ranges), len(self._cut_words), len(self._cut_pauses))

    def _worker_done(self) -> None:
        worker, self._worker = self._worker, None
        if worker is not None:
            worker.deleteLater()
        self.progress.hide()
        self._identity = None
        if self._project is not None:
            self.set_project(self._project)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt
        if watched is self.text.viewport() and event.type() == QEvent.Type.MouseButtonDblClick:
            position = self.text.cursorForPosition(event.position().toPoint()).position()
            for start, end, kind, key in self._spans:
                if start <= position <= end and kind == "word":
                    word = next((w for w in self._words if w.index == key), None)
                    if word is not None:
                        self.seekRequested.emit(word.start_us)
                    break
        return super().eventFilter(watched, event)


__all__ = ["RefineWorker", "TextEditWindow"]
