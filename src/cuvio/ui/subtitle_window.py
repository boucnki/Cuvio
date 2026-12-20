from __future__ import annotations

from copy import deepcopy

from PySide6.QtCore import QEvent, QSettings, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCloseEvent, QKeyEvent
from PySide6.QtWidgets import (
    QInputDialog,
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from cuvio.ui.subtitle_style_gallery import SubtitleStyleGallery
from cuvio.ui.word_layout_preview import WordLayoutPreview
from cuvio.core.models import Project, SubtitleCue, normalized_subtitles
from cuvio.services.diagnostic_service import diagnostic_log
from cuvio.services.subtitle_service import (
    SubtitleFormatError,
    format_timecode,
    load_srt,
    load_subtitles,
    parse_timecode,
    save_srt,
    save_subtitles,
    timeline_audio_signature,
)


def _has_cuda() -> bool:
    try:
        import ctranslate2

        return int(ctranslate2.get_cuda_device_count()) > 0
    except Exception:  # noqa: BLE001 - pas de CUDA : cas normal
        return False


# V0.13.6 : en dessous, Whisper hésitait (mot mal entendu possible).
UNCERTAIN_PROBABILITY = 0.45


def uncertain_words(cue: SubtitleCue) -> list[str]:
    if not cue.words or not cue.words_match_text():
        return []
    return [word.text for word in cue.words
            if word.probability is not None and word.probability < UNCERTAIN_PROBABILITY
            and any(ch.isalnum() for ch in word.text)]


def with_speaker_names(cues: list[SubtitleCue], names: dict[str, str]) -> list[SubtitleCue]:
    """Copies avec « Nom : » devant le texte, quand la personne change."""

    result = []
    previous = None
    for cue in sorted(cues, key=lambda item: (item.start_us, item.end_us)):
        name = names.get(cue.speaker)
        text = cue.text
        if name and cue.speaker != previous:
            text = f"{name} : {text}"
        previous = cue.speaker if name else previous
        result.append(SubtitleCue(id=cue.id, start_us=cue.start_us, end_us=cue.end_us,
                                  text=text, look=dict(cue.look), speaker=cue.speaker))
    return result


class SubtitleTableWidget(QTableWidget):
    deleteRequested = Signal()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Delete:
            self.deleteRequested.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class TranslationDialog(QDialog):
    """V0.13.0 : langue d'origine, langues cibles et façon de traduire."""

    def __init__(self, project: Project, parent=None) -> None:
        super().__init__(parent)
        from cuvio.core.subtitle_languages import LANGUAGES, MAIN_LANGUAGES, project_languages

        self.setWindowTitle("Traduire les sous-titres")
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(
            "Une nouvelle piste est créée pour chaque langue, aux mêmes temps. "
            "Elle reste modifiable comme les sous-titres d’origine."))
        form = QFormLayout()
        self.source_combo = QComboBox()
        for code, name, _native in LANGUAGES:
            self.source_combo.addItem(name, code)
        source = project.subtitle_language or "fr"
        self.source_combo.setCurrentIndex(max(0, self.source_combo.findData(source)))
        form.addRow("Langue d’origine", self.source_combo)
        layout.addLayout(form)
        layout.addWidget(QLabel("Traduire en :"))
        existing = set(project_languages(project)) - {project.subtitle_language}
        self._checks: list[tuple[str, QCheckBox]] = []
        grid = QFormLayout()
        main = [item for item in LANGUAGES if item[0] in MAIN_LANGUAGES]
        others = [item for item in LANGUAGES if item[0] not in MAIN_LANGUAGES]
        chunks = [main[:4], main[4:]] + [others[n:n + 5] for n in range(0, len(others), 5)]
        for chunk in chunks:
            row = QHBoxLayout()
            for code, name, _native in chunk:
                check = QCheckBox(name + (" (remplacée)" if code in existing else ""))
                self._checks.append((code, check))
                row.addWidget(check)
            row.addStretch(1)
            grid.addRow(row)
        layout.addLayout(grid)
        self.phrases_radio = QCheckBox(
            "Traduire par phrases entières (meilleure traduction, recommandé)")
        self.phrases_radio.setChecked(True)
        self.phrases_radio.setToolTip(
            "Les sous-titres d’une même phrase sont traduits ensemble, puis le "
            "texte traduit est réparti sur leurs temps.\nDécoché : chaque "
            "sous-titre est traduit seul (utile pour les sous-titres mot par mot).")
        layout.addWidget(self.phrases_radio)
        hint = QLabel("Hors ligne. Chaque paire de langues (20 à 40 Mo) est téléchargée "
                      "une seule fois ; sans modèle direct, la traduction passe par l’anglais.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #91a4c0;")
        layout.addWidget(hint)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("Annuler")
        ok = QPushButton("Traduire")
        ok.setDefault(True)
        cancel.clicked.connect(self.reject)
        ok.clicked.connect(self.accept)
        buttons.addWidget(cancel)
        buttons.addWidget(ok)
        layout.addLayout(buttons)
        self.source_combo.currentIndexChanged.connect(self._source_changed)
        self._source_changed()
        default_target = "en" if self.source_language() != "en" else "fr"
        for code, check in self._checks:
            if code == default_target:
                check.setChecked(True)

    def _source_changed(self, _index: int = 0) -> None:
        source = self.source_language()
        for code, check in self._checks:
            check.setEnabled(code != source)
            if code == source:
                check.setChecked(False)

    def source_language(self) -> str:
        return str(self.source_combo.currentData() or "fr")

    def targets(self) -> list[str]:
        return [code for code, check in self._checks if check.isChecked() and check.isEnabled()]

    def mode(self) -> str:
        return "phrases" if self.phrases_radio.isChecked() else "cues"


class SubtitleWindow(QDialog):
    transcriptionRequested = Signal(object)
    cancelRequested = Signal()
    subtitlesChanged = Signal(object, str, bool)
    seekRequested = Signal(object)  # µs au-delà de 35 min 47 s
    errorOccurred = Signal(str)
    shortcutIsolationChanged = Signal(bool)
    trackSettingsChanged = Signal(object)
    transcriptionProfileChanged = Signal(str)
    # (max words per caption — 0 = auto, max lines) — V0.4.8.3.1
    regroupRequested = Signal(int, int)
    # V0.4.8.4 : captions → editable titles on the timeline.
    convertToTitlesRequested = Signal()
    # V0.4.9.2 : remise en place après un changement de montage.
    shiftRequested = Signal(int)
    removeOutsideRequested = Signal()
    # V0.13.0 : langues des sous-titres.
    languageSwitchRequested = Signal(str)
    languageCodeRequested = Signal(str)
    languageRemoveRequested = Signal(str)
    translationRequested = Signal(object, str)    # langues cibles, mode
    translationCancelRequested = Signal()
    textEditRequested = Signal()    # V0.13.1
    cueSpeakerRequested = Signal(object, str)   # V0.13.3 : sous-titres, personne
    # V0.13.10 : lignes réellement affichées (calculées hors de l'interface).
    _linesReady = Signal(int, str, str, object)

    def __init__(self, parent=None) -> None:
        super().__init__(parent, Qt.WindowType.Window)
        self.setWindowTitle("Sous-titres — Cuvio")
        self.setModal(False)
        from cuvio.ui.screen_fit import fit_window

        fit_window(self, 1100, 780, 760, 520)
        self._project: Project | None = None
        self._cues: list[SubtitleCue] = []
        self._position_us = 0
        self._updating = False
        self._active_row = -1

        title = QLabel("Transcription et sous-titres")
        title.setStyleSheet("font-size: 20px; font-weight: 700;")
        self.summary_label = QLabel("Aucun sous-titre dans ce projet.")
        self.summary_label.setStyleSheet("color: #aab8cf;")
        self.stale_label = QLabel("")
        self.stale_label.setWordWrap(True)
        self.stale_label.setStyleSheet(
            "color: #f5c76b; background: #2b2519; padding: 7px; border-radius: 4px;"
        )
        self.stale_label.hide()
        self.shift_button = QPushButton("Décaler les sous-titres…")
        self.shift_button.setToolTip(
            "Avance ou recule tous les sous-titres (et leurs mots) du même nombre "
            "de secondes, par exemple après avoir rogné le début du clip."
        )
        self.remove_outside_button = QPushButton("Supprimer hors timeline")
        self.remove_outside_button.setToolTip(
            "Supprime les sous-titres qui commencent après la fin du montage."
        )
        self.repair_row = QHBoxLayout()
        self.repair_row.addWidget(self.shift_button)
        self.repair_row.addWidget(self.remove_outside_button)
        self.repair_row.addStretch(1)
        self.shift_button.hide()
        self.remove_outside_button.hide()
        self.shift_button.clicked.connect(self._ask_shift)
        self.remove_outside_button.clicked.connect(self.removeOutsideRequested.emit)

        self.burn_in_checkbox = QCheckBox("Incruster dans la vidéo")
        self.burn_in_checkbox.setToolTip(
            "Utilise le même rendu DirectWrite que les titres. Le fichier SRT "
            "reste disponible séparément."
        )
        self.punctuation_checkbox = QCheckBox("Sans virgules ni points")
        self.punctuation_checkbox.setToolTip(
            "Masque les virgules, points, points-virgules, deux-points et « … » dans\n"
            "la vidéo (lecteur et export). Le texte que tu édites et le fichier SRT\n"
            "gardent leur ponctuation ; « ? » et « ! » restent."
        )
        # V1.11.0 : aucune ponctuation du tout (ni « ? » ni « ! »).
        self.strong_punctuation_checkbox = QCheckBox("ni « ? » ni « ! »")
        self.strong_punctuation_checkbox.setToolTip(
            "Avec « Sans virgules ni points » : retire aussi les points d’interrogation\n"
            "et d’exclamation à l’image. Le texte édité et le SRT ne changent pas.")
        self.visible_checkbox = QCheckBox("Piste visible")
        self.locked_checkbox = QCheckBox("Verrouiller la piste")

        self.transcribe_button = QPushButton("Transcrire le montage")
        self.transcribe_button.setMinimumHeight(38)
        self.transcribe_button.setToolTip(
            "Crée les sous-titres depuis le mix audio exact de la timeline."
        )
        self.cancel_button = QPushButton("Annuler")
        self.cancel_button.setEnabled(False)
        # V0.13.0 : langue parlée (détection automatique ou choisie) et
        # qualité séparées. Data = code ISO, None = détection automatique.
        from cuvio.core.subtitle_languages import LANGUAGES, MAIN_LANGUAGES

        self.language_combo = QComboBox()
        self.language_combo.addItem("Détection automatique", None)
        for code, name, native in LANGUAGES:
            label = name if name == native else f"{name} — {native}"
            self.language_combo.addItem(label, code)
            if code == MAIN_LANGUAGES[-1]:
                self.language_combo.insertSeparator(self.language_combo.count())
        # V1.3.0 : détection automatique par défaut (une chanson anglaise était
        # transcrite « en français ») ; le dernier choix fait à la main est gardé.
        from PySide6.QtCore import QSettings

        remembered = str(QSettings().value("transcription/language", "") or "")
        index = self.language_combo.findData(remembered) if remembered else 0
        self.language_combo.setCurrentIndex(max(0, index))
        self.language_combo.activated.connect(
            lambda _i: QSettings().setValue(
                "transcription/language", self.language_combo.currentData() or ""))
        self.language_combo.setToolTip(
            "Langue parlée dans le montage. « Détection automatique » l’écoute "
            "d’abord (30 s), puis transcrit dans cette langue."
        )
        self.speakers_checkbox = QCheckBox("Reconnaître qui parle")
        self.speakers_checkbox.setToolTip(
            "Après la transcription, reconnaît les personnes qui parlent "
            "(fenêtre « Qui parle ? »).")
        # V1.11.0 : répliques rapides et voix superposées en dialogue à tirets.
        self.dialogue_checkbox = QCheckBox("Dialogues à tirets")
        self.dialogue_checkbox.setToolTip(
            "Quand plusieurs personnes parlent : deux répliques rapides, ou deux voix\n"
            "qui se superposent, partagent un sous-titre, une ligne chacune :\n"
            "« – Tu viens ?\n  – J’arrive. »\n"
            "Appliqué à la prochaine reconnaissance de qui parle.")
        self.fillers_checkbox = QCheckBox("Écrire les « euh »")
        self.fillers_checkbox.setToolTip(
            "Note aussi les hésitations (euh, hum…) pour pouvoir les couper avec "
            "« Montage par le texte ». Les sous-titres les montrent tant qu’elles "
            "ne sont pas coupées.")
        # V0.13.4 : mots que Whisper doit écrire tels quels.
        self.vocabulary_edit = QLineEdit()
        self.vocabulary_edit.setPlaceholderText(
            "Prénoms, titres, mots rares… ex. : Loulou, L’Île des souvenirs")
        self.vocabulary_edit.setToolTip(
            "Séparés par des virgules. La transcription les écrit tels quels "
            "(gardés d’un projet à l’autre).")
        self.vocabulary_edit.setText(str(QSettings().value("subtitles/vocabulary", "") or ""))
        self.vocabulary_edit.editingFinished.connect(
            lambda: QSettings().setValue("subtitles/vocabulary", self.vocabulary_edit.text()))
        self.quality_combo = QComboBox()
        self.quality_combo.addItem("Rapide", "fast")
        self.quality_combo.addItem("Précis (plus lent, moins d’oublis)", "precise")
        self.quality_combo.setToolTip(
            "Rapide : plusieurs fois plus rapide.\n"
            "Précis : le grand modèle, phrase après phrase ; moins de mots "
            "oubliés ou mal entendus, environ deux fois plus lent."
        )

        # V0.13.0 : pistes par langue et traduction hors ligne.
        self.track_language_combo = QComboBox()
        self.track_language_combo.setMinimumWidth(220)
        self.track_language_combo.setToolTip(
            "Piste de sous-titres affichée dans le lecteur, modifiée ici et "
            "incrustée à l’export. Chaque langue garde son texte et son style."
        )
        self.track_language_button = QPushButton("Langue…")
        self.track_language_button.setToolTip(
            "Langue du texte de la piste affichée (utile après l’import d’un SRT).")
        self.translate_button = QPushButton("Traduire en…")
        self.translate_button.setToolTip(
            "Crée une piste traduite (hors ligne, temps conservés). Le modèle de "
            "chaque paire de langues (20 à 40 Mo) est téléchargé une seule fois."
        )
        self.remove_language_button = QPushButton("Supprimer la langue")
        self._translating = False

        # Words / lines per caption: used by the next transcription and
        # re-applied at once to the current captions (word timings kept).
        self.words_combo = QComboBox()
        self.words_combo.addItem("Auto (phrases)", 0)
        for count in range(1, 13):
            self.words_combo.addItem(f"{count} mot" + ("s" if count > 1 else ""), count)
        self.words_combo.setToolTip(
            "Nombre maximum de mots par sous-titre.\n"
            "S’applique tout de suite aux sous-titres transcrits (sans relancer "
            "la reconnaissance) et aux prochaines transcriptions."
        )
        self.lines_combo = QComboBox()
        self.lines_combo.addItem("1 ligne", 1)
        self.lines_combo.addItem("2 lignes", 2)
        self.lines_combo.setCurrentIndex(1)


        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(True)
        self.progress_bar.hide()
        self.status_label = QLabel(
            "Le modèle est téléchargé au premier lancement, puis fonctionne localement. "
            "Il se prépare en arrière-plan dès l’ouverture de cette fenêtre."
        )
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet("color: #91a4c0;")

        self.table = SubtitleTableWidget(0, 5)
        # Small minimum (V0.4.9.11): the search bar takes its room when shown.
        self.table.setMinimumHeight(36)
        self.table.setHorizontalHeaderLabels(["#", "Début", "Fin", "Personne", "Texte"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)

        self.editor_group = QGroupBox("Sous-titre sélectionné")
        editor_layout = QFormLayout(self.editor_group)
        time_row = QHBoxLayout()
        self.start_edit = QLineEdit()
        self.start_edit.setPlaceholderText("00:00:00,000")
        self.end_edit = QLineEdit()
        self.end_edit.setPlaceholderText("00:00:02,000")
        time_row.addWidget(QLabel("Début"))
        time_row.addWidget(self.start_edit)
        time_row.addSpacing(12)
        time_row.addWidget(QLabel("Fin"))
        time_row.addWidget(self.end_edit)
        # V0.4.9.7: choose the keyword of the caption (big / coloured word of
        # Podcast, Hormozi, Surligneur…) without typing *stars*.
        time_row.addSpacing(12)
        time_row.addWidget(QLabel("Mot clé"))
        self.keyword_combo = QComboBox()
        self.keyword_combo.setMinimumWidth(170)
        self.keyword_combo.setToolTip(
            "Mot mis en avant par les styles à mot clé (Podcast, Hormozi, "
            "Surligneur, Emphasis…).\nAutomatique : Cuvio choisit le mot le plus fort."
        )
        self.keyword_combo.setEnabled(False)
        time_row.addWidget(self.keyword_combo)
        self.text_edit = QPlainTextEdit()
        self.text_edit.setPlaceholderText("Texte du sous-titre")
        self.text_edit.setMaximumHeight(60)
        self.apply_button = QPushButton("Appliquer les modifications")
        self.apply_button.setEnabled(False)
        # V0.4.9.11: own style / position of the selected caption.
        look_row = QHBoxLayout()
        look_row.addWidget(QLabel("Style"))
        self.cue_style_combo = QComboBox()
        self.cue_style_combo.setMinimumWidth(170)
        self.cue_style_combo.setToolTip(
            "Style propre à ce sous-titre. « Style de la piste » : le même que les autres."
        )
        self.cue_style_combo.setEnabled(False)
        look_row.addWidget(self.cue_style_combo)
        look_row.addSpacing(12)
        look_row.addWidget(QLabel("Position"))
        self.cue_position_input = QSpinBox()
        self.cue_position_input.setRange(4, 95)
        self.cue_position_input.setSuffix(" %")
        self.cue_position_input.setSpecialValueText("Piste")
        self.cue_position_input.setKeyboardTracking(False)
        self.cue_position_input.setToolTip(
            "Hauteur propre à ce sous-titre (5 % = en haut, 95 % = en bas).\n"
            "« Piste » : la position de tous les sous-titres."
        )
        self.cue_position_input.setEnabled(False)
        look_row.addWidget(self.cue_position_input)
        # V0.13.3 : personne qui parle (un ou plusieurs sous-titres choisis).
        look_row.addSpacing(12)
        look_row.addWidget(QLabel("Personne"))
        self.cue_speaker_combo = QComboBox()
        self.cue_speaker_combo.setMinimumWidth(140)
        self.cue_speaker_combo.setToolTip(
            "Personne qui dit ce(s) sous-titre(s). Plusieurs lignes peuvent être "
            "choisies à la fois.")
        self.cue_speaker_combo.setEnabled(False)
        look_row.addWidget(self.cue_speaker_combo)
        look_row.addSpacing(12)
        look_row.addWidget(self.apply_button, 1)
        # V0.13.8 / V0.13.10 : choisir où revenir à la ligne, sur un aperçu des
        # lignes telles qu'elles s'affichent (clic sur un mot, ↑ ↓).
        lines_row = QHBoxLayout()
        self.layout_preview = WordLayoutPreview()
        lines_row.addWidget(self.layout_preview, 1)
        lines_buttons = QVBoxLayout()
        self.join_button = QPushButton("↑ Mot à la ligne du dessus")
        self.join_button.setToolTip(
            "Le mot choisi remonte à la ligne du dessus (Suppr dans l'aperçu).\n"
            "Sans mot choisi, c'est le mot sous le curseur du texte."
        )
        self.break_button = QPushButton("↓ Mot à la ligne du dessous")
        self.break_button.setToolTip(
            "Le mot choisi passe à la ligne du dessous (Entrée dans l'aperçu).\n"
            "Ex. « positif » seul sur une ligne : choisis « être » et descends-le\n"
            "pour que « être positif » soient ensemble."
        )
        self.auto_lines_button = QPushButton("⚖ Lignes automatiques")
        self.auto_lines_button.setToolTip(
            "Efface les retours à la ligne choisis à la main : Cuvio coupe en lignes\n"
            "équilibrées (sur les sous-titres choisis, ou sur tous si aucun)."
        )
        for button in (self.join_button, self.break_button, self.auto_lines_button):
            button.setEnabled(False)
            lines_buttons.addWidget(button)
        lines_buttons.addStretch(1)
        lines_row.addLayout(lines_buttons)
        self._preview_token = 0
        self._preview_cue_id = ""
        self._preview_text = ""
        self._preview_memo: dict[tuple, tuple] = {}
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(40)
        self._preview_timer.timeout.connect(self._refresh_preview)
        editor_layout.addRow(time_row)
        editor_layout.addRow("Texte", self.text_edit)
        editor_layout.addRow("Lignes", lines_row)
        editor_layout.addRow(look_row)

        # V0.4.9.11: find / replace in every caption.
        self.search_bar = QWidget()
        search_row = QHBoxLayout(self.search_bar)
        search_row.setContentsMargins(0, 0, 0, 0)
        self.find_edit = QLineEdit()
        self.find_edit.setPlaceholderText("Rechercher…")
        self.find_edit.setClearButtonEnabled(True)
        self.replace_edit = QLineEdit()
        self.replace_edit.setPlaceholderText("Remplacer par…")
        self.find_next_button = QPushButton("Suivant")
        self.replace_button = QPushButton("Remplacer")
        self.replace_all_button = QPushButton("Tout remplacer")
        self.find_status_label = QLabel("")
        self.find_status_label.setStyleSheet("color:#8796ad;")
        search_row.addWidget(self.find_edit, 2)
        search_row.addWidget(self.find_next_button)
        search_row.addWidget(self.replace_edit, 2)
        search_row.addWidget(self.replace_button)
        search_row.addWidget(self.replace_all_button)
        search_row.addWidget(self.find_status_label, 1)

        self.add_button = QPushButton("+ Ajouter")
        self.split_button = QPushButton("Scinder")
        self.merge_button = QPushButton("Fusionner")
        self.delete_button = QPushButton("Supprimer")
        # V0.13.6 : aller au prochain sous-titre dont un mot est incertain.
        self.review_button = QPushButton("À vérifier")
        self.review_button.setToolTip(
            "Va au prochain sous-titre qui contient un mot mal entendu possible "
            "(⚠ dans la liste, mots en infobulle).")
        self.review_button.setEnabled(False)
        self.review_button.clicked.connect(self._next_uncertain)
        self.search_toggle_button = QPushButton("Rechercher…")
        self.search_toggle_button.setCheckable(True)
        self.search_toggle_button.setToolTip("Rechercher / remplacer dans tous les sous-titres")

        self.import_button = QPushButton("Importer SRT / VTT…")
        self.export_button = QPushButton("Exporter SRT / VTT…")
        self.convert_button = QPushButton("Convertir en titres…")
        self.convert_button.setToolTip(
            "Crée un titre modifiable par sous-titre (même texte, style et "
            "position) puis masque la piste de sous-titres."
        )
        self.text_edit_button = QPushButton("Montage par le texte…")
        self.text_edit_button.setToolTip(
            "Couper des mots, des « euh » et des pauses en les barrant dans la transcription.")
        self.text_edit_button.clicked.connect(self.textEditRequested.emit)
        # V0.13.3 : qui parle ?
        from cuvio.ui.speakers_dialog import SpeakersDialog

        self.speakers_dialog = SpeakersDialog(self)
        self.speakers_button = QPushButton("Qui parle ?…")
        self.speakers_button.setToolTip(
            "Reconnaître les personnes qui parlent, les nommer et colorer leurs sous-titres.")
        self.speakers_button.clicked.connect(self.open_speakers_dialog)

        self.style_gallery = SubtitleStyleGallery(columns=9, thumbnail_width=100)
        self.style_gallery.trackChangeRequested.connect(self.trackSettingsChanged.emit)
        self._build_tabs(title)

        self.transcribe_button.clicked.connect(self._request_transcription)
        self.cancel_button.clicked.connect(self._cancel_clicked)
        self.table.itemSelectionChanged.connect(self._selection_changed)
        # V0.13.4 : clic droit → personne qui parle.
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._table_menu)
        self.table.cellDoubleClicked.connect(lambda _row, _column: self.text_edit.setFocus())
        self.apply_button.clicked.connect(self._apply_editor)
        self.break_button.clicked.connect(lambda: self._move_line_break(1))
        self.layout_preview.moveRequested.connect(self._move_line_break)
        self.layout_preview.wordChosen.connect(self._preview_word_chosen)
        self.text_edit.cursorPositionChanged.connect(self._cursor_moved)
        self._linesReady.connect(self._lines_ready)
        self.join_button.clicked.connect(lambda: self._move_line_break(-1))
        self.auto_lines_button.clicked.connect(self._auto_lines)
        self.keyword_combo.activated.connect(self._keyword_chosen)
        self.cue_style_combo.activated.connect(self._cue_style_chosen)
        self.cue_position_input.valueChanged.connect(self._cue_position_changed)
        self.cue_speaker_combo.activated.connect(self._cue_speaker_chosen)
        self.find_edit.returnPressed.connect(self._find_next)
        self.search_toggle_button.toggled.connect(self._toggle_search)
        self.find_next_button.clicked.connect(self._find_next)
        self.replace_button.clicked.connect(self._replace_current)
        self.replace_all_button.clicked.connect(self._replace_all)
        self.add_button.clicked.connect(self._add_cue)
        self.split_button.clicked.connect(self._split_cue)
        self.merge_button.clicked.connect(self._merge_cues)
        self.delete_button.clicked.connect(self.delete_selected)
        self.table.deleteRequested.connect(self.delete_selected)
        self.import_button.clicked.connect(self._import_srt)
        self.export_button.clicked.connect(self._export_srt)
        self.convert_button.clicked.connect(self._convert_to_titles)
        self.burn_in_checkbox.toggled.connect(self._burn_in_toggled)
        self.punctuation_checkbox.toggled.connect(self._punctuation_toggled)
        self.strong_punctuation_checkbox.toggled.connect(self._strong_punctuation_toggled)
        self.dialogue_checkbox.toggled.connect(self._dialogue_toggled)
        # V1.7.0 : « Rapide » (large-v3-turbo, par lots) par défaut partout. « Précis »
        # (large-v3 à la suite) prenait 5 min 30 pour 16 min de vidéo sur une GTX 1650,
        # trois à quatre fois plus pour un gain minime. Le choix fait ensuite est retenu.
        settings = QSettings()
        if not settings.value("subtitles/quality_v170", False, type=bool):
            settings.setValue("subtitles/quality_v170", True)
            settings.setValue("subtitles/quality", "fast")
        saved = settings.value("subtitles/quality", "")
        if saved not in ("fast", "precise"):
            saved = "fast"
        self.quality_combo.setCurrentIndex(max(0, self.quality_combo.findData(saved)))
        self.quality_combo.currentIndexChanged.connect(
            lambda _index: QSettings().setValue("subtitles/quality", self.transcription_profile()))
        self.quality_combo.currentIndexChanged.connect(
            lambda _index: self.transcriptionProfileChanged.emit(self.transcription_profile())
        )
        self.track_language_combo.activated.connect(self._track_language_chosen)
        self.track_language_button.clicked.connect(self._ask_track_language)
        self.translate_button.clicked.connect(self._ask_translation)
        self.remove_language_button.clicked.connect(self._ask_remove_language)
        self.visible_checkbox.toggled.connect(self._visible_toggled)
        self.locked_checkbox.toggled.connect(self._locked_toggled)
        self.words_combo.currentIndexChanged.connect(self._grouping_changed)
        self.lines_combo.currentIndexChanged.connect(self._grouping_changed)

    def _cancel_clicked(self) -> None:
        if self._translating:
            self.translationCancelRequested.emit()
        else:
            self.cancelRequested.emit()

    @property
    def cues(self) -> list[SubtitleCue]:
        return deepcopy(self._cues)

    def set_project(self, project: Project) -> None:
        self._project = project
        self._updating = True
        self.burn_in_checkbox.setChecked(bool(project.subtitle_track.burn_in))
        self.punctuation_checkbox.setChecked(bool(project.subtitle_track.hide_punctuation))
        self.strong_punctuation_checkbox.setChecked(
            bool(project.subtitle_track.hide_all_punctuation))
        self.strong_punctuation_checkbox.setEnabled(
            bool(project.subtitle_track.hide_punctuation) and not project.subtitle_track.locked)
        self.dialogue_checkbox.setChecked(bool(project.subtitle_track.dialogue_dashes))
        self.visible_checkbox.setChecked(bool(project.subtitle_track.visible))
        self.locked_checkbox.setChecked(bool(project.subtitle_track.locked))
        words_index = self.words_combo.findData(int(project.subtitle_track.max_words))
        self.words_combo.setCurrentIndex(max(0, words_index))
        lines_index = self.lines_combo.findData(min(2, int(project.subtitle_track.max_lines)))
        self.lines_combo.setCurrentIndex(max(0, lines_index))
        self._updating = False
        self.style_gallery.set_project(project)
        self._preview_timer.start()
        self._update_locked_state()
        self._refresh_languages()
        self.speakers_dialog.set_project(project)
        signature = tuple((s.id, s.name, s.color) for s in project.speakers)
        speakers_changed = signature != getattr(self, "_speaker_signature", None)
        self._speaker_signature = signature
        # Fast path (V0.4.9.1): cue objects are replaced, never edited in
        # place, so the same objects mean the same captions — no need to
        # serialise thousands of cues on every project change.
        identity = (id(project.subtitles), tuple(map(id, project.subtitles)))
        selected = [self._cues[row].id for row in self._selected_rows()
                    if 0 <= row < len(self._cues)]
        if identity == getattr(self, "_source_identity", None):
            if speakers_changed:
                self._refresh_table()
                self._restore_selection(selected)
            self._update_summary()
            return
        self._source_identity = identity
        incoming = [cue.to_dict() for cue in project.subtitles]
        current = [cue.to_dict() for cue in self._cues]
        if incoming != current:
            self._cues = [SubtitleCue.from_dict(item) for item in incoming]
            self._refresh_table()
            if selected and set(selected) <= {cue.id for cue in self._cues}:
                self._restore_selection(selected)   # V0.13.3 : personne changée
        elif speakers_changed:
            self._refresh_table()
            self._restore_selection(selected)
        else:
            self._update_summary()

    def _restore_selection(self, cue_ids: list[str]) -> None:
        """Sélection remise après un rafraîchissement, sans déplacer la lecture."""

        if not cue_ids:
            return
        wanted = set(cue_ids)
        model = self.table.selectionModel()
        model.blockSignals(True)
        self.table.clearSelection()
        for row, cue in enumerate(self._cues):
            if cue.id in wanted:
                model.select(self.table.model().index(row, 0),
                             model.SelectionFlag.Select | model.SelectionFlag.Rows)
        model.blockSignals(False)
        self.table.viewport().update()
        self._no_seek = True
        try:
            self._selection_changed()
        finally:
            self._no_seek = False

    def _burn_in_toggled(self, enabled: bool) -> None:
        if self._updating or self._project is None:
            return
        self.trackSettingsChanged.emit({"burn_in": bool(enabled)})

    def _punctuation_toggled(self, enabled: bool) -> None:
        self.strong_punctuation_checkbox.setEnabled(bool(enabled))
        if self._updating or self._project is None:
            return
        if enabled:
            self.trackSettingsChanged.emit({"hide_punctuation": True})
        else:
            self.trackSettingsChanged.emit({"hide_punctuation": False,
                                            "hide_all_punctuation": False})

    def _strong_punctuation_toggled(self, enabled: bool) -> None:
        if self._updating or self._project is None:
            return
        values = {"hide_all_punctuation": bool(enabled)}
        if enabled:
            values["hide_punctuation"] = True
        self.trackSettingsChanged.emit(values)

    def _dialogue_toggled(self, enabled: bool) -> None:
        if self._updating or self._project is None:
            return
        self.trackSettingsChanged.emit({"dialogue_dashes": bool(enabled)})

    def _visible_toggled(self, enabled: bool) -> None:
        if self._updating or self._project is None:
            return
        self.trackSettingsChanged.emit({"visible": bool(enabled)})

    def _locked_toggled(self, enabled: bool) -> None:
        if self._updating or self._project is None:
            return
        self.trackSettingsChanged.emit({"locked": bool(enabled)})

    def _ask_shift(self) -> None:
        seconds, accepted = QInputDialog.getDouble(
            self,
            "Décaler les sous-titres",
            "Décalage en secondes (négatif = plus tôt).\n"
            "Exemple : début du clip rogné de 5,5 s → -5,5",
            0.0, -3600.0, 3600.0, 2,
        )
        if accepted and abs(seconds) >= 0.001:
            self.shiftRequested.emit(round(seconds * 1_000_000))

    def _convert_to_titles(self) -> None:
        if not self._cues:
            return
        answer = QMessageBox.question(
            self,
            "Convertir en titres",
            f"Créer {len(self._cues)} titre(s) modifiable(s) sur la timeline ?\n\n"
            "Les sous-titres restent dans le projet (export SRT) mais ne sont "
            "plus incrustés. Les animations mot à mot ne sont pas reprises. "
            "Ctrl+Z annule la conversion.",
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.convertToTitlesRequested.emit()

    def _grouping_changed(self, _index: int = 0) -> None:
        if self._updating or self._project is None:
            return
        self.regroupRequested.emit(
            int(self.words_combo.currentData() or 0),
            int(self.lines_combo.currentData() or 2),
        )

    def _update_locked_state(self) -> None:
        locked = bool(self._project and self._project.subtitle_track.locked)
        self.burn_in_checkbox.setEnabled(not locked)
        self.punctuation_checkbox.setEnabled(not locked)
        self.strong_punctuation_checkbox.setEnabled(
            not locked and self.punctuation_checkbox.isChecked())
        self.visible_checkbox.setEnabled(self._project is not None)
        self.locked_checkbox.setEnabled(self._project is not None)
        for widget in (
            self.transcribe_button,
            self.language_combo,
            self.quality_combo,
            self.words_combo,
            self.lines_combo,
            self.start_edit,
            self.end_edit,
            self.text_edit,
            self.apply_button,
            self.break_button,
            self.join_button,
            self.auto_lines_button,
            self.add_button,
            self.split_button,
            self.merge_button,
            self.delete_button,
            self.import_button,
            self.convert_button,
        ):
            widget.setEnabled(not locked)

    def select_cue(self, cue_id: str) -> None:
        for row, cue in enumerate(self._cues):
            if cue.id == str(cue_id):
                self.table.clearSelection()
                self.table.selectRow(row)
                self.table.scrollToItem(self.table.item(row, 0))
                return

    def set_position(self, position_us: int) -> None:
        self._position_us = max(0, int(position_us))
        active = next(
            (
                index
                for index, cue in enumerate(self._cues)
                if cue.start_us <= self._position_us < cue.end_us
            ),
            -1,
        )
        if active == self._active_row:
            return
        self._active_row = active
        self._paint_active_row()

    def set_transcription_running(self) -> None:
        self.transcribe_button.setEnabled(False)
        self.language_combo.setEnabled(False)
        self.quality_combo.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self.progress_bar.setValue(0)
        self.progress_bar.show()
        self.status_label.setText("Préparation de la transcription…")

    def set_transcription_progress(self, percent: int, message: str) -> None:
        self.progress_bar.setValue(max(0, min(100, int(percent))))
        self.status_label.setText(str(message))

    def set_transcription_completed(self, cues: list[SubtitleCue]) -> None:
        self._set_running(False)
        self.status_label.setText(
            f"Transcription terminée : {len(cues)} sous-titre(s). Vérifiez le texte avant l’export."
        )

    def set_transcription_failed(self, message: str) -> None:
        self._set_running(False)
        self.status_label.setText("La transcription a échoué.")
        self.errorOccurred.emit(message)

    def set_transcription_cancelled(self) -> None:
        self._set_running(False)
        self.status_label.setText("Transcription annulée.")

    def delete_selected(self) -> None:
        if self._project is not None and self._project.subtitle_track.locked:
            self.errorOccurred.emit("La piste de sous-titres est verrouillée.")
            return
        rows = self._selected_rows()
        if not rows:
            return
        for row in reversed(rows):
            del self._cues[row]
        self._commit("Suppression de sous-titres")

    def closeEvent(self, event: QCloseEvent) -> None:
        self.hide()
        event.ignore()

    def event(self, event: QEvent) -> bool:
        if event.type() == QEvent.Type.WindowActivate:
            self.shortcutIsolationChanged.emit(True)
        elif event.type() in {
            QEvent.Type.WindowDeactivate,
            QEvent.Type.Hide,
        }:
            self.shortcutIsolationChanged.emit(False)
        return super().event(event)

    def _set_running(self, running: bool) -> None:
        locked = bool(self._project and self._project.subtitle_track.locked)
        self.transcribe_button.setEnabled(not running and not locked)
        self.language_combo.setEnabled(not running and not locked)
        self.quality_combo.setEnabled(not running and not locked)
        self.vocabulary_edit.setEnabled(not running and not locked)
        self.cancel_button.setEnabled(running)
        if not running:
            self.progress_bar.hide()

    def _request_transcription(self) -> None:
        if self._project is None:
            self.errorOccurred.emit("Aucun projet n’est ouvert.")
            return
        if self._project.subtitle_track.locked:
            self.errorOccurred.emit("La piste de sous-titres est verrouillée.")
            return
        if self._cues:
            answer = QMessageBox.question(
                self,
                "Remplacer les sous-titres ?",
                "La transcription remplacera les sous-titres actuels. Continuer ?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        QSettings().setValue("subtitles/vocabulary", self.vocabulary_edit.text())
        self.transcriptionRequested.emit(
            (self.language_combo.currentData(), self.transcription_profile(),
             self.fillers_checkbox.isChecked(), self.speakers_checkbox.isChecked(),
             self.vocabulary_edit.text()))

    # -- disposition (V0.13.4 : trois onglets) -------------------------------

    def _build_tabs(self, title: QLabel) -> None:
        """« Transcription et style » / « Texte » ; la langue et la progression
        restent visibles."""

        title.setText("Sous-titres")
        header = QHBoxLayout()
        header.addWidget(title)
        header.addSpacing(12)
        header.addWidget(self.summary_label, 1)

        # Piste affichée (langue) et traduction, toujours à portée.
        self.track_more_button = QToolButton()
        self.track_more_button.setText("⋯")
        self.track_more_button.setToolTip("Langue de la piste, supprimer une langue")
        self.track_more_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        track_menu = QMenu(self.track_more_button)
        track_menu.addAction("Langue de cette piste…", self.track_language_button.click)
        track_menu.addAction("Supprimer cette langue", self.remove_language_button.click)
        self.track_more_button.setMenu(track_menu)
        self.track_language_button.hide()
        self.remove_language_button.hide()
        top = QHBoxLayout()
        top.addWidget(QLabel("Piste"))
        top.addWidget(self.track_language_combo)
        top.addWidget(self.translate_button)
        top.addWidget(self.track_more_button)
        top.addStretch(1)
        top.addWidget(self.punctuation_checkbox)
        top.addWidget(self.strong_punctuation_checkbox)
        top.addSpacing(10)
        top.addWidget(self.burn_in_checkbox)
        # Gardés pour le code existant, invisibles dans la fenêtre épurée :
        # leurs réglages sont dans l'onglet Texte.
        for hidden in (self.track_language_button, self.remove_language_button):
            top.addWidget(hidden)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)

        # 1) Transcription et style (V0.13.5 : un seul onglet, demande de
        # Clément) : la transcription tient sur trois lignes, la galerie de
        # styles prend le reste de la hauteur.
        main = QWidget()
        main_layout = QVBoxLayout(main)
        main_layout.setContentsMargins(4, 10, 4, 4)
        main_layout.setSpacing(8)
        self.transcribe_button.setMinimumWidth(220)
        self.language_combo.setMaximumWidth(260)
        self.quality_combo.setMaximumWidth(280)
        first = QHBoxLayout()
        first.addWidget(self.transcribe_button)
        first.addWidget(self.cancel_button)
        first.addSpacing(14)
        first.addWidget(QLabel("Langue parlée"))
        first.addWidget(self.language_combo)
        first.addSpacing(10)
        first.addWidget(QLabel("Qualité"))
        first.addWidget(self.quality_combo)
        first.addStretch(1)
        main_layout.addLayout(first)
        second = QHBoxLayout()
        second.addWidget(QLabel("Mots à reconnaître"))
        second.addWidget(self.vocabulary_edit, 1)
        second.addSpacing(14)
        second.addWidget(self.speakers_checkbox)
        second.addWidget(self.dialogue_checkbox)
        second.addWidget(self.fillers_checkbox)
        second.addSpacing(14)
        second.addWidget(QLabel("Découpage"))
        second.addWidget(self.words_combo)
        second.addWidget(self.lines_combo)
        main_layout.addLayout(second)
        after = QHBoxLayout()
        for button in (self.text_edit_button, self.speakers_button, self.import_button,
                       self.export_button, self.convert_button):
            after.addWidget(button)
        after.addStretch(1)
        main_layout.addLayout(after)
        line = QWidget()
        line.setFixedHeight(1)
        line.setStyleSheet("background:#312948;")
        main_layout.addWidget(line)
        main_layout.addWidget(self.style_gallery, 1)
        self.tabs.addTab(main, "Transcription et style")

        # 3) Texte : liste, édition, personne.
        text = QWidget()
        text_layout = QVBoxLayout(text)
        text_layout.setContentsMargins(4, 8, 4, 4)
        tools = QHBoxLayout()
        for button in (self.add_button, self.split_button, self.merge_button,
                       self.delete_button, self.search_toggle_button, self.review_button):
            tools.addWidget(button)
        tools.addStretch(1)
        tools.addWidget(self.visible_checkbox)
        tools.addWidget(self.locked_checkbox)
        text_layout.addLayout(tools)
        self.search_bar.setVisible(False)
        text_layout.addWidget(self.search_bar)
        text_layout.addWidget(self.table, 1)
        text_layout.addWidget(self.editor_group)
        self.tabs.addTab(text, "Texte")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(6)
        layout.addLayout(header)
        layout.addWidget(self.stale_label)
        layout.addLayout(self.repair_row)
        layout.addLayout(top)
        layout.addWidget(self.tabs, 1)
        layout.addWidget(self.progress_bar)
        layout.addWidget(self.status_label)
        try:
            index = int(QSettings().value("subtitles/tab2", 0) or 0)
        except (TypeError, ValueError):
            index = 0
        self.tabs.setCurrentIndex(max(0, min(self.tabs.count() - 1, index)))
        self.tabs.currentChanged.connect(lambda i: QSettings().setValue("subtitles/tab2", int(i)))

    def show_tab(self, name: str) -> None:
        """« transcribe », « style » (même onglet) ou « text »."""

        self.tabs.setCurrentIndex(1 if name == "text" else 0)

    def transcription_profile(self) -> str:
        return str(self.quality_combo.currentData() or "fast")

    # -- langues (V0.13.0) ----------------------------------------------------

    def _refresh_languages(self) -> None:
        from cuvio.core.subtitle_languages import find_track, project_languages, track_label

        project = self._project
        combo = self.track_language_combo
        combo.blockSignals(True)
        combo.clear()
        codes = project_languages(project) if project is not None else []
        for code in codes:
            if code == project.subtitle_language:
                label = track_label(code, project.subtitle_translated_from)
                count = len(project.subtitles)
            else:
                track = find_track(project, code)
                label = track_label(code, track.translated_from if track else "")
                count = len(track.cues) if track else 0
            combo.addItem(f"{label} — {count} sous-titre(s)", code)
        if not codes:
            combo.addItem("Aucune piste", "")
        combo.setCurrentIndex(0)
        combo.blockSignals(False)
        has_cues = bool(project and project.subtitles)
        busy = self._translating
        combo.setEnabled(len(codes) > 1 and not busy)
        self.track_language_button.setEnabled(has_cues and not busy)
        self.translate_button.setEnabled(has_cues and not busy)
        self.remove_language_button.setEnabled(len(codes) > 1 and not busy)

    def _track_language_chosen(self, _index: int) -> None:
        code = self.track_language_combo.currentData()
        if self._project is not None and code and code != self._project.subtitle_language:
            self.languageSwitchRequested.emit(str(code))

    def _ask_track_language(self) -> None:
        from cuvio.core.subtitle_languages import LANGUAGES

        if self._project is None:
            return
        names = [name for _code, name, _native in LANGUAGES]
        codes = [code for code, _name, _native in LANGUAGES]
        current = self._project.subtitle_language
        index = codes.index(current) if current in codes else 0
        name, accepted = QInputDialog.getItem(
            self, "Langue de cette piste",
            "Langue du texte de la piste affichée\n(utile après l’import d’un fichier SRT) :",
            names, index, False)
        if accepted:
            self.languageCodeRequested.emit(codes[names.index(name)])

    def _ask_translation(self) -> None:
        if self._project is None or not self._project.subtitles:
            return
        dialog = TranslationDialog(self._project, self)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.targets():
            if dialog.source_language() != self._project.subtitle_language:
                self.languageCodeRequested.emit(dialog.source_language())
            self.translationRequested.emit(dialog.targets(), dialog.mode())

    def _ask_remove_language(self) -> None:
        from cuvio.core.subtitle_languages import language_name

        if self._project is None:
            return
        code = self._project.subtitle_language
        answer = QMessageBox.question(
            self, "Supprimer la langue",
            f"Supprimer la piste « {language_name(code)} » ? (Ctrl+Z l’annule)")
        if answer == QMessageBox.StandardButton.Yes:
            self.languageRemoveRequested.emit(code)

    def set_translation_running(self) -> None:
        self._translating = True
        self.cancel_button.setEnabled(True)
        self.progress_bar.setValue(0)
        self.progress_bar.show()
        self.status_label.setText("Préparation de la traduction…")
        self._refresh_languages()

    def set_translation_progress(self, percent: int, message: str) -> None:
        self.set_transcription_progress(percent, message)

    def set_translation_finished(self, message: str = "") -> None:
        self._translating = False
        self._set_running(False)
        if message:
            self.status_label.setText(message)
        self._refresh_languages()

    def is_translating(self) -> bool:
        return self._translating

    def _selection_changed(self) -> None:
        rows = self._selected_rows()
        enabled = len(rows) == 1
        locked = bool(self._project and self._project.subtitle_track.locked)
        self.apply_button.setEnabled(enabled and not locked)
        self.break_button.setEnabled(enabled and not locked)
        self.join_button.setEnabled(enabled and not locked)
        self.auto_lines_button.setEnabled(bool(self._cues) and not locked)
        self.split_button.setEnabled(enabled and not locked)
        self.merge_button.setEnabled(len(rows) >= 2 and not locked)
        self.delete_button.setEnabled(bool(rows) and not locked)
        if not enabled:
            self._fill_speaker_combo(rows, enabled=not locked)
            self.start_edit.clear()
            self.end_edit.clear()
            self.text_edit.clear()
            self._fill_keyword_combo(None)
            self._fill_look_controls(None)
            self._preview_timer.start()
            return
        cue = self._cues[rows[0]]
        self._fill_speaker_combo(rows, enabled=not locked)
        self.start_edit.setText(format_timecode(cue.start_us))
        self.end_edit.setText(format_timecode(cue.end_us))
        self.text_edit.setPlainText(cue.text)
        self._fill_keyword_combo(cue, enabled=not locked)
        self._fill_look_controls(cue, enabled=not locked)
        self._preview_timer.start()
        if not getattr(self, "_no_seek", False):
            self.seekRequested.emit(cue.start_us)

    # -- own look of one caption (V0.4.9.11) --------------------------------

    def _fill_look_controls(self, cue: SubtitleCue | None, *, enabled: bool = True) -> None:
        from cuvio.core.subtitle_styles import SUBTITLE_STYLES
        from cuvio.services.user_styles import load_user_styles

        combo = self.cue_style_combo
        combo.blockSignals(True)
        combo.clear()
        combo.addItem("Style de la piste", "")
        for definition in SUBTITLE_STYLES:
            combo.addItem(definition.label, f"builtin:{definition.style_id}")
        for item in load_user_styles():
            combo.addItem(f"★ {item['name']}", f"user:{item['name']}")
        current = ""
        if cue is not None and cue.look.get("style_id"):
            current = cue.look.get("_label") or f"builtin:{cue.look['style_id']}"
        combo.setCurrentIndex(max(0, combo.findData(current)))
        combo.setEnabled(cue is not None and enabled)
        combo.blockSignals(False)
        spin = self.cue_position_input
        spin.blockSignals(True)
        position = cue.look.get("position_y_percent") if cue is not None else None
        spin.setValue(int(round(float(position))) if position is not None else spin.minimum())
        spin.setEnabled(cue is not None and enabled)
        spin.blockSignals(False)

    def _selected_cue_index(self) -> int | None:
        if self._project is not None and self._project.subtitle_track.locked:
            self.errorOccurred.emit("La piste de sous-titres est verrouillée.")
            return None
        rows = self._selected_rows()
        return rows[0] if len(rows) == 1 else None

    def _cue_style_chosen(self, _position: int) -> None:
        row = self._selected_cue_index()
        if row is None:
            return
        cue = self._cues[row]
        choice = str(self.cue_style_combo.currentData() or "")
        look = {k: v for k, v in cue.look.items() if k == "position_y_percent"}
        if choice.startswith("builtin:"):
            from cuvio.core.subtitle_styles import subtitle_style_definition

            values = subtitle_style_definition(choice[len("builtin:"):]).track_values()
            values.pop("position_y_percent", None)
            values.pop("max_words", None)
            look.update(values)
        elif choice.startswith("user:"):
            from cuvio.services.user_styles import user_style

            values = user_style(choice[len("user:"):]) or {}
            values.pop("max_words", None)
            look.update(values)
        if look == cue.look:
            return
        self._cues[row] = SubtitleCue(
            id=cue.id, start_us=cue.start_us, end_us=cue.end_us, text=cue.text,
            words=list(cue.words), look=look, speaker=cue.speaker,
        )
        self._commit("Style d’un sous-titre", selected_id=cue.id)

    def _cue_position_changed(self, value: int) -> None:
        row = self._selected_cue_index()
        if row is None:
            return
        cue = self._cues[row]
        look = dict(cue.look)
        if value <= self.cue_position_input.minimum():
            look.pop("position_y_percent", None)
        else:
            look["position_y_percent"] = float(value)
        if look == cue.look:
            return
        self._cues[row] = SubtitleCue(
            id=cue.id, start_us=cue.start_us, end_us=cue.end_us, text=cue.text,
            words=list(cue.words), look=look, speaker=cue.speaker,
        )
        self._commit("Position d’un sous-titre", selected_id=cue.id)

    # -- find / replace (V0.4.9.11) ----------------------------------------

    def _toggle_search(self, on: bool) -> None:
        self.search_bar.setVisible(bool(on))
        if on:
            self.find_edit.setFocus()
            self.find_edit.selectAll()

    def _find_pattern(self):
        import re

        needle = self.find_edit.text()
        if not needle:
            return None
        return re.compile(re.escape(needle), re.IGNORECASE)

    def _find_next(self) -> None:
        pattern = self._find_pattern()
        if pattern is None or not self._cues:
            self.find_status_label.setText("")
            return
        rows = self._selected_rows()
        start = rows[0] + 1 if rows else 0
        count = len(self._cues)
        for step in range(count):
            row = (start + step) % count
            if pattern.search(self._cues[row].text.replace("*", "")):
                self.table.selectRow(row)
                self.table.scrollToItem(self.table.item(row, 0))
                total = sum(1 for cue in self._cues if pattern.search(cue.text.replace("*", "")))
                self.find_status_label.setText(f"{total} sous-titre(s) trouvé(s)")
                return
        self.find_status_label.setText("Introuvable")

    def _replaced(self, cue: SubtitleCue, pattern) -> SubtitleCue | None:
        replacement = self.replace_edit.text()
        text = pattern.sub(lambda _m: replacement, cue.text)
        if text == cue.text:
            return None
        if not text.strip():
            return None
        return cue.edited(text=text)

    def _replace_current(self) -> None:
        pattern = self._find_pattern()
        row = self._selected_cue_index()
        if pattern is None or row is None:
            return
        changed = self._replaced(self._cues[row], pattern)
        if changed is None:
            self._find_next()
            return
        self._cues[row] = changed
        self._commit("Remplacement dans un sous-titre", selected_id=changed.id)
        self._find_next()

    def _replace_all(self) -> None:
        if self._project is not None and self._project.subtitle_track.locked:
            self.errorOccurred.emit("La piste de sous-titres est verrouillée.")
            return
        pattern = self._find_pattern()
        if pattern is None:
            return
        count = 0
        for row, cue in enumerate(self._cues):
            changed = self._replaced(cue, pattern)
            if changed is not None:
                self._cues[row] = changed
                count += 1
        if count:
            self._commit(f"Remplacement dans {count} sous-titre(s)")
        self.find_status_label.setText(f"{count} sous-titre(s) modifié(s)")

    def _fill_keyword_combo(self, cue: SubtitleCue | None, *, enabled: bool = True) -> None:
        from cuvio.engines.subtitle_render import caption_keywords, layout_parameters

        combo = self.keyword_combo
        combo.blockSignals(True)
        combo.clear()
        if cue is None:
            combo.setEnabled(False)
            combo.blockSignals(False)
            return
        tokens = cue.text.replace("\n", " ").split()
        count = 1
        if self._project is not None:
            count = layout_parameters(self._project)["keyword_count"]
        automatic = [
            tokens[index].replace("*", "")
            for index in caption_keywords(" ".join(t.replace("*", "") for t in tokens), count)
            if index < len(tokens)
        ]
        label = "Automatique"
        if automatic:
            label += " (" + ", ".join(automatic) + ")"
        combo.addItem(label, -1)
        marked = -1
        for index, token in enumerate(tokens):
            bare = token.replace("*", "")
            if not bare:
                continue
            combo.addItem(bare, index)
            if "*" in token and marked < 0:
                marked = index
        combo.setCurrentIndex(max(0, combo.findData(marked)))
        combo.setEnabled(enabled)
        combo.blockSignals(False)

    def _keyword_chosen(self, _position: int) -> None:
        if self._project is not None and self._project.subtitle_track.locked:
            self.errorOccurred.emit("La piste de sous-titres est verrouillée.")
            return
        rows = self._selected_rows()
        if len(rows) != 1:
            return
        chosen = self.keyword_combo.currentData()
        cue = self._cues[rows[0]]
        lines = []
        index = 0
        for line in cue.text.split("\n"):
            tokens = []
            for token in line.split(" "):
                if not token:
                    continue
                bare = token.replace("*", "")
                if bare:
                    if index == chosen:
                        # Keep punctuation outside the stars: « *novembre*. »
                        core = bare.rstrip(".,;:!?…")
                        tail = bare[len(core):]
                        bare = f"*{core}*{tail}" if core else bare
                    index += 1
                tokens.append(bare)
            lines.append(" ".join(tokens))
        text = "\n".join(lines)
        if text == cue.text:
            return
        self._cues[rows[0]] = cue.edited(text=text)
        self._commit("Mot clé du sous-titre", selected_id=cue.id)

    # -- aperçu des lignes (V0.13.10) ----------------------------------------------

    def _preview_words(self, text: str) -> list[str]:
        words = text.split()
        if self._project is not None and self._project.subtitle_track.hide_punctuation:
            from cuvio.core.subtitle_lines import strip_word_punctuation

            strong = bool(self._project.subtitle_track.hide_all_punctuation)
            words = [strip_word_punctuation(word, strong).replace("*", "") for word in words]
            words = [word for word in words if word]
        else:
            words = [word.replace("*", "") for word in words]
        return words

    def _refresh_preview(self) -> None:
        """Les mots du sous-titre choisi, ligne par ligne, comme dans la vidéo."""

        from cuvio.core.subtitle_lines import lines_from_text

        rows = self._selected_rows()
        if len(rows) != 1 or not self._cues:
            self._preview_cue_id = ""
            self._preview_text = ""
            self._preview_token += 1
            self.layout_preview.set_chosen(None)
            self.layout_preview.set_layout([], [])
            return
        cue = self._cues[rows[0]]
        text = self.text_edit.toPlainText().strip()
        if cue.id != self._preview_cue_id:
            self._preview_cue_id = cue.id
            self.layout_preview.set_chosen(None)
        words = self._preview_words(text)
        provisional = lines_from_text(text)
        self._preview_text = text
        self._preview_token += 1
        token = self._preview_token
        if text != cue.text or self._project is None or not words:
            self.layout_preview.set_layout(words, provisional)
            return
        try:
            from cuvio.engines.subtitle_render import (
                preview_subtitle_project, subtitle_cue_layers,
            )

            settings = self._project.settings
            scale = min(1.0, 540.0 / max(1, min(settings.width, settings.height)))
            view = preview_subtitle_project(self._project, scale)
            layers = subtitle_cue_layers(view, cue)
            layer = layers[-1] if layers else None
            view_settings = view.settings
        except Exception:  # noqa: BLE001 - l'aperçu n'empêche jamais l'édition
            layer = None
        if layer is None:
            self.layout_preview.set_layout(words, provisional)
            return
        memo = self._preview_memo.get(layer.id)
        if memo is not None and memo[0] is layer:
            self.layout_preview.set_layout(words, memo[1] or provisional)
            self._preview_text = text
            return
        self.layout_preview.set_layout(words, provisional, pending=True)
        import threading

        count = len(text.split())

        def work() -> None:
            lines = None
            try:
                from cuvio.core.subtitle_lines import lines_from_boxes
                from cuvio.services.subtitle_word_render import subtitle_word_boxes
                from cuvio.services.title_texture_cache import shared_title_texture_cache

                found = subtitle_word_boxes(
                    shared_title_texture_cache().renderer, layer, view_settings)
                if found is not None and len(found[2]) == count:
                    lines = lines_from_boxes(found[2])
            except Exception:  # noqa: BLE001
                lines = None
            self._preview_memo_put(layer, lines)
            self._linesReady.emit(token, cue.id, text, lines)

        threading.Thread(target=work, name="subtitle-line-preview", daemon=True).start()

    def _preview_memo_put(self, layer, lines) -> None:
        if len(self._preview_memo) > 64:
            self._preview_memo.clear()
        self._preview_memo[layer.id] = (layer, lines)

    def _lines_ready(self, token: int, cue_id: str, text: str, lines) -> None:
        if token != self._preview_token or cue_id != self._preview_cue_id:
            return
        from cuvio.core.subtitle_lines import lines_from_text

        self.layout_preview.set_layout(
            self._preview_words(text), lines or lines_from_text(text))

    def _preview_word_chosen(self, index: int) -> None:
        """Un mot choisi dans l'aperçu : le curseur du texte le suit."""

        text = self.text_edit.toPlainText()
        from cuvio.core.subtitle_lines import word_spans

        spans = word_spans(text)
        if 0 <= index < len(spans):
            self.text_edit.blockSignals(True)
            cursor = self.text_edit.textCursor()
            cursor.setPosition(spans[index][1])
            self.text_edit.setTextCursor(cursor)
            self.text_edit.blockSignals(False)

    def _cursor_moved(self) -> None:
        if not self.text_edit.hasFocus():
            return
        from cuvio.core.subtitle_lines import word_index_at

        text = self.text_edit.toPlainText()
        index = word_index_at(text, self.text_edit.textCursor().position())
        if index is not None and text.strip() == self._preview_text:
            self.layout_preview.set_chosen(index)

    def _displayed_lines(self, text: str) -> list[list[int]]:
        """Lignes affichées si l'aperçu les connaît pour ce texte, sinon celles
        des retours à la ligne écrits."""

        from cuvio.core.subtitle_lines import lines_from_text

        lines = self.layout_preview.lines()
        count = len(text.split())
        if text == self._preview_text and sum(len(line) for line in lines) == count:
            return lines
        return lines_from_text(text)

    def _move_line_break(self, direction: int) -> None:
        """Le mot choisi (aperçu) ou sous le curseur descend à la ligne du dessous
        (1) ou remonte à la ligne du dessus (-1), sur les lignes affichées."""

        if self._project is not None and self._project.subtitle_track.locked:
            self.errorOccurred.emit("La piste de sous-titres est verrouillée.")
            return
        rows = self._selected_rows()
        if len(rows) != 1:
            return
        from cuvio.core.subtitle_lines import move_word, text_from_lines, word_index_at

        text = self.text_edit.toPlainText().strip()
        index = self.layout_preview.chosen()
        if index is None or index >= len(text.split()):
            index = word_index_at(text, self.text_edit.textCursor().position())
        if index is None:
            return
        moved = move_word(self._displayed_lines(text), index, direction)
        if moved is None:
            return
        new_text = text_from_lines(text, moved)
        if new_text == text:
            return
        cue = self._cues[rows[0]]
        position = self.text_edit.textCursor().position()
        self._cues[rows[0]] = cue.edited(text=new_text)
        self._commit("Retour à la ligne d’un sous-titre", selected_id=cue.id)
        # L'éditeur montre tout de suite le nouveau texte ; le mot reste choisi
        # (les mots gardent leur numéro, seules les lignes changent).
        self.text_edit.setPlainText(new_text)
        cursor = self.text_edit.textCursor()
        cursor.setPosition(min(position, len(new_text)))
        self.text_edit.setTextCursor(cursor)
        self._refresh_preview()
        self.layout_preview.set_chosen(index)

    def _auto_lines(self) -> None:
        """V0.13.8 : retire les retours à la ligne faits à la main (sous-titres
        choisis, ou tous) : Cuvio équilibre lui-même les lignes."""

        if self._project is not None and self._project.subtitle_track.locked:
            self.errorOccurred.emit("La piste de sous-titres est verrouillée.")
            return
        from cuvio.core.subtitle_lines import without_breaks

        rows = self._selected_rows() or list(range(len(self._cues)))
        changed = 0
        selected = None
        for row in rows:
            cue = self._cues[row]
            text = without_breaks(cue.text)
            if text != cue.text:
                self._cues[row] = cue.edited(text=text)
                changed += 1
                selected = selected or cue.id
        if changed:
            self._commit("Lignes automatiques", selected_id=selected)
            rows_now = self._selected_rows()
            if len(rows_now) == 1:
                self.text_edit.setPlainText(self._cues[rows_now[0]].text)

    def _apply_editor(self) -> None:
        if self._project is not None and self._project.subtitle_track.locked:
            self.errorOccurred.emit("La piste de sous-titres est verrouillée.")
            return
        rows = self._selected_rows()
        if len(rows) != 1:
            return
        try:
            start_us = parse_timecode(self.start_edit.text())
            end_us = parse_timecode(self.end_edit.text())
            text = self.text_edit.toPlainText().strip()
            if end_us <= start_us:
                raise SubtitleFormatError("La fin doit être postérieure au début.")
            if not text:
                raise SubtitleFormatError("Le texte du sous-titre est vide.")
        except SubtitleFormatError as exc:
            self.errorOccurred.emit(str(exc))
            return
        cue = self._cues[rows[0]]
        # Keeps the Whisper word timings when only the timing changed.
        edited = cue.edited(text=text, start_us=start_us, end_us=end_us)
        # V0.13.6 : relu et validé : plus de « ⚠ » sur ce sous-titre.
        for word in edited.words:
            if word.probability is not None and word.probability < UNCERTAIN_PROBABILITY:
                word.probability = None
        self._cues[rows[0]] = edited
        self._commit("Modification d’un sous-titre", selected_id=cue.id)

    def _add_cue(self) -> None:
        if self._project is not None and self._project.subtitle_track.locked:
            self.errorOccurred.emit("La piste de sous-titres est verrouillée.")
            return
        end_us = self._position_us + 2_000_000
        if self._project is not None and self._project.timeline.duration_us > 0:
            end_us = min(end_us, self._project.timeline.duration_us)
        if end_us <= self._position_us:
            end_us = self._position_us + 1_000_000
        cue = SubtitleCue(
            start_us=self._position_us,
            end_us=end_us,
            text="Nouveau sous-titre",
        )
        self._cues.append(cue)
        self._commit("Ajout d’un sous-titre", selected_id=cue.id)

    def _split_cue(self) -> None:
        if self._project is not None and self._project.subtitle_track.locked:
            self.errorOccurred.emit("La piste de sous-titres est verrouillée.")
            return
        rows = self._selected_rows()
        if len(rows) != 1:
            return
        row = rows[0]
        cue = self._cues[row]
        split_us = self._position_us
        if not cue.start_us + 100_000 < split_us < cue.end_us - 100_000:
            split_us = (cue.start_us + cue.end_us) // 2
        # With word timings, each word goes to the side where it is spoken.
        first, second = cue.split_at(split_us)
        self._cues[row : row + 1] = [first, second]
        self._commit("Séparation d’un sous-titre", selected_id=second.id)

    def _merge_cues(self) -> None:
        if self._project is not None and self._project.subtitle_track.locked:
            self.errorOccurred.emit("La piste de sous-titres est verrouillée.")
            return
        rows = self._selected_rows()
        if len(rows) < 2:
            return
        selected = [self._cues[row] for row in rows]
        merged = SubtitleCue.merged(selected)
        for row in reversed(rows):
            del self._cues[row]
        self._cues.append(merged)
        self._commit("Fusion de sous-titres", selected_id=merged.id)

    def _import_srt(self) -> None:
        if self._project is not None and self._project.subtitle_track.locked:
            self.errorOccurred.emit("La piste de sous-titres est verrouillée.")
            return
        filename, _ = QFileDialog.getOpenFileName(
            self,
            "Importer des sous-titres",
            "",
            "Sous-titres (*.srt *.vtt);;SubRip (*.srt);;WebVTT (*.vtt);;Tous les fichiers (*.*)",
        )
        if not filename:
            return
        if self._cues:
            answer = QMessageBox.question(
                self,
                "Remplacer les sous-titres ?",
                "L’import remplacera les sous-titres actuels. Continuer ?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        try:
            self._cues = load_subtitles(filename)
        except SubtitleFormatError as exc:
            self.errorOccurred.emit(str(exc))
            return
        diagnostic_log("subtitle_srt_imported", path=filename, count=len(self._cues))
        self._commit("Import de sous-titres", mark_synced=True)

    def _export_srt(self) -> None:
        if not self._cues:
            self.errorOccurred.emit("Aucun sous-titre à exporter.")
            return
        project_name = self._project.name if self._project is not None else "sous-titres"
        filename, _ = QFileDialog.getSaveFileName(
            self,
            "Exporter les sous-titres",
            f"{project_name}.srt",
            "SubRip (*.srt);;WebVTT (*.vtt)",
        )
        if not filename:
            return
        cues = self._cues
        names = {sp.id: sp.name for sp in (self._project.speakers if self._project else [])}
        if names and any(cue.speaker in names for cue in cues):
            # V0.13.6 : nom de la personne devant ses sous-titres (option).
            answer = QMessageBox.question(
                self, "Noms des personnes",
                "Écrire le nom de la personne devant chaque sous-titre ?\n"
                "(par exemple « Loulou : C’était super. »)",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if answer == QMessageBox.StandardButton.Yes:
                cues = with_speaker_names(cues, names)
        try:
            destination = save_subtitles(filename, cues)
        except SubtitleFormatError as exc:
            self.errorOccurred.emit(str(exc))
            return
        self.status_label.setText(f"Sous-titres exportés : {destination.name}")
        diagnostic_log(
            "subtitle_srt_exported",
            path=str(destination),
            count=len(self._cues),
        )

    def _commit(
        self,
        label: str,
        *,
        selected_id: str | None = None,
        mark_synced: bool = False,
    ) -> None:
        self._cues = normalized_subtitles(self._cues)
        self.subtitlesChanged.emit(deepcopy(self._cues), label, mark_synced)
        self._refresh_table(selected_id=selected_id)

    def _refresh_table(self, *, selected_id: str | None = None) -> None:
        # V1.9.0 : chez Clément, chaque modification d'un sous-titre (65 lignes) gelait
        # la fenêtre 0,6 à 2 s dans setItem : les colonnes « ajustées au contenu »
        # remesuraient toute la colonne à chaque cellule. Mesure suspendue pendant le
        # remplissage, cellules existantes réutilisées, une seule mise en page à la fin.
        header = self.table.horizontalHeader()
        modes = [header.sectionResizeMode(column) for column in range(self.table.columnCount())]
        for column, mode in enumerate(modes):
            if mode == QHeaderView.ResizeMode.ResizeToContents:
                header.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
        self.table.setUpdatesEnabled(False)
        blocked = self.table.blockSignals(True)
        try:
            self._fill_table(selected_id)
        finally:
            self.table.blockSignals(blocked)
            for column, mode in enumerate(modes):
                header.setSectionResizeMode(column, mode)
            self.table.setUpdatesEnabled(True)
        self._after_table_refresh(selected_id)

    def _fill_table(self, selected_id: str | None) -> None:
        speakers = {s.id: s for s in (self._project.speakers if self._project else [])}
        self._updating = True
        self.table.setRowCount(len(self._cues))
        for row, cue in enumerate(self._cues):
            speaker = speakers.get(cue.speaker)
            values = (
                str(row + 1),
                format_timecode(cue.start_us),
                format_timecode(cue.end_us),
                speaker.name if speaker else "",
                cue.text.replace("\n", " "),
            )
            doubtful = uncertain_words(cue)
            for column, value in enumerate(values):
                if column == 0 and doubtful:
                    value = f"{value} ⚠"
                item = self.table.item(row, column)
                if item is None:
                    item = QTableWidgetItem()
                    if column == 0:
                        item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    self.table.setItem(row, column, item)
                if item.text() != value:
                    item.setText(value)
                item.setData(Qt.ItemDataRole.UserRole, cue.id)
                color = None
                if column == 3 and speaker is not None:
                    color = QColor(speaker.color)
                tip = ""
                if doubtful and column in (0, 4):
                    # V0.13.6 : mots dont la transcription n'est pas sûre.
                    tip = "À vérifier : " + ", ".join(doubtful)
                    if column == 0:
                        color = QColor("#f5c76b")
                if item.toolTip() != tip:
                    item.setToolTip(tip)
                if color is not None:
                    item.setForeground(color)
                elif item.data(Qt.ItemDataRole.ForegroundRole) is not None:
                    item.setData(Qt.ItemDataRole.ForegroundRole, None)
        self._updating = False

    def _after_table_refresh(self, selected_id: str | None) -> None:
        if selected_id is not None:
            for row, cue in enumerate(self._cues):
                if cue.id == selected_id:
                    self.table.selectRow(row)
                    break
        self._update_summary()
        to_check = sum(1 for cue in self._cues if uncertain_words(cue))
        self.review_button.setText(f"À vérifier ({to_check}) ▸" if to_check else "À vérifier")
        self.review_button.setEnabled(bool(to_check))
        # V0.13.4 : « Personne » utilisable dès que la liste est remplie.
        self._fill_speaker_combo(self._selected_rows(), enabled=not bool(
            self._project and self._project.subtitle_track.locked))
        self._paint_active_row()
        if selected_id is None and not self._cues:
            self._selection_changed()

    def _update_summary(self) -> None:
        count = len(self._cues)
        self.summary_label.setText(
            "Aucun sous-titre dans ce projet."
            if count == 0
            else f"{count} sous-titre(s) • modifications enregistrées dans le projet"
        )
        stale = bool(
            self._project
            and count
            and self._project.subtitle_timeline_signature
            and self._project.subtitle_timeline_signature
            != timeline_audio_signature(self._project)
        )
        end = int(self._project.timeline.duration_us) if self._project else 0
        outside = sum(1 for cue in self._cues if cue.start_us >= end) if count else 0
        messages = []
        if stale:
            messages.append(
                "Le montage audio a changé depuis la transcription. Les textes sont conservés, "
                "mais leurs timecodes doivent être vérifiés : décalez-les si vous avez rogné "
                "le début d’un clip, ou relancez la transcription."
            )
        if outside:
            messages.append(
                f"{outside} sous-titre(s) commencent après la fin du montage "
                f"({end / 1_000_000:.1f} s)."
            )
        self.stale_label.setVisible(bool(messages))
        self.stale_label.setText("\n".join(messages))
        locked = bool(self._project and self._project.subtitle_track.locked)
        self.shift_button.setVisible(bool(messages))
        self.shift_button.setEnabled(not locked)
        self.remove_outside_button.setVisible(bool(outside))
        self.remove_outside_button.setEnabled(not locked)
        self.remove_outside_button.setText(f"Supprimer les {outside} hors timeline")
        self.export_button.setEnabled(count > 0)

    # -- V0.13.3 : qui parle ------------------------------------------------

    def open_speakers_dialog(self) -> None:
        if self._project is not None:
            self.speakers_dialog.set_project(self._project)
        self.speakers_dialog.show()
        self.speakers_dialog.raise_()
        self.speakers_dialog.activateWindow()

    def _fill_speaker_combo(self, rows: list[int], *, enabled: bool = True) -> None:
        combo = self.cue_speaker_combo
        combo.blockSignals(True)
        combo.clear()
        speakers = list(self._project.speakers) if self._project else []
        combo.addItem("—", "")
        for speaker in speakers:
            combo.addItem(speaker.name, speaker.id)
            combo.setItemData(combo.count() - 1, QColor(speaker.color),
                              Qt.ItemDataRole.ForegroundRole)
        combo.addItem("Nouvelle personne", "+")
        current = {self._cues[row].speaker for row in rows if 0 <= row < len(self._cues)}
        if len(current) == 1:
            index = combo.findData(next(iter(current)))
            combo.setCurrentIndex(max(0, index))
        else:
            combo.setCurrentIndex(-1 if current else 0)
        # V0.13.4 : toujours cliquable (grisé, on ne comprenait pas pourquoi) ;
        # sans sélection, un message dit quoi faire.
        combo.setEnabled(bool(self._cues) and enabled)
        combo.setToolTip(
            "Personne qui dit ce(s) sous-titre(s). Choisis d’abord une ou plusieurs "
            "lignes dans la liste (Ctrl/Maj pour plusieurs), ou fais un clic droit "
            "sur une ligne.")
        combo.blockSignals(False)

    def _next_uncertain(self) -> None:
        if not self._cues:
            return
        rows = self._selected_rows()
        start = (rows[-1] + 1) if rows else 0
        order = list(range(start, len(self._cues))) + list(range(0, start))
        for row in order:
            words = uncertain_words(self._cues[row])
            if words:
                self.table.selectRow(row)
                self.table.scrollToItem(self.table.item(row, 0))
                self.status_label.setText(
                    f"Sous-titre {row + 1} : vérifier « {', '.join(words)} ».")
                self.text_edit.setFocus()
                return

    def _table_menu(self, point) -> None:
        if self._project is None or not self._cues:
            return
        row = self.table.rowAt(point.y())
        if row < 0:
            return
        if row not in self._selected_rows():
            self.table.selectRow(row)
        rows = self._selected_rows()
        ids = [self._cues[r].id for r in rows if 0 <= r < len(self._cues)]
        menu = QMenu(self)
        people = menu.addMenu("Personne")
        for speaker in self._project.speakers:
            action = people.addAction(speaker.name)
            action.triggered.connect(
                lambda _c=False, sid=speaker.id: self.cueSpeakerRequested.emit(ids, sid))
        if self._project.speakers:
            people.addSeparator()
        people.addAction("Nouvelle personne").triggered.connect(
            lambda: self.cueSpeakerRequested.emit(ids, "+"))
        people.addAction("Personne inconnue (—)").triggered.connect(
            lambda: self.cueSpeakerRequested.emit(ids, ""))
        locked = self._project.subtitle_track.locked
        people.setEnabled(not locked)
        menu.addSeparator()
        menu.addAction("Fusionner", self._merge_cues).setEnabled(len(rows) >= 2 and not locked)
        menu.addAction("Supprimer", self.delete_selected).setEnabled(not locked)
        menu.exec(self.table.viewport().mapToGlobal(point))

    def _cue_speaker_chosen(self, _position: int) -> None:
        rows = self._selected_rows()
        if not rows:
            self.status_label.setText(
                "Choisis d’abord un ou plusieurs sous-titres dans la liste, puis la personne.")
            self._fill_speaker_combo([])
            return
        speaker_id = str(self.cue_speaker_combo.currentData() or "")
        ids = [self._cues[row].id for row in rows if 0 <= row < len(self._cues)]
        if speaker_id != "+" and all(self._cues[row].speaker == speaker_id for row in rows):
            return
        self.cueSpeakerRequested.emit(ids, speaker_id)

    def _paint_active_row(self) -> None:
        active_color = QColor("#433179")
        clear_color = QColor(Qt.GlobalColor.transparent)
        for row in range(self.table.rowCount()):
            for column in range(self.table.columnCount()):
                item = self.table.item(row, column)
                if item is not None:
                    item.setBackground(active_color if row == self._active_row else clear_color)

    def _selected_rows(self) -> list[int]:
        return sorted({index.row() for index in self.table.selectionModel().selectedRows()})


__all__ = ["SubtitleTableWidget", "SubtitleWindow"]
