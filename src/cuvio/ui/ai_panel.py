from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QIcon
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QPushButton,
    QGridLayout,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from cuvio.core.models import Project
from cuvio.engines.ai import (
    SceneCut,
    SceneDetectionResult,
    SilenceAnalysisResult,
    SilenceProposal,
)


class _ToolTile(QPushButton):
    """Le nom de l'outil reste court. La seconde ligne indique son usage."""

    def __init__(self, title: str, color: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setAccessibleName(title)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setStyleSheet(
            "QPushButton{background:#1d192b;border:1px solid #362f4c;border-radius:7px;}"
            "QPushButton:hover,QPushButton:focus{background:#2a2144;border-color:" + color + ";}"
        )
        self.label = QLabel(title)
        self.label.setStyleSheet("font-weight:600; color:#edf3ff; background:transparent;")
        self.detail = QLabel()
        self.detail.setStyleSheet("font-size:11px;color:#aabbd2;background:transparent;")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 7, 7, 8)
        layout.setSpacing(3)
        accent = QFrame()
        accent.setFixedSize(21, 3)
        accent.setStyleSheet("background:" + color + ";border-radius:1px;")
        layout.addWidget(accent)
        for label in (self.label, self.detail):
            label.setWordWrap(True)
            label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            layout.addWidget(label)
        self.setMinimumHeight(69)

    def set_purpose(self, title, action):
        self.label.setText(title)
        self.detail.setText(action)
        self.setAccessibleDescription(action)

    def sizeHint(self):
        return QSize(128, 74)

    def minimumSizeHint(self):
        return QSize(85, 69)


class _CollapsibleTool(QWidget):
    """Un outil IA (V0.14.6) : une tuile dans la grille (``header``) et une page
    à lui (ce widget) avec « ← Outils IA », son nom, ce qu'il fait et ses
    réglages (``body``). Ouvrir l'outil = afficher sa page à la place de la
    grille ; une seule page à la fois."""

    expandedChanged = Signal(object, bool)      # clic de l'utilisateur
    visibilityChanged = Signal(object, bool)    # tout changement (code compris)

    def __init__(
        self,
        title: str,
        description: str,
        color: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._title = title
        self.description = description
        self.color = color
        self.header = _ToolTile(title, color)
        self.header.setToolTip(description)
        self.back_button = QPushButton("←  Outils IA")
        self.back_button.setObjectName("aiToolBack")
        self.back_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.back_button.setStyleSheet(
            "QPushButton#aiToolBack { text-align: left; padding: 5px 8px; border: none; "
            "color: #bf9dfb; background: transparent; font-weight: 600; }"
            "QPushButton#aiToolBack:hover { color: #e8eefb; text-decoration: underline; }"
        )
        self.back_button.clicked.connect(lambda: self.header.setChecked(False))
        self.title_label = QLabel(title)
        self.title_label.setStyleSheet(
            f"font-size: 12pt; font-weight: 700; color: #f2f6ff; "
            f"border-left: 4px solid {color}; padding-left: 8px;"
        )
        self.description_label = QLabel(description)
        self.description_label.setWordWrap(True)
        self.description_label.setStyleSheet("color: #9fb0cb;")
        self.body = QFrame()
        self.body.setObjectName("collapsibleToolBody")
        self.body.setStyleSheet(
            "#collapsibleToolBody { border: 1px solid #322b48; border-radius: 7px; "
            "background: #151122; }"
        )
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(11, 11, 11, 12)
        self.body_layout.setSpacing(9)
        self.body.setVisible(False)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addWidget(self.back_button)
        layout.addWidget(self.title_label)
        layout.addWidget(self.description_label)
        layout.addWidget(self.body)
        layout.addStretch(1)
        self.header.toggled.connect(self._toggled)

    @property
    def expanded(self) -> bool:
        return self.header.isChecked()

    def set_expanded(self, expanded: bool) -> None:
        expanded = bool(expanded)
        self.header.blockSignals(True)
        self.header.setChecked(expanded)
        self.header.blockSignals(False)
        self.body.setVisible(expanded)
        self.visibilityChanged.emit(self, expanded)

    def _toggled(self, expanded: bool) -> None:
        self.body.setVisible(bool(expanded))
        self.visibilityChanged.emit(self, bool(expanded))
        self.expandedChanged.emit(self, bool(expanded))


# V1.13.0 : outils qui s'appliquent au montage entier (catégorie « Montage »).
MONTAGE_TOOLS = (
    ("sequence.attention", "Carte d'ennui", "Où l'on décroche", "#ef4444"),
    ("sequence.copy_style", "Copier un style", "Monter comme une vidéo", "#38bdf8"),
    ("sequence.highlights", "Best of", "Garder les meilleurs moments", "#f5c542"),
    ("sequence.auto_reframe", "Recadrage auto", "Version 9:16, 1:1…", "#a78bfa"),
)
MONTAGE_GROUP = 4


class AIPanelWidget(QWidget):
    montageToolRequested = Signal(str)            # V1.13.0 : id de commande
    pickClipRequested = Signal()
    analysisRequested = Signal(str, object)
    applyRequested = Signal(object, object, bool)
    speedUpRequested = Signal(object, object, float)
    cancelRequested = Signal()
    previewRangesChanged = Signal(object)
    seekRequested = Signal(object)
    autoZoomRequested = Signal(str, object)
    sceneDetectionRequested = Signal(str, object)
    sceneApplyRequested = Signal(object, object)
    scenePreviewPointsChanged = Signal(object)
    audioEnhancementRequested = Signal(str, bool)
    # V0.7.0 stabilisation
    stabilizeRequested = Signal(str, str)
    stabilizeRemoveRequested = Signal(str)
    stabilizeCompareToggled = Signal(str, bool)
    # V0.8.0 visages
    faceAnalysisRequested = Signal(str)
    faceBlurApplyRequested = Signal(str, object, str, str)
    faceBlurRemoveRequested = Signal(str)
    faceBlurCompareToggled = Signal(str, bool)
    faceCancelRequested = Signal()
    # V0.12.0 détourage
    cutoutAnalysisRequested = Signal(str, object)   # clip, réglages
    cutoutChangeRequested = Signal(str, object)     # clip, réglages
    cutoutRemoveRequested = Signal(str)
    cutoutTextBehindRequested = Signal(str)   # V0.12.4
    cutoutCompareToggled = Signal(str, bool)
    cutoutCancelRequested = Signal()
    # V0.8.3 suivi de sujet
    subjectDrawRequested = Signal()
    subjectTrackRequested = Signal()
    subjectFollowRequested = Signal()
    subjectFrameRequested = Signal(float)
    subjectRectVisibleChanged = Signal(bool)
    subjectClearRequested = Signal()
    subjectCancelRequested = Signal()
    # V0.14.6 : largeur utile de la page d'outil ouverte (0 : retour à la grille).
    toolPageShown = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._project: Project | None = None
        self._clip_id = ""
        self._result: SilenceAnalysisResult | None = None
        self._running = False
        self._updating_list = False
        self._autozoom_active_clip_id = ""
        self._autozoom_queued_clip_ids: tuple[str, ...] = ()
        self._autozoom_progress_value = 0
        self._autozoom_messages: dict[str, str] = {}
        self._scene_result: SceneDetectionResult | None = None
        self._scene_running = False
        self._scene_updating_list = False
        self._stab_running_clip_id = ""
        self._face_running_clip_id = ""
        self._cutout_running_clip_id = ""
        self._face_keys: dict[str, str] = {}
        self._face_list_key = None
        self._subject_state: dict = {}
        self._build_ui()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 8)
        outer.setSpacing(8)

        self.heading = QLabel("Outils IA")
        self.heading.setStyleSheet("font-size: 15px; font-weight: 650;")
        self.tool_nav = QHBoxLayout()
        self.tool_nav.addWidget(self.heading)
        self.tool_nav.addStretch(1)
        outer.addLayout(self.tool_nav)
        self.selection_label = QLabel("Sélectionnez un clip sur la timeline.")
        self.selection_label.setWordWrap(True)
        self.selection_label.setObjectName("aiStatusLabel")
        self.selection_label.setStyleSheet(
            "padding: 7px 9px; border-radius: 5px; background: #1b1727; color: #b8c4d8;"
        )
        self.selection_label.setTextFormat(Qt.TextFormat.PlainText)
        self.selection_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        outer.addWidget(self.selection_label)
        self.pick_clip = QPushButton("Sélectionner le clip sous la tête")
        self.pick_clip.setToolTip("Choisit la vidéo visible à cet instant dans le lecteur")
        self.pick_clip.clicked.connect(self.pickClipRequested)
        self.pick_clip.hide()
        outer.addWidget(self.pick_clip)
        self.filters = QWidget()
        row = QHBoxLayout(self.filters)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(3)
        self.categories = QButtonGroup(self)
        for number, name in ((0, "Tous"), (MONTAGE_GROUP, "Montage"), (1, "Son"), (2, "Image"),
                             (3, "Sujet")):
            button = QPushButton(name)
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setStyleSheet(
                "QPushButton{padding:4px 2px;background:#1f1930;color:#afbdd2;border:1px solid transparent;}"
                "QPushButton:hover{border-color:#56487f;}"
                "QPushButton:checked{background:#3c2564;color:#e4efff;border-color:#416ba3;}")
            button.setChecked(number == 0)
            row.addWidget(button, 1)
            self.categories.addButton(button, number)
        self.categories.idClicked.connect(self._filter_tools)
        outer.addWidget(self.filters)

        # V0.14.6 : grille de tuiles (deux par ligne) ; un clic ouvre la page de
        # l'outil à la place de la grille, « ← Outils IA » pour revenir.
        self.tool_stack = QStackedWidget()
        grid_scroll = QScrollArea()
        grid_scroll.setWidgetResizable(True)
        grid_scroll.setFrameShape(QFrame.Shape.NoFrame)
        grid_page = QWidget()
        self.tool_grid = QGridLayout(grid_page)
        self.tool_grid.setContentsMargins(0, 0, 0, 0)
        self.tool_grid.setHorizontalSpacing(8)
        self.tool_grid.setVerticalSpacing(8)
        grid_scroll.setWidget(grid_page)
        self.tool_stack.addWidget(grid_scroll)
        self.tool_grid_page = grid_scroll
        self._tool_pages: dict[int, QScrollArea] = {}
        # Les réglages cachés (ancien bouton « Améliorer l'audio »).
        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)

        self.silence_section = _CollapsibleTool(
            "Silences",
            "Détecter les pauses puis les accélérer ou les retirer après prévisualisation.",
            "#9156f8",
        )
        self.scene_section = _CollapsibleTool(
            "Détection de scènes",
            "Repérer les nouveaux cadrages durables, même après un mouvement de caméra.",
            "#35c8df",
        )
        self.autozoom_section = _CollapsibleTool(
            "Autozoom",
            "Créer un cadrage dynamique guidé par la parole et le visage principal.",
            "#a77af5",
        )
        self.stabilize_section = _CollapsibleTool(
            "Stabilisation",
            "Réduire les tremblements de la caméra (analyse locale, une fois par clip).",
            "#f0b44c",
        )
        self.faces_section = _CollapsibleTool(
            "Visages",
            "Trouver les visages du clip et flouter ceux que vous choisissez.",
            "#e8677f",
        )
        self.cutout_section = _CollapsibleTool(
            "Détourage",
            "Détourer une personne ou un objet : fond flou, de couleur, transparent, texte derrière.",
            "#ff8a3d",
        )
        self.subject_section = _CollapsibleTool(
            "Suivi de sujet",
            "Dessiner un sujet dans le lecteur : un texte ou une image le suit.",
            "#43c59e",
        )
        # V0.13.5 : son de la voix (voix propre, musique sous la voix, volume).
        from cuvio.ui.voice_panel import VoicePanel

        self.voice_section = _CollapsibleTool(
            "Son de la voix",
            "Voix propre, musique qui baisse sous la voix, volume égalisé.",
            "#4ecf91",
        )
        self.voice_panel = VoicePanel()
        self.voice_section.body_layout.addWidget(self.voice_panel)
        self._tool_sections = (
            self.voice_section,
            self.silence_section,
            self.scene_section,
            self.autozoom_section,
            self.stabilize_section,
            self.faces_section,
            self.cutout_section,
            self.subject_section,
        )
        self._purposes = (
            (1, "Voix", "Nettoyer le son"),
            (1, "Silences", "Couper les pauses"),
            (2, "Scènes", "Repérer les plans"),
            (2, "Autozoom", "Cadrer la parole"),
            (2, "Stabiliser", "Réduire les secousses"),
            (3, "Visages", "Flouter un visage"),
            (3, "Détourer", "Changer le fond"),
            (3, "Suivi", "Suivre une cible"),
        )
        # V1.13.0 : outils du montage entier — un clic ouvre leur fenêtre.
        self.montage_tiles: dict[str, _ToolTile] = {}
        self._tiles: list[tuple[int, QWidget]] = []
        for command_id, title, purpose, color in MONTAGE_TOOLS:
            tile = _ToolTile(title, color)
            tile.setCheckable(False)
            tile.set_purpose(title, purpose)
            tile.setToolTip(purpose + " — s'applique au montage entier.")
            tile.clicked.connect(lambda _c=False, cid=command_id: self.montageToolRequested.emit(cid))
            self.montage_tiles[command_id] = tile
            self._tiles.append((MONTAGE_GROUP, tile))
        self.montage_hint = QLabel("Montage : ces outils travaillent sur toute la séquence "
                                   "ouverte, pas sur un clip.")
        self.montage_hint.setWordWrap(True)
        self.montage_hint.setStyleSheet("color:#9fb0cb; font-size:11px;")
        self.montage_hint.hide()
        for index, section in enumerate(self._tool_sections):
            self._tiles.append((self._purposes[index][0], section.header))
        for index, (_group, tile) in enumerate(self._tiles):
            self.tool_grid.addWidget(tile, 1 + index // 2, index % 2)
        for index, section in enumerate(self._tool_sections):
            section.header.set_purpose(*self._purposes[index][1:])
            section.layout().removeWidget(section.back_button)
            self.tool_nav.insertWidget(0, section.back_button)
            section.back_button.hide()
            section.expandedChanged.connect(self._tool_section_toggled)
            section.visibilityChanged.connect(self._tool_visibility_changed)
            page = QScrollArea()
            page.setWidgetResizable(True)
            page.setFrameShape(QFrame.Shape.NoFrame)
            page.setWidget(section)
            self.tool_stack.addWidget(page)
            self._tool_pages[id(section)] = page
        self.tool_grid.setColumnStretch(0, 1)
        self.tool_grid.setColumnStretch(1, 1)
        self.tool_grid.addWidget(self.montage_hint, 0, 0, 1, 2)
        self.tool_grid.setRowStretch(1 + (len(self._tiles) + 1) // 2, 1)

        self.audio_enhance_button = QPushButton("Améliorer l’audio")
        self.audio_enhance_button.setMinimumHeight(42)
        self.audio_enhance_button.setEnabled(False)
        self.audio_enhance_button.setToolTip(
            "Nettoie la voix et baisse automatiquement la musique et les SFX "
            "pendant les passages parlés. Cliquez de nouveau pour désactiver."
        )
        self.audio_enhance_button.setStyleSheet(
            "QPushButton { border: 1px solid #4ecf91; border-left: 4px solid #4ecf91; "
            "border-radius: 7px; padding: 8px 11px; text-align: left; "
            "background: #17251f; color: #effff7; font-weight: 650; }"
            "QPushButton:hover { background: #20352c; }"
            "QPushButton:disabled { color: #718096; border-color: #413a57; "
            "background: #1c172a; }"
        )
        self.audio_enhance_button.clicked.connect(self._request_audio_enhancement)
        content_layout.addWidget(self.audio_enhance_button)
        # Remplacé par « Son de la voix » (V0.13.5) ; gardé pour le code existant.
        self.audio_enhance_button.setVisible(False)

        self.settings_group = QWidget()
        settings_layout = QVBoxLayout(self.settings_group)
        settings_layout.setContentsMargins(0, 0, 0, 0)
        settings_layout.setSpacing(7)

        self.status_label = QLabel(
            "Réglez le seuil, puis analysez. Rien n’est supprimé avant validation."
        )
        self.status_label.setWordWrap(True)
        self.status_label.setObjectName("aiStatusLabel")
        settings_layout.addWidget(self.status_label)

        self.threshold = QDoubleSpinBox()
        self.threshold.setRange(-70.0, -10.0)
        self.threshold.setDecimals(1)
        self.threshold.setSingleStep(1.0)
        self.threshold.setValue(-38.0)
        self.threshold.setSuffix(" dB")
        self.threshold.setToolTip(
            "Tout passage durable situé sous ce niveau est considéré silencieux."
        )
        settings_layout.addLayout(self._setting_row("Seuil de silence", self.threshold))

        self.adaptive = QCheckBox("Adapter le seuil aux enregistrements très faibles")
        self.adaptive.setChecked(True)
        self.adaptive.setToolTip(
            "Le seuil peut seulement être abaissé pour protéger les voix faibles ; "
            "il n’est jamais relevé automatiquement."
        )
        settings_layout.addWidget(self.adaptive)

        self.minimum = QSpinBox()
        self.minimum.setRange(100, 10_000)
        self.minimum.setSingleStep(50)
        self.minimum.setValue(500)
        self.minimum.setSuffix(" ms")
        settings_layout.addLayout(self._setting_row("Silence minimum", self.minimum))

        self.margin_before = QSpinBox()
        self.margin_before.setRange(0, 2_000)
        self.margin_before.setSingleStep(10)
        self.margin_before.setValue(100)
        self.margin_before.setSuffix(" ms")
        settings_layout.addLayout(
            self._setting_row("Marge avant la voix", self.margin_before)
        )

        self.margin_after = QSpinBox()
        self.margin_after.setRange(0, 2_000)
        self.margin_after.setSingleStep(10)
        self.margin_after.setValue(150)
        self.margin_after.setSuffix(" ms")
        settings_layout.addLayout(
            self._setting_row("Marge après la voix", self.margin_after)
        )

        self.analyze_button = QPushButton("Analyser le clip sélectionné")
        self.analyze_button.setEnabled(False)
        self.analyze_button.clicked.connect(self._request_analysis)
        settings_layout.addWidget(self.analyze_button)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setVisible(False)
        self.cancel_button = QPushButton("Annuler l’analyse")
        self.cancel_button.setVisible(False)
        self.cancel_button.clicked.connect(self.cancelRequested)
        progress_row = QHBoxLayout()
        progress_row.addWidget(self.progress, 1)
        progress_row.addWidget(self.cancel_button)
        settings_layout.addLayout(progress_row)
        self.silence_section.body_layout.addWidget(self.settings_group)

        self.silence_results_group = QFrame()
        self.silence_results_group.setFrameShape(QFrame.Shape.NoFrame)
        results_layout = QVBoxLayout(self.silence_results_group)
        results_layout.setContentsMargins(0, 4, 0, 0)
        results_title = QLabel("RÉSULTATS")
        results_title.setStyleSheet("color: #ab7dfa; font-weight: 700; font-size: 9pt;")
        results_layout.addWidget(results_title)
        self.summary_label = QLabel(
            "L’analyse affichera ici les passages proposés."
        )
        self.summary_label.setWordWrap(True)
        results_layout.addWidget(self.summary_label)
        self.proposal_list = QListWidget()
        self.proposal_list.setMinimumHeight(150)
        self.proposal_list.setMaximumHeight(260)
        self.proposal_list.setSpacing(1)
        self.proposal_list.setAlternatingRowColors(False)
        self.proposal_list.setStyleSheet(
            "QListWidget { background: #130f20; border: 1px solid #3b3256; }"
            "QListWidget::item { color: #eef4ff; padding: 7px 6px; "
            "border-bottom: 1px solid #2d2545; }"
            "QListWidget::item:selected { background: #5d31a8; color: white; }"
        )
        self.proposal_list.itemChanged.connect(self._selection_updated)
        self.proposal_list.itemClicked.connect(self._seek_to_item)
        results_layout.addWidget(self.proposal_list)
        choice_row = QHBoxLayout()
        self.select_all_button = QPushButton("Tout cocher")
        self.select_none_button = QPushButton("Tout décocher")
        self.select_all_button.clicked.connect(lambda: self._check_all(True))
        self.select_none_button.clicked.connect(lambda: self._check_all(False))
        choice_row.addWidget(self.select_all_button)
        choice_row.addWidget(self.select_none_button)
        results_layout.addLayout(choice_row)

        self.silence_action = QComboBox()
        self.silence_action.addItem("Accélérer les silences", "speed_up")
        self.silence_action.addItem("Supprimer les silences", "remove")
        self.silence_action.setToolTip(
            "L’accélération conserve les pauses et leur son, mais les lit plus vite."
        )
        self.silence_action.currentIndexChanged.connect(
            self._silence_action_changed
        )
        action_row = QHBoxLayout()
        self.silence_action_label = QLabel("Action")
        action_row.addWidget(self.silence_action_label, 1)
        action_row.addWidget(self.silence_action)
        results_layout.addLayout(action_row)

        self.silence_speed = QComboBox()
        for label, factor in (("×2", 2.0), ("×4", 4.0), ("×6", 6.0)):
            self.silence_speed.addItem(label, factor)
        self.silence_speed.setCurrentIndex(1)
        self.silence_speed.setToolTip(
            "Vitesse appliquée uniquement aux zones rouges prévisualisées."
        )
        self.silence_speed.currentIndexChanged.connect(self._selection_updated)
        self.speed_row = QHBoxLayout()
        self.silence_speed_label = QLabel("Vitesse des pauses")
        self.speed_row.addWidget(self.silence_speed_label, 1)
        self.speed_row.addWidget(self.silence_speed)
        results_layout.addLayout(self.speed_row)
        self.close_gaps = QCheckBox("Raccorder automatiquement les segments")
        self.close_gaps.setChecked(True)
        self.close_gaps.setToolTip(
            "Referme les silences sur la piste du clip sélectionné."
        )
        results_layout.addWidget(self.close_gaps)
        self.apply_button = QPushButton("Appliquer les coupes cochées")
        self.apply_button.setEnabled(False)
        self.apply_button.clicked.connect(self._request_apply)
        results_layout.addWidget(self.apply_button)
        self.silence_note = QLabel(
            "Les zones rouges montrent exactement les portions concernées. "
            "Cliquez sur une ligne pour l’écouter avant application. L’opération "
            "complète s’annule avec Ctrl+Z."
        )
        self.silence_note.setWordWrap(True)
        self.silence_note.setStyleSheet("color: #98a4b8;")
        results_layout.addWidget(self.silence_note)
        self.silence_section.body_layout.addWidget(self.silence_results_group)

        self.scene_group = QWidget()
        scene_layout = QVBoxLayout(self.scene_group)
        scene_layout.setContentsMargins(0, 0, 0, 0)
        scene_layout.setSpacing(7)
        self.scene_status = QLabel(
            "Compare les cadrages durables et ignore les doigts, flous et mouvements brefs."
        )
        self.scene_status.setWordWrap(True)
        self.scene_status.setObjectName("aiStatusLabel")
        scene_layout.addWidget(self.scene_status)
        self.scene_sensitivity = QSpinBox()
        self.scene_sensitivity.setRange(1, 100)
        self.scene_sensitivity.setValue(55)
        self.scene_sensitivity.setSuffix(" %")
        self.scene_sensitivity.setToolTip(
            "Une sensibilité élevée accepte des différences de cadrage plus discrètes."
        )
        scene_layout.addLayout(
            self._setting_row("Sensibilité", self.scene_sensitivity)
        )
        self.scene_minimum = QSpinBox()
        self.scene_minimum.setRange(100, 10_000)
        self.scene_minimum.setSingleStep(100)
        self.scene_minimum.setValue(500)
        self.scene_minimum.setSuffix(" ms")
        self.scene_minimum.setToolTip(
            "Évite de proposer plusieurs changements trop proches dans le temps."
        )
        scene_layout.addLayout(
            self._setting_row("Intervalle minimum", self.scene_minimum)
        )
        self.scene_analyze_button = QPushButton("Détecter les changements de plan")
        self.scene_analyze_button.setEnabled(False)
        self.scene_analyze_button.clicked.connect(self._request_scene_detection)
        scene_layout.addWidget(self.scene_analyze_button)
        self.scene_progress = QProgressBar()
        self.scene_progress.setRange(0, 100)
        self.scene_progress.setVisible(False)
        self.scene_cancel_button = QPushButton("Annuler")
        self.scene_cancel_button.setVisible(False)
        self.scene_cancel_button.clicked.connect(self.cancelRequested)
        scene_progress_row = QHBoxLayout()
        scene_progress_row.addWidget(self.scene_progress, 1)
        scene_progress_row.addWidget(self.scene_cancel_button)
        scene_layout.addLayout(scene_progress_row)
        self.scene_section.body_layout.addWidget(self.scene_group)

        self.scene_results_group = QFrame()
        self.scene_results_group.setFrameShape(QFrame.Shape.NoFrame)
        scene_results_layout = QVBoxLayout(self.scene_results_group)
        scene_results_layout.setContentsMargins(0, 4, 0, 0)
        scene_results_title = QLabel("RÉSULTATS")
        scene_results_title.setStyleSheet(
            "color: #56d9ec; font-weight: 700; font-size: 9pt;"
        )
        scene_results_layout.addWidget(scene_results_title)
        self.scene_summary = QLabel("Lancez une détection pour afficher les points de coupe.")
        self.scene_summary.setWordWrap(True)
        scene_results_layout.addWidget(self.scene_summary)
        self.scene_list = QListWidget()
        self.scene_list.setMinimumHeight(150)
        self.scene_list.setMaximumHeight(260)
        self.scene_list.setSpacing(1)
        self.scene_list.setStyleSheet(
            "QListWidget { background: #130f20; border: 1px solid #3b3256; }"
            "QListWidget::item { color: #eef4ff; padding: 6px; "
            "border-bottom: 1px solid #2d2545; }"
            "QListWidget::item:selected { background: #24748a; color: white; }"
        )
        self.scene_list.itemChanged.connect(self._scene_selection_updated)
        self.scene_list.itemClicked.connect(self._seek_to_scene_item)
        scene_results_layout.addWidget(self.scene_list)
        scene_choice_row = QHBoxLayout()
        self.scene_all_button = QPushButton("Tout cocher")
        self.scene_none_button = QPushButton("Tout décocher")
        self.scene_all_button.setEnabled(False)
        self.scene_none_button.setEnabled(False)
        self.scene_all_button.clicked.connect(lambda: self._check_all_scenes(True))
        self.scene_none_button.clicked.connect(lambda: self._check_all_scenes(False))
        scene_choice_row.addWidget(self.scene_all_button)
        scene_choice_row.addWidget(self.scene_none_button)
        scene_results_layout.addLayout(scene_choice_row)
        self.scene_apply_button = QPushButton("Découper aux points cochés")
        self.scene_apply_button.setEnabled(False)
        self.scene_apply_button.clicked.connect(self._request_scene_apply)
        scene_results_layout.addWidget(self.scene_apply_button)
        self.scene_note = QLabel(
            "Les traits cyan sont seulement une prévisualisation. L’opération entière "
            "s’annule en une fois avec Ctrl+Z."
        )
        self.scene_note.setWordWrap(True)
        self.scene_note.setStyleSheet("color: #98a4b8;")
        scene_results_layout.addWidget(self.scene_note)
        self.scene_section.body_layout.addWidget(self.scene_results_group)

        self.autozoom_group = QWidget()
        autozoom_layout = QVBoxLayout(self.autozoom_group)
        autozoom_layout.setContentsMargins(0, 0, 0, 0)
        autozoom_layout.setSpacing(7)
        self.autozoom_status = QLabel(
            "La parole règle le rythme ; le visage principal pilote le cadrage."
        )
        self.autozoom_status.setWordWrap(True)
        self.autozoom_status.setObjectName("aiStatusLabel")
        autozoom_layout.addWidget(self.autozoom_status)
        self.autozoom_intensity = QDoubleSpinBox()
        self.autozoom_intensity.setRange(0.0, 100.0)
        self.autozoom_intensity.setDecimals(1)
        self.autozoom_intensity.setSingleStep(1.0)
        self.autozoom_intensity.setValue(12.0)
        self.autozoom_intensity.setSuffix(" %")
        self.autozoom_intensity.setToolTip("Zoom maximal ajouté à l’échelle actuelle.")
        autozoom_layout.addLayout(self._setting_row("Intensité", self.autozoom_intensity))

        self.autozoom_minimum = QSpinBox()
        self.autozoom_minimum.setRange(250, 10_000)
        self.autozoom_minimum.setSingleStep(50)
        self.autozoom_minimum.setValue(700)
        self.autozoom_minimum.setSuffix(" ms")
        self.autozoom_minimum.setToolTip("Une séquence parlée plus courte est ignorée.")
        autozoom_layout.addLayout(self._setting_row("Parole minimum", self.autozoom_minimum))

        self.autozoom_transition = QSpinBox()
        self.autozoom_transition.setRange(80, 2_000)
        self.autozoom_transition.setSingleStep(20)
        self.autozoom_transition.setValue(650)
        self.autozoom_transition.setSuffix(" ms")
        autozoom_layout.addLayout(self._setting_row("Durée du mouvement", self.autozoom_transition))

        self.autozoom_face_tracking = QCheckBox("Suivre le visage principal")
        self.autozoom_face_tracking.setChecked(True)
        self.autozoom_face_tracking.setToolTip(
            "Analyse une image par seconde, verrouille le visage dominant même "
            "s’il y en a plusieurs et amortit les mouvements de cadrage."
        )
        self.autozoom_face_tracking.toggled.connect(self._face_tracking_toggled)
        autozoom_layout.addWidget(self.autozoom_face_tracking)

        self.autozoom_replace = QCheckBox("Remplacer l’animation existante")
        self.autozoom_replace.setChecked(True)
        self.autozoom_replace.setToolTip("Décochez pour conserver les keyframes déjà présentes.")
        autozoom_layout.addWidget(self.autozoom_replace)
        self._face_tracking_toggled(True)
        self.autozoom_button = QPushButton("Générer l’autozoom du clip")
        self.autozoom_button.setEnabled(False)
        self.autozoom_button.clicked.connect(self._request_autozoom)
        autozoom_layout.addWidget(self.autozoom_button)
        self.autozoom_progress = QProgressBar()
        self.autozoom_progress.setRange(0, 100)
        self.autozoom_progress.setVisible(False)
        self.autozoom_cancel_button = QPushButton("Annuler l’analyse en cours")
        self.autozoom_cancel_button.setVisible(False)
        self.autozoom_cancel_button.clicked.connect(self.cancelRequested)
        autozoom_progress_row = QHBoxLayout()
        autozoom_progress_row.addWidget(self.autozoom_progress, 1)
        autozoom_progress_row.addWidget(self.autozoom_cancel_button)
        autozoom_layout.addLayout(autozoom_progress_row)
        self.autozoom_queue_status = QLabel("File d’attente vide.")
        self.autozoom_queue_status.setWordWrap(True)
        self.autozoom_queue_status.setObjectName("aiStatusLabel")
        autozoom_layout.addWidget(self.autozoom_queue_status)
        self.autozoom_section.body_layout.addWidget(self.autozoom_group)

        self._build_stabilization()
        self._build_faces()
        self._build_cutout()
        self._build_subject()

        content.setVisible(False)
        outer.addWidget(content)
        outer.addWidget(self.tool_stack, 1)

        self.clear_result()
        self.clear_scene_result()

        for widget in (
            self.threshold,
            self.minimum,
            self.margin_before,
            self.margin_after,
        ):
            widget.valueChanged.connect(self._settings_changed)
        self.adaptive.toggled.connect(self._settings_changed)
        self.scene_sensitivity.valueChanged.connect(self._scene_settings_changed)
        self.scene_minimum.valueChanged.connect(self._scene_settings_changed)

    # ------------------------------------------------------- V0.7.0 stabilisation
    def _build_stabilization(self) -> None:
        group = QWidget()
        layout = QVBoxLayout(group)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(7)
        self.stab_status = QLabel(
            "Choisissez la force puis stabilisez. Un léger zoom automatique cache les bords."
        )
        self.stab_status.setWordWrap(True)
        self.stab_status.setObjectName("aiStatusLabel")
        layout.addWidget(self.stab_status)
        self.stab_mode = QComboBox()
        self.stab_mode.addItem("Douce — garde les mouvements voulus", "douce")
        self.stab_mode.addItem("Forte — image très posée", "forte")
        self.stab_mode.addItem("Maximale — gros tremblements (recadre beaucoup)", "maximale")
        self.stab_mode.setToolTip(
            "Douce : enlève les tremblements, garde les panoramiques.\n"
            "Forte : lisse beaucoup plus le mouvement (zoom un peu plus fort)."
        )
        layout.addLayout(self._setting_row("Force", self.stab_mode))
        self.stab_button = QPushButton("Stabiliser le clip")
        self.stab_button.setEnabled(False)
        self.stab_button.clicked.connect(self._request_stabilize)
        layout.addWidget(self.stab_button)
        self.stab_progress = QProgressBar()
        self.stab_progress.setRange(0, 100)
        self.stab_progress.setVisible(False)
        self.stab_cancel = QPushButton("Annuler l’analyse")
        self.stab_cancel.setVisible(False)
        self.stab_cancel.clicked.connect(self.cancelRequested)
        row = QHBoxLayout()
        row.addWidget(self.stab_progress, 1)
        row.addWidget(self.stab_cancel)
        layout.addLayout(row)
        self.stab_compare = QCheckBox("Voir l’original (avant) dans le lecteur")
        self.stab_compare.setToolTip(
            "Seulement dans le lecteur : l’export reste stabilisé."
        )
        self.stab_compare.toggled.connect(
            lambda checked: self.stabilizeCompareToggled.emit(self._clip_id, bool(checked))
        )
        layout.addWidget(self.stab_compare)
        self.stab_remove = QPushButton("Retirer la stabilisation")
        self.stab_remove.clicked.connect(
            lambda: self.stabilizeRemoveRequested.emit(self._clip_id)
        )
        layout.addWidget(self.stab_remove)
        self.stabilize_section.body_layout.addWidget(group)
        self._refresh_stabilization_ui()

    # ------------------------------------------------------- V0.8.3 suivi de sujet
    def _build_subject(self) -> None:
        group = QWidget()
        layout = QVBoxLayout(group)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(7)
        self.subject_status = QLabel(
            "1. Sélectionnez le clip, placez la tête de lecture sur une image où le sujet "
            "est visible, puis dessinez un rectangle autour de lui."
        )
        self.subject_status.setWordWrap(True)
        self.subject_status.setObjectName("aiStatusLabel")
        layout.addWidget(self.subject_status)
        self.subject_draw = QPushButton("1. Dessiner le sujet dans le lecteur")
        self.subject_draw.clicked.connect(self.subjectDrawRequested)
        layout.addWidget(self.subject_draw)
        # V0.12.4 : quoi suivre (avant : une case « Objet ou main »).
        self.subject_kind = QComboBox()
        self.subject_kind.addItem("Automatique", "auto")
        self.subject_kind.addItem("Une personne entière", "person")
        self.subject_kind.addItem("Un objet ou une partie du corps (précis)", "object")
        self.subject_kind.setToolTip(
            "Personne entière : suivie grâce à son visage.\n"
            "Objet ou partie du corps (main, tête, ballon…) : seul ce qui est dans le\n"
            "rectangle est suivi, recadré régulièrement par l'IA de détourage (plus lent).\n"
            "Automatique : personne si un visage est dans le rectangle, sinon objet."
        )
        layout.addLayout(self._setting_row("Quoi suivre", self.subject_kind))
        self.subject_show_rect = QCheckBox("Afficher le rectangle de suivi dans le lecteur")
        self.subject_show_rect.setToolTip(
            "Décochez pour masquer le rectangle vert quand le suivi est terminé. "
            "Le suivi, le texte qui suit et l'export ne changent pas."
        )
        self.subject_show_rect.setChecked(True)
        self.subject_show_rect.toggled.connect(self.subjectRectVisibleChanged)
        layout.addWidget(self.subject_show_rect)
        self.subject_track = QPushButton("2. Suivre le sujet")
        self.subject_track.clicked.connect(self.subjectTrackRequested)
        layout.addWidget(self.subject_track)
        self.subject_progress = QProgressBar()
        self.subject_progress.setRange(0, 100)
        self.subject_progress.setVisible(False)
        self.subject_cancel = QPushButton("Annuler")
        self.subject_cancel.setVisible(False)
        self.subject_cancel.clicked.connect(self.subjectCancelRequested)
        row = QHBoxLayout()
        row.addWidget(self.subject_progress, 1)
        row.addWidget(self.subject_cancel)
        layout.addLayout(row)
        # V0.8.3.1 : le clip lui-même zoome et suit le sujet (comme le 9:16 visage).
        frame_row = QHBoxLayout()
        self.subject_zoom = QComboBox()
        for zoom, label in ((1.25, "Zoom ×1,25"), (1.5, "Zoom ×1,5"), (2.0, "Zoom ×2"),
                            (1.0, "Sans zoom (remplir)")):
            self.subject_zoom.addItem(label, zoom)
        self.subject_zoom.setCurrentIndex(1)
        self.subject_zoom.setToolTip(
            "Grossissement de l’image. « Sans zoom » ne bouge que si le cadre du projet "
            "a une autre forme que la vidéo (ex. vidéo 16:9 dans un projet 9:16)."
        )
        frame_row.addWidget(self.subject_zoom)
        self.subject_frame = QPushButton("3. Cadrer la vidéo sur le sujet")
        self.subject_frame.setToolTip(
            "La vidéo zoome et se déplace pour garder le sujet au centre, sans bord noir "
            "(Ctrl+Z pour annuler)."
        )
        self.subject_frame.clicked.connect(
            lambda: self.subjectFrameRequested.emit(float(self.subject_zoom.currentData() or 1.5))
        )
        frame_row.addWidget(self.subject_frame, 1)
        layout.addLayout(frame_row)
        self.subject_target = QLabel("")
        self.subject_target.setWordWrap(True)
        self.subject_target.setObjectName("aiStatusLabel")
        layout.addWidget(self.subject_target)
        self.subject_follow = QPushButton("Ou : faire suivre le texte / l’image sélectionné")
        self.subject_follow.setToolTip(
            "Placez d’abord le texte ou l’image à côté du sujet, sélectionnez-le sur la "
            "timeline, puis cliquez : sa position suit le sujet (Ctrl+Z pour annuler)."
        )
        self.subject_follow.clicked.connect(self.subjectFollowRequested)
        layout.addWidget(self.subject_follow)
        self.subject_clear = QPushButton("Effacer le suivi")
        self.subject_clear.clicked.connect(self.subjectClearRequested)
        layout.addWidget(self.subject_clear)
        self.subject_section.body_layout.addWidget(group)
        self.set_subject_state({})

    def set_subject_state(self, state: dict) -> None:
        """Texte et boutons du suivi de sujet (l'état vit dans la fenêtre principale)."""

        self._subject_state = dict(state)
        if not hasattr(self, "subject_draw"):
            return
        running = bool(state.get("running"))
        drawn = bool(state.get("drawn"))
        tracked = bool(state.get("tracked"))
        drawing = bool(state.get("drawing"))
        target = str(state.get("target") or "")
        self.subject_draw.setEnabled(bool(state.get("can_draw")) and not running)
        self.subject_draw.setText(
            "Redessiner le sujet" if drawn or tracked else "1. Dessiner le sujet dans le lecteur"
        )
        self.subject_track.setEnabled(drawn and not running and not drawing)
        self.subject_track.setVisible(drawn or tracked)
        self.subject_progress.setVisible(running)
        self.subject_cancel.setVisible(running)
        self.subject_follow.setVisible(tracked)
        self.subject_follow.setEnabled(tracked and bool(target) and not running)
        self.subject_frame.setVisible(tracked)
        self.subject_zoom.setVisible(tracked)
        self.subject_frame.setEnabled(tracked and not running)
        self.subject_clear.setVisible(drawn or tracked)
        self.subject_target.setVisible(tracked)
        if tracked:
            self.subject_target.setText(
                f"Élément sélectionné : {target}" if target
                else "Pour qu’un texte ou une image suive le sujet : sélectionnez-le sur la timeline."
            )
        message = str(state.get("message") or "")
        if message:
            self.subject_status.setText(message)

    def set_subject_progress(self, value: int) -> None:
        self.subject_progress.setValue(int(value))

    def show_subject_tool(self) -> None:
        self._show_tool(self.subject_section)

    # ------------------------------------------------------------ V0.8.0 visages
    def _build_faces(self) -> None:
        group = QWidget()
        layout = QVBoxLayout(group)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(7)
        self.face_status = QLabel(
            "Analysez le clip : chaque personne trouvée apparaît une seule fois, avec sa vignette."
        )
        self.face_status.setWordWrap(True)
        self.face_status.setObjectName("aiStatusLabel")
        layout.addWidget(self.face_status)
        self.face_analyze = QPushButton("Analyser les visages")
        self.face_analyze.setEnabled(False)
        self.face_analyze.clicked.connect(
            lambda: self._clip_id and self.faceAnalysisRequested.emit(self._clip_id)
        )
        layout.addWidget(self.face_analyze)
        self.face_progress = QProgressBar()
        self.face_progress.setRange(0, 100)
        self.face_progress.setVisible(False)
        self.face_cancel = QPushButton("Annuler l’analyse")
        self.face_cancel.setVisible(False)
        self.face_cancel.clicked.connect(self.faceCancelRequested)
        row = QHBoxLayout()
        row.addWidget(self.face_progress, 1)
        row.addWidget(self.face_cancel)
        layout.addLayout(row)
        self.face_list = QListWidget()
        self.face_list.setIconSize(QSize(56, 56))
        self.face_list.setWordWrap(True)
        self.face_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.face_list.setMinimumHeight(150)
        self.face_list.setToolTip(
            "Une ligne par personne, même si elle sort du cadre et revient.\nCochez celles à flouter. Double-clic : aller à cette personne dans le lecteur."
        )
        self.face_list.itemDoubleClicked.connect(self._seek_to_face)
        layout.addWidget(self.face_list)
        self.face_style = QComboBox()
        for value, label in (("flou", "Flou"), ("flou_fort", "Flou fort")):
            self.face_style.addItem(label, value)
        layout.addLayout(self._setting_row("Style", self.face_style))
        self.face_apply = QPushButton("Flouter les personnes cochées")
        self.face_apply.clicked.connect(self._request_face_blur)
        layout.addWidget(self.face_apply)
        self.face_compare = QCheckBox("Voir sans flou dans le lecteur")
        self.face_compare.setToolTip("Seulement dans le lecteur : l’export reste flouté.")
        self.face_compare.toggled.connect(
            lambda checked: self.faceBlurCompareToggled.emit(self._clip_id, bool(checked))
        )
        layout.addWidget(self.face_compare)
        self.face_remove = QPushButton("Retirer le flou")
        self.face_remove.clicked.connect(
            lambda: self.faceBlurRemoveRequested.emit(self._clip_id)
        )
        layout.addWidget(self.face_remove)
        self.faces_section.body_layout.addWidget(group)
        self._refresh_faces_ui()

    # ------------------------------------------------------- V0.12.0 détourage
    def _build_cutout(self) -> None:
        from PySide6.QtCore import QTimer

        group = QWidget()
        layout = QVBoxLayout(group)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(7)
        self.cutout_status = QLabel("")
        self.cutout_status.setWordWrap(True)
        self.cutout_status.setObjectName("aiStatusLabel")
        layout.addWidget(self.cutout_status)
        self.cutout_mode = QComboBox()
        self.cutout_mode.addItem("Fond flou", "flou")
        self.cutout_mode.addItem("Fond de couleur", "couleur")
        self.cutout_mode.addItem("Fond transparent (pistes du dessous)", "transparent")
        self.cutout_mode.addItem("Fond d’origine (pour un titre derrière)", "original")
        self.cutout_mode.setToolTip(
            "Fond flou : effet portrait.\n"
            "Fond de couleur : la personne sur un fond uni.\n"
            "Fond transparent : on voit la piste du dessous (V1) derrière la personne.\n"
            "Fond d’origine : rien ne change, mais un titre coché\n"
            "« Derrière la personne » passe derrière elle."
        )
        self.cutout_mode.currentIndexChanged.connect(self._cutout_mode_changed)
        layout.addLayout(self._setting_row("Fond", self.cutout_mode))
        self.cutout_blur = QSpinBox()
        self.cutout_blur.setRange(0, 100)
        self.cutout_blur.setSuffix(" %")
        self.cutout_blur.setToolTip("Force du flou du fond")
        self.cutout_blur_row = self._setting_row("Flou du fond", self.cutout_blur)
        layout.addLayout(self.cutout_blur_row)
        self.cutout_color = QPushButton("")
        self.cutout_color.setFixedWidth(46)
        self.cutout_color.setToolTip("Couleur du fond")
        self.cutout_color.clicked.connect(self._pick_cutout_color)
        self.cutout_color_row = self._setting_row("Couleur", self.cutout_color)
        layout.addLayout(self.cutout_color_row)
        self.cutout_soft = QSpinBox()
        self.cutout_soft.setRange(0, 100)
        self.cutout_soft.setSuffix(" %")
        self.cutout_soft.setToolTip("0 % : contour net ; 100 % : contour très doux")
        layout.addLayout(self._setting_row("Bords doux", self.cutout_soft))
        # V0.12.3 : personne (automatique) ou objet / zone (rectangle).
        self.cutout_target = QComboBox()
        self.cutout_target.addItem("Personne (automatique)", "personne")
        self.cutout_target.addItem("Objet ou zone (rectangle à dessiner)", "objet")
        self.cutout_target.setToolTip(
            "Personne : trouvée toute seule sur tout le clip.\n"
            "Objet ou zone : dessine un rectangle autour (tasse, voiture, logo,\n"
            "animal…) ; il est suivi sur tout le clip et détouré image par image."
        )
        self.cutout_target.currentIndexChanged.connect(self._cutout_target_changed)
        self.cutout_target_row = self._setting_row("Quoi", self.cutout_target)
        layout.addLayout(self.cutout_target_row)
        self.cutout_quality = QComboBox()
        self.cutout_quality.addItem("Haute (cheveux, bords fins)", "haute")
        self.cutout_quality.addItem("Rapide (contour plus grossier)", "rapide")
        self.cutout_quality.setToolTip(
            "Haute : réseau MODNet, sur la carte graphique quand c'est possible.\n"
            "Rapide : réseau léger, environ 3 fois plus rapide sans carte graphique."
        )
        self.cutout_quality_row = self._setting_row("Précision", self.cutout_quality)
        layout.addLayout(self.cutout_quality_row)
        self.cutout_apply = QPushButton("Détourer la personne")
        self.cutout_apply.setEnabled(False)
        self.cutout_apply.clicked.connect(self._request_cutout)
        layout.addWidget(self.cutout_apply)
        self.cutout_progress = QProgressBar()
        self.cutout_progress.setRange(0, 100)
        self.cutout_progress.setVisible(False)
        self.cutout_cancel = QPushButton("Annuler")
        self.cutout_cancel.setVisible(False)
        self.cutout_cancel.clicked.connect(self.cutoutCancelRequested)
        row = QHBoxLayout()
        row.addWidget(self.cutout_progress, 1)
        row.addWidget(self.cutout_cancel)
        layout.addLayout(row)
        self.cutout_compare = QCheckBox("Voir l’original dans le lecteur")
        self.cutout_compare.setToolTip("Seulement dans le lecteur : l’export reste détouré.")
        self.cutout_compare.toggled.connect(
            lambda checked: self.cutoutCompareToggled.emit(self._clip_id, bool(checked))
        )
        layout.addWidget(self.cutout_compare)
        # V0.12.4 : raccourci vers le texte derrière le sujet.
        self.cutout_text_behind = QPushButton("Ajouter un texte derrière le sujet")
        self.cutout_text_behind.setToolTip(
            "Crée un titre à la tête de lecture, déjà placé derrière le sujet détouré.\n"
            "Pour un titre existant : clic droit dessus dans la timeline\n"
            "› « Passer derrière le sujet détouré »."
        )
        self.cutout_text_behind.clicked.connect(
            lambda: self.cutoutTextBehindRequested.emit(self._clip_id))
        layout.addWidget(self.cutout_text_behind)
        self.cutout_remove = QPushButton("Retirer le détourage")
        self.cutout_remove.clicked.connect(lambda: self.cutoutRemoveRequested.emit(self._clip_id))
        layout.addWidget(self.cutout_remove)
        self._cutout_colour = "#121018"
        self._cutout_loading = False
        # Un seul Ctrl+Z par réglage : la valeur part 0,4 s après la dernière flèche.
        self._cutout_timer = QTimer(self)
        self._cutout_timer.setSingleShot(True)
        self._cutout_timer.setInterval(400)
        self._cutout_timer.timeout.connect(self._commit_cutout_settings)
        for box in (self.cutout_blur, self.cutout_soft):
            box.valueChanged.connect(self._cutout_value_changed)
        self.cutout_section.body_layout.addWidget(group)
        self._refresh_cutout_ui()

    def cutout_values(self) -> dict:
        return {
            "subject_mode": str(self.cutout_mode.currentData()),
            "subject_blur": float(self.cutout_blur.value()),
            "subject_softness": float(self.cutout_soft.value()),
            "subject_color": self._cutout_colour,
        }

    def _request_cutout(self) -> None:
        if self._clip_id:
            values = self.cutout_values()
            values["fast"] = self.cutout_quality.currentData() == "rapide"
            values["target"] = self.cutout_target.currentData()
            self.cutoutAnalysisRequested.emit(self._clip_id, values)

    def _cutout_target_changed(self) -> None:
        objet = self.cutout_target.currentData() == "objet"
        self.cutout_apply.setText("Dessiner l’objet puis détourer" if objet
                                  else "Détourer la personne")
        for index in range(self.cutout_quality_row.count()):
            widget = self.cutout_quality_row.itemAt(index).widget()
            if widget is not None:
                widget.setVisible(not objet and not self._cutout_active())

    def set_cutout_drawing(self) -> None:
        self._show_tool(self.cutout_section)
        self.cutout_status.setText(
            "Dessine un rectangle autour de l’objet dans le lecteur (sur une image où il est "
            "bien visible). « Annuler » pour renoncer."
        )
        self.cutout_cancel.setVisible(True)

    def _cutout_active(self):
        clip, _media = self._selected_clip()
        return clip if clip is not None and clip.subject_mode and clip.subject_key else None

    def _cutout_mode_changed(self) -> None:
        self._refresh_cutout_rows()
        if self._cutout_loading:
            return
        clip = self._cutout_active()
        if clip is not None:
            self.cutoutChangeRequested.emit(clip.id, {"subject_mode": self.cutout_mode.currentData()})

    def _cutout_value_changed(self) -> None:
        if not self._cutout_loading and self._cutout_active() is not None:
            self._cutout_timer.start()

    def _commit_cutout_settings(self) -> None:
        clip = self._cutout_active()
        if clip is not None:
            values = self.cutout_values()
            values.pop("subject_mode")
            self.cutoutChangeRequested.emit(clip.id, values)

    def _pick_cutout_color(self) -> None:
        from PySide6.QtWidgets import QColorDialog

        colour = QColorDialog.getColor(QColor(self._cutout_colour), self, "Couleur du fond")
        if not colour.isValid():
            return
        self._cutout_colour = colour.name()
        self._paint_cutout_colour()
        clip = self._cutout_active()
        if clip is not None:
            self.cutoutChangeRequested.emit(clip.id, {"subject_color": self._cutout_colour})

    def _paint_cutout_colour(self) -> None:
        self.cutout_color.setStyleSheet(
            f"background:{self._cutout_colour};border:1px solid #556;border-radius:3px;"
        )

    def _refresh_cutout_rows(self) -> None:
        mode = self.cutout_mode.currentData()
        for layout, visible in ((self.cutout_blur_row, mode == "flou"),
                                (self.cutout_color_row, mode == "couleur")):
            for index in range(layout.count()):
                widget = layout.itemAt(index).widget()
                if widget is not None:
                    widget.setVisible(visible)

    def set_cutout_running(self, clip_id: str) -> None:
        self._show_tool(self.cutout_section)
        self._cutout_running_clip_id = str(clip_id)
        import time

        self._cutout_started = time.monotonic()
        self.cutout_progress.setValue(0)
        self._refresh_cutout_ui()
        self.cutout_status.setText("Détourage de la personne, image par image…")

    def set_cutout_progress(self, value: int) -> None:
        import time

        value = int(value)
        self.cutout_progress.setValue(value)
        started = getattr(self, "_cutout_started", 0.0)
        if started and 5 <= value < 100:
            elapsed = time.monotonic() - started
            remaining = elapsed * (100 - value) / max(1, value - 2)
            if remaining >= 90:
                text = f"environ {round(remaining / 60)} min restantes"
            else:
                text = f"environ {max(5, round(remaining / 5) * 5)} s restantes"
            self.cutout_status.setText(f"Détourage en cours… {text}.")

    def set_cutout_finished(self, message: str) -> None:
        self._cutout_running_clip_id = ""
        self._refresh_cutout_ui()
        if message:
            self.cutout_status.setText(message)

    def _refresh_cutout_ui(self) -> None:
        if not hasattr(self, "cutout_apply"):
            return
        running = bool(self._cutout_running_clip_id)
        clip, media = self._selected_clip()
        usable = bool(clip is not None and media is not None and media.has_video
                      and not media.is_image and media.is_online and not clip.is_freeze_frame)
        active = bool(clip is not None and clip.subject_mode and clip.subject_key)
        self._cutout_loading = True
        try:
            if clip is not None and not self._cutout_timer.isActive():
                if clip.subject_mode:
                    index = self.cutout_mode.findData(clip.subject_mode)
                    if index >= 0:
                        self.cutout_mode.setCurrentIndex(index)
                self.cutout_blur.setValue(int(round(clip.subject_blur)))
                self.cutout_soft.setValue(int(round(clip.subject_softness)))
                self._cutout_colour = clip.subject_color
            self._paint_cutout_colour()
        finally:
            self._cutout_loading = False
        self._refresh_cutout_rows()
        self.cutout_progress.setVisible(running)
        self.cutout_cancel.setVisible(running)
        self.cutout_apply.setVisible(not active)
        self.cutout_apply.setEnabled(usable and not running)
        self.cutout_quality.setEnabled(not running)
        self.cutout_target.setEnabled(not running)
        for index in range(self.cutout_target_row.count()):
            widget = self.cutout_target_row.itemAt(index).widget()
            if widget is not None:
                widget.setVisible(not active)
        self._cutout_target_changed()
        self.cutout_remove.setVisible(active)
        self.cutout_compare.setVisible(active)
        self.cutout_text_behind.setVisible(active)
        from cuvio.services.subject_cutout_service import PREVIEW_BYPASS

        self.cutout_compare.blockSignals(True)
        self.cutout_compare.setChecked(bool(clip is not None and clip.id in PREVIEW_BYPASS))
        self.cutout_compare.blockSignals(False)
        if not running:
            if clip is None:
                self.cutout_status.setText("Sélectionnez un clip vidéo.")
            elif not usable:
                self.cutout_status.setText("Le détourage demande un clip vidéo.")
            elif active:
                self.cutout_status.setText(
                    "Détourage actif. Change le fond ou les bords : le lecteur suit tout de suite."
                )
            else:
                self.cutout_status.setText(
                    "Choisis quoi détourer et le fond, puis lance. L’analyse passe une fois "
                    "sur le clip (environ la durée du clip)."
                )

    def _face_key_for(self, clip) -> str:
        if clip is None:
            return ""
        return self._face_keys.get(clip.id) or clip.face_blur_key or ""

    def _fill_face_list(self, clip, key: str) -> None:
        """V0.8.1: one line per *person* (all their appearances, across shots),
        plus one line gathering the doubtful detections."""

        from cuvio.services.face_blur_service import shared_service

        self.face_list.clear()
        analysis = shared_service().load_analysis(key) if key else None
        if analysis is None or clip is None:
            return
        main = analysis.main_person_id()
        chosen = set(clip.face_blur_tracks) if clip.face_blur_tracks else set(
            analysis.default_selection()
        )
        service = shared_service()
        start, end = clip.source_in_us, clip.source_out_us
        doubtful = []
        number = 0
        for person in analysis.persons():
            seconds = person.seconds_between(start, end, analysis.sample_interval_us)
            if seconds <= 0:
                continue  # only seen in the analysis margins
            if not person.confident:
                doubtful.append((person, seconds))
                continue
            number += 1
            text = f"Personne {number} — {seconds:.1f} s à l’écran".replace(".", ",")
            appearances = len(person.tracks)
            if appearances > 1:
                text += f", {appearances} apparitions"
            if person.person_id == main:
                text += " (principale)"
            inside = [s for t in person.tracks for s in t.samples if start <= s.time_us <= end]
            best = max(inside, key=lambda s: (s.score * min(1.0, s.w * 8), s.w * s.h))
            self._add_face_item(text, person.track_ids, best.time_us,
                                service.thumbnail_path(key, person.best_track().track_id), chosen)
        if doubtful:
            tracks = tuple(t for person, _s in doubtful for t in person.track_ids)
            seconds = sum(value for _p, value in doubtful)
            person = max(doubtful, key=lambda item: item[1])[0]
            item = self._add_face_item(
                f"Détections douteuses ({len(doubtful)}) — {seconds:.1f} s".replace(".", ","),
                tracks, person.best_sample().time_us,
                service.thumbnail_path(key, person.best_track().track_id), chosen,
            )
            item.setToolTip(
                "Sans doute pas des visages (objets, reflets) ou trop brefs pour être sûrs.\n"
                "Cochez pour les flouter aussi."
            )

    def _add_face_item(self, text, track_ids, seek_us, thumb, chosen) -> QListWidgetItem:
        item = QListWidgetItem(text)
        if thumb.is_file():
            item.setIcon(QIcon(str(thumb)))
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        checked = bool(track_ids) and all(track in chosen for track in track_ids)
        item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        item.setData(Qt.ItemDataRole.UserRole, [int(t) for t in track_ids])
        item.setData(Qt.ItemDataRole.UserRole + 1, int(seek_us))
        self.face_list.addItem(item)
        return item

    def _checked_faces(self) -> list[int]:
        result: list[int] = []
        for row in range(self.face_list.count()):
            item = self.face_list.item(row)
            if item.checkState() == Qt.CheckState.Checked:
                result.extend(int(t) for t in item.data(Qt.ItemDataRole.UserRole))
        return sorted(set(result))

    def _seek_to_face(self, item: QListWidgetItem) -> None:
        clip, _media = self._selected_clip()
        if clip is None:
            return
        source = int(item.data(Qt.ItemDataRole.UserRole + 1))
        source = min(max(source, clip.source_in_us), max(clip.source_in_us, clip.source_out_us - 1))
        self.seekRequested.emit(
            clip.timeline_start_us + clip.source_to_timeline_offset_us(source - clip.source_in_us)
        )

    def _request_face_blur(self) -> None:
        clip, _media = self._selected_clip()
        key = self._face_key_for(clip)
        if clip is None or not key:
            return
        self.faceBlurApplyRequested.emit(
            clip.id, self._checked_faces(), key, str(self.face_style.currentData())
        )

    def set_faces_running(self, clip_id: str) -> None:
        self._show_tool(self.faces_section)
        self._face_running_clip_id = str(clip_id)
        self.face_progress.setValue(0)
        self.face_status.setText("Recherche des visages…")
        self._refresh_faces_ui()

    def set_faces_progress(self, value: int) -> None:
        self.face_progress.setValue(int(value))

    def set_faces_result(self, clip_id: str, key: str, message: str) -> None:
        self._face_running_clip_id = ""
        if key:
            self._face_keys[str(clip_id)] = str(key)
            self._face_list_key = None  # force refill
        self._refresh_faces_ui()
        self.face_status.setText(message)

    def set_faces_finished(self, message: str) -> None:
        self._face_running_clip_id = ""
        self._refresh_faces_ui()
        self.face_status.setText(message)

    def _refresh_faces_ui(self) -> None:
        if not hasattr(self, "face_analyze"):
            return
        running = bool(self._face_running_clip_id)
        clip, media = self._selected_clip()
        usable = bool(
            clip is not None and media is not None and media.has_video
            and not media.is_image and media.is_online
        )
        key = self._face_key_for(clip)
        signature = (
            clip.id if clip is not None else "", key,
            tuple(clip.face_blur_tracks) if clip is not None else (),
        )
        if signature != self._face_list_key:
            self._fill_face_list(clip, key)
            self._face_list_key = signature
        has_list = self.face_list.count() > 0
        active = bool(clip is not None and clip.face_blur_tracks)
        self.face_progress.setVisible(running)
        self.face_cancel.setVisible(running)
        self.face_analyze.setEnabled(usable and not running and not
                                     (clip is not None and clip.is_freeze_frame))
        self.face_analyze.setText("Analyser de nouveau" if key else "Analyser les visages")
        self.face_list.setVisible(has_list)
        self.face_style.setEnabled(has_list and not running)
        self.face_apply.setVisible(has_list)
        self.face_apply.setEnabled(has_list and not running)
        self.face_apply.setText("Mettre à jour le flou" if active else "Flouter les personnes cochées")
        self.face_remove.setVisible(active)
        self.face_compare.setVisible(active)
        from cuvio.services.face_blur_service import PREVIEW_BYPASS

        self.face_compare.blockSignals(True)
        self.face_compare.setChecked(bool(clip is not None and clip.id in PREVIEW_BYPASS))
        self.face_compare.blockSignals(False)
        if active:
            index = self.face_style.findData(clip.face_blur_style)
            if index >= 0:
                self.face_style.blockSignals(True)
                self.face_style.setCurrentIndex(index)
                self.face_style.blockSignals(False)
        if not running:
            if clip is None:
                self.face_status.setText("Sélectionnez un clip vidéo.")
            elif not usable:
                self.face_status.setText("La détection de visages demande un clip vidéo.")
            elif active:
                self.face_status.setText(
                    "Flou actif. Cochez / décochez puis « Mettre à jour le flou »."
                )
            elif key and not has_list:
                self.face_status.setText("Aucun visage trouvé dans ce clip.")
            elif key:
                self.face_status.setText(
                    "Cochez les personnes à flouter (par défaut : toutes sauf la personne principale)."
                )
            else:
                self.face_status.setText(
                    "Analysez le clip : chaque personne trouvée apparaît une seule fois, avec sa vignette."
                )

    def _selected_clip(self):
        if self._project is None or not self._clip_id:
            return None, None
        index = self._project.timeline.clip_index(self._clip_id)
        clip = self._project.timeline.clips[index] if index >= 0 else None
        media = self._project.media.get(clip.media_id) if clip is not None else None
        return clip, media

    def _request_stabilize(self) -> None:
        if self._clip_id:
            self.stabilizeRequested.emit(self._clip_id, str(self.stab_mode.currentData()))

    def set_stabilize_running(self, clip_id: str) -> None:
        self._show_tool(self.stabilize_section)
        self._stab_running_clip_id = str(clip_id)
        self.stab_progress.setValue(0)
        self.stab_status.setText("Analyse du mouvement…")
        self._refresh_stabilization_ui()

    def set_stabilize_progress(self, value: int) -> None:
        self.stab_progress.setValue(int(value))

    def set_stabilize_finished(self, message: str) -> None:
        self._stab_running_clip_id = ""
        self.stab_status.setText(message)
        self._refresh_stabilization_ui()

    def _refresh_stabilization_ui(self) -> None:
        if not hasattr(self, "stab_button"):
            return
        running = bool(self._stab_running_clip_id)
        clip, media = self._selected_clip()
        usable = bool(
            clip is not None and media is not None and media.has_video
            and not media.is_image and not clip.is_freeze_frame and media.is_online
        )
        active = bool(clip is not None and clip.stabilize_mode)
        self.stab_progress.setVisible(running)
        self.stab_cancel.setVisible(running)
        self.stab_button.setEnabled(usable and not running)
        self.stab_mode.setEnabled(not running)
        self.stab_button.setText(
            "Changer la stabilisation" if active else "Stabiliser le clip"
        )
        self.stab_remove.setVisible(active)
        self.stab_compare.setVisible(active)
        if active:
            index = self.stab_mode.findData(clip.stabilize_mode)
            if index >= 0 and not running:
                self.stab_mode.blockSignals(True)
                self.stab_mode.setCurrentIndex(index)
                self.stab_mode.blockSignals(False)
        if not running:
            if active:
                self.stab_status.setText(
                    f"Stabilisation {clip.stabilize_mode} active — zoom "
                    f"{clip.stabilize_zoom * 100:.0f} %. Ctrl+Z pour revenir en arrière."
                )
            elif clip is not None and not usable:
                self.stab_status.setText("La stabilisation demande un clip vidéo.")

    @property
    def selected_clip_id(self) -> str:
        return self._clip_id

    @staticmethod
    def _setting_row(label: str, widget: QWidget) -> QHBoxLayout:
        row = QHBoxLayout()
        text = QLabel(label)
        row.addWidget(text, 1)
        row.addWidget(widget)
        return row

    def _tool_section_toggled(
        self,
        active_section: _CollapsibleTool,
        expanded: bool,
    ) -> None:
        if not expanded:
            return
        for section in self._tool_sections:
            if section is not active_section:
                section.set_expanded(False)

    def _filter_tools(self, category: int) -> None:
        count = 0
        for row in range(len(self._tiles) + 2):
            self.tool_grid.setRowStretch(row, 0)
        self.montage_hint.setVisible(category == MONTAGE_GROUP)
        for group, tile in self._tiles:
            self.tool_grid.removeWidget(tile)
            matches = category in (0, group)
            tile.setVisible(matches)
            if matches:
                self.tool_grid.addWidget(tile, 1 + count // 2, count % 2)
                count += 1
        self.tool_grid.setRowStretch(1 + (count + 1) // 2, 1)
        self.tool_grid_page.verticalScrollBar().setValue(0)

    def _tool_visibility_changed(self, section: _CollapsibleTool, shown: bool) -> None:
        page = self._tool_pages.get(id(section))
        if page is None:
            return
        if shown:
            section.back_button.show()
            self.filters.hide()
            self.heading.hide()
            self.tool_stack.setCurrentWidget(page)
            page.verticalScrollBar().setValue(0)
            page.horizontalScrollBar().setValue(0)
            needed = max(section.body.minimumSizeHint().width(),
                         section.body.sizeHint().width()) + 46
            self.toolPageShown.emit(int(needed))
        else:
            section.back_button.hide()
            if self.tool_stack.currentWidget() is page:
                self.filters.show()
                self.heading.show()
                self.tool_stack.setCurrentWidget(self.tool_grid_page)
                self.toolPageShown.emit(0)
        self._update_context()

    def open_tool(self, section: _CollapsibleTool | None) -> None:
        """Ouvre la page d'un outil (None : retour à la grille)."""

        if section is None:
            for item in self._tool_sections:
                item.set_expanded(False)
            self.tool_stack.setCurrentWidget(self.tool_grid_page)
            return
        self._show_tool(section)

    def current_tool(self) -> _CollapsibleTool | None:
        return next((s for s in self._tool_sections if s.expanded), None)

    def _show_tool(self, active_section: _CollapsibleTool) -> None:
        """Keep one clearly identified AI tool open at a time."""
        for section in self._tool_sections:
            section.set_expanded(section is active_section)

    def set_selection(self, project: Project, clip_ids: list[str]) -> None:
        new_clip_id = clip_ids[0] if len(clip_ids) == 1 else ""
        changed = new_clip_id != self._clip_id or project is not self._project
        if changed and self._cutout_timer.isActive():
            # Ce réglage appartient au plan que l'on quitte. L'arrêter avant
            # l'émission évite une nouvelle validation dans projectChanged.
            self._cutout_timer.stop()
            if project is self._project:
                self._commit_cutout_settings()
        self._project = project
        self._selection_count = len(clip_ids)
        self.voice_panel.set_selection(project, clip_ids)
        self._clip_id = new_clip_id
        if changed:
            self.clear_result()
            self.clear_scene_result()
            if hasattr(self, "stab_compare") and self.stab_compare.isChecked():
                self.stab_compare.setChecked(False)

        self._update_context()
        for result, clear in ((self._result, self.clear_result),
                              (self._scene_result, self.clear_scene_result)):
            if result and not self._result_matches(result):
                clear()
        if not self._running and not self._clip_id:
            self.status_label.setText("Sélectionnez un clip contenant du son.")
        self._refresh_analyze_enabled()

    def _result_matches(self, result) -> bool:
        clip, _ = self._selected_clip()
        return bool(clip and result.clip_id == clip.id and result.media_id == clip.media_id
                    and result.timeline_start_us == clip.timeline_start_us
                    and result.source_in_us == clip.source_in_us
                    and result.clip_duration_us == clip.duration_us)

    def _update_context(self) -> None:
        project = self._project
        if project is None:
            return
        count = getattr(self, "_selection_count", 0)
        clip, media = self._selected_clip()
        tool = self.current_tool()
        self.pick_clip.setVisible(bool(not count and project.timeline.clips
                                      and tool is not self.voice_section))
        self.selection_label.setToolTip(media.filename if media else "")
        if count == 0 and not project.timeline.clips:
            message = "Ajoutez un média à la timeline pour commencer."
        elif tool is self.voice_section and count != 1:
            message = (f"Voix · {count} clips sélectionnés" if count else
                       "Sans sélection, la correction porte sur tout le montage.")
        elif count > 1:
            message = f"{count} clips sélectionnés. Gardez-en un pour analyser l’image ou les silences."
        elif clip is None or media is None:
            message = "Choisissez un clip vidéo ou audio dans la timeline."
        elif not media.is_online:
            message = "Média hors ligne. Reliez le fichier depuis Médias."
        elif tool in (self.voice_section, self.silence_section) and not media.has_audio:
            message = "Ce clip est sans son. Choisissez un clip avec une piste audio."
        elif tool is self.autozoom_section and not (media.has_audio and media.has_video):
            message = "L’autozoom demande une vidéo avec du son."
        elif tool and tool not in (self.voice_section, self.silence_section) and (
            not media.has_video or media.is_image or clip.is_freeze_frame
        ):
            message = "Choisissez un plan vidéo pour utiliser cet outil."
        else:
            filename = media.filename
            if len(filename) > 31:
                filename = filename[:20] + "…" + filename[-9:]
            from cuvio.core.timecode import format_time

            message = f"{filename}   ·   {format_time(clip.duration_us)}"
        self.selection_label.setText(message)

    def _request_audio_enhancement(self) -> None:
        if self._project is None or not self._clip_id:
            return
        index = self._project.timeline.clip_index(self._clip_id)
        if index < 0:
            return
        clip = self._project.timeline.clips[index]
        self.audioEnhancementRequested.emit(
            clip.id,
            not clip.voice_enhancement_enabled,
        )

    def set_analysis_running(self) -> None:
        self._show_tool(self.silence_section)
        self._running = True
        self.clear_result()
        self.progress.setValue(0)
        self.progress.setVisible(True)
        self.cancel_button.setVisible(True)
        self.settings_group.setEnabled(False)
        self.scene_group.setEnabled(False)
        self.scene_results_group.setEnabled(False)
        self.autozoom_group.setEnabled(False)
        self.analyze_button.setEnabled(False)
        self.status_label.setText("Analyse audio locale en cours…")

    def set_progress(self, value: int) -> None:
        self.progress.setValue(max(0, min(100, int(value))))

    def set_analysis_result(self, result: SilenceAnalysisResult) -> None:
        self._running = False
        self.progress.setVisible(False)
        self.cancel_button.setVisible(False)
        self.settings_group.setEnabled(True)
        self.scene_group.setEnabled(not self._scene_running)
        self.scene_results_group.setEnabled(not self._scene_running)
        self.autozoom_group.setEnabled(not self._scene_running)
        self._face_tracking_toggled(self.autozoom_face_tracking.isChecked())
        if not self._result_matches(result):
            self.clear_result()
            self.status_label.setText(
                "L’analyse est terminée, mais le clip ou la sélection a changé. Relancez-la sur le clip voulu."
            )
            self._refresh_analyze_enabled()
            return
        self._result = result
        self.silence_results_group.setVisible(True)
        has_proposals = bool(result.proposals)
        for widget in (
            self.proposal_list,
            self.select_all_button,
            self.select_none_button,
            self.silence_action_label,
            self.silence_action,
            self.silence_speed_label,
            self.silence_speed,
            self.close_gaps,
            self.apply_button,
            self.silence_note,
        ):
            widget.setVisible(has_proposals)
        self._updating_list = True
        try:
            self.proposal_list.clear()
            for index, proposal in enumerate(result.proposals):
                item = QListWidgetItem(f"{index + 1:02d}. {proposal.label}")
                item.setData(Qt.ItemDataRole.UserRole, index)
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Checked)
                item.setForeground(QBrush(QColor("#eef4ff")))
                item.setBackground(
                    QBrush(QColor("#1e1732" if index % 2 else "#161028"))
                )
                item.setToolTip(
                    f"Niveau moyen : {proposal.average_db:.1f} dB\n"
                    "Cliquez pour placer la tête au début de cette zone."
                )
                self.proposal_list.addItem(item)
        finally:
            self._updating_list = False
        self.select_all_button.setEnabled(has_proposals)
        self.select_none_button.setEnabled(has_proposals)
        source = " • résultat en cache" if result.from_cache else ""
        if result.proposals:
            self.status_label.setText(
                f"Analyse terminée{source} • seuil utilisé : "
                f"{result.effective_threshold_db:.1f} dB"
            )
        else:
            self.status_label.setText(
                "Aucun silence assez long n’a été détecté avec ces réglages."
            )
        self._refresh_analyze_enabled()
        self._silence_action_changed()
        self._selection_updated()

    def set_analysis_error(self, message: str) -> None:
        self._running = False
        self.progress.setVisible(False)
        self.cancel_button.setVisible(False)
        self.settings_group.setEnabled(True)
        self.scene_group.setEnabled(not self._scene_running)
        self.scene_results_group.setEnabled(not self._scene_running)
        self.autozoom_group.setEnabled(not self._scene_running)
        self.status_label.setText(f"Analyse impossible : {message}")
        self._refresh_analyze_enabled()

    def set_analysis_cancelled(self) -> None:
        self._running = False
        self.progress.setVisible(False)
        self.cancel_button.setVisible(False)
        self.settings_group.setEnabled(True)
        self.scene_group.setEnabled(not self._scene_running)
        self.scene_results_group.setEnabled(not self._scene_running)
        self.autozoom_group.setEnabled(not self._scene_running)
        self.status_label.setText("Analyse annulée.")
        self._refresh_analyze_enabled()

    def clear_result(self) -> None:
        self._result = None
        self._updating_list = True
        try:
            self.proposal_list.clear()
        finally:
            self._updating_list = False
        self.summary_label.setText(
            "L’analyse affichera ici les passages proposés. Rien n’est modifié avant validation."
        )
        self.apply_button.setEnabled(False)
        self.select_all_button.setEnabled(False)
        self.select_none_button.setEnabled(False)
        self.silence_results_group.setVisible(False)
        self.previewRangesChanged.emit([])

    def set_scene_running(self) -> None:
        self._show_tool(self.scene_section)
        self._scene_running = True
        self.clear_scene_result()
        self.scene_progress.setValue(0)
        self.scene_progress.setVisible(True)
        self.scene_cancel_button.setVisible(True)
        self.scene_status.setText("Analyse visuelle locale en cours…")
        self.settings_group.setEnabled(False)
        self.autozoom_group.setEnabled(False)
        self.scene_sensitivity.setEnabled(False)
        self.scene_minimum.setEnabled(False)
        self.scene_analyze_button.setEnabled(False)
        self.scene_results_group.setEnabled(False)

    def set_scene_progress(self, value: int) -> None:
        self.scene_progress.setValue(max(0, min(100, int(value))))

    def set_scene_result(self, result: SceneDetectionResult) -> None:
        self._scene_running = False
        self.scene_progress.setVisible(False)
        self.scene_cancel_button.setVisible(False)
        self.settings_group.setEnabled(True)
        self.autozoom_group.setEnabled(True)
        self.scene_sensitivity.setEnabled(True)
        self.scene_minimum.setEnabled(True)
        self.scene_results_group.setEnabled(True)
        if not self._result_matches(result):
            self.clear_scene_result()
            self.scene_status.setText(
                "Détection terminée, mais le clip ou la sélection a changé. Relancez-la sur le clip voulu."
            )
            self._refresh_analyze_enabled()
            return
        self._scene_result = result
        self.scene_results_group.setVisible(True)
        has_cuts = bool(result.cuts)
        for widget in (
            self.scene_list,
            self.scene_all_button,
            self.scene_none_button,
            self.scene_apply_button,
            self.scene_note,
        ):
            widget.setVisible(has_cuts)
        self._scene_updating_list = True
        try:
            self.scene_list.clear()
            for index, cut in enumerate(result.cuts):
                item = QListWidgetItem(f"{index + 1:02d}. Coupe à {cut.label}")
                item.setData(Qt.ItemDataRole.UserRole, index)
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Checked)
                item.setToolTip("Cliquez pour placer la tête sur ce changement de plan.")
                self.scene_list.addItem(item)
        finally:
            self._scene_updating_list = False
        self.scene_all_button.setEnabled(has_cuts)
        self.scene_none_button.setEnabled(has_cuts)
        cache = " • résultat en cache" if result.from_cache else ""
        self.scene_status.setText(
            f"Détection terminée{cache} • {len(result.cuts)} plan(s) durable(s) détecté(s)."
            if has_cuts
            else "Aucun nouveau cadrage durable n’a été détecté avec cette sensibilité."
        )
        self._scene_selection_updated()
        self._refresh_analyze_enabled()

    def set_scene_error(self, message: str) -> None:
        self._scene_running = False
        self.scene_progress.setVisible(False)
        self.scene_cancel_button.setVisible(False)
        self.settings_group.setEnabled(True)
        self.autozoom_group.setEnabled(True)
        self.scene_sensitivity.setEnabled(True)
        self.scene_minimum.setEnabled(True)
        self.scene_results_group.setEnabled(True)
        self.scene_status.setText(f"Détection impossible : {message}")
        self._refresh_analyze_enabled()

    def set_scene_cancelled(self) -> None:
        self._scene_running = False
        self.scene_progress.setVisible(False)
        self.scene_cancel_button.setVisible(False)
        self.settings_group.setEnabled(True)
        self.autozoom_group.setEnabled(True)
        self.scene_sensitivity.setEnabled(True)
        self.scene_minimum.setEnabled(True)
        self.scene_results_group.setEnabled(True)
        self.scene_status.setText("Détection de scènes annulée.")
        self._refresh_analyze_enabled()

    def clear_scene_result(self) -> None:
        self._scene_result = None
        self._scene_updating_list = True
        try:
            self.scene_list.clear()
        finally:
            self._scene_updating_list = False
        self.scene_summary.setText(
            "Lancez une détection pour afficher les points de coupe."
        )
        self.scene_apply_button.setEnabled(False)
        self.scene_all_button.setEnabled(False)
        self.scene_none_button.setEnabled(False)
        self.scene_results_group.setVisible(False)
        self.scenePreviewPointsChanged.emit([])

    def set_autozoom_job_started(self, clip_id: str) -> None:
        if str(clip_id) == self._clip_id:
            self._show_tool(self.autozoom_section)
        self._autozoom_active_clip_id = str(clip_id)
        self._autozoom_progress_value = 0
        self._refresh_autozoom_ui()

    def set_autozoom_progress(self, clip_id: str, value: int) -> None:
        if str(clip_id) != self._autozoom_active_clip_id:
            return
        self._autozoom_progress_value = max(0, min(100, int(value)))
        self.autozoom_progress.setValue(self._autozoom_progress_value)

    def set_autozoom_queue(self, active_clip_id, queued_clip_ids) -> None:
        self._autozoom_active_clip_id = str(active_clip_id or "")
        self._autozoom_queued_clip_ids = tuple(str(item) for item in queued_clip_ids)
        self._refresh_autozoom_ui()

    def set_autozoom_queued(self, clip_id: str, position: int) -> None:
        self._autozoom_messages[str(clip_id)] = (
            f"Autozoom ajouté à la file • position {max(1, int(position))}."
        )
        self._refresh_autozoom_ui()

    def set_autozoom_result(self, clip_id: str, keyframes, _analysis) -> None:
        clip_id = str(clip_id)
        face = getattr(_analysis, "face_tracking", None)
        if keyframes and face is not None and face.has_face:
            cache = " • cache" if face.from_cache else ""
            multi = (
                f" • jusqu’à {face.maximum_faces} visages, sujet principal verrouillé"
                if getattr(face, "maximum_faces", 0) > 1
                else ""
            )
            message = (
                f"Autozoom prêt : {len(keyframes)} keyframe(s) utile(s) • visage "
                f"détecté sur {face.detected_frames}/{face.sampled_frames} images"
                f"{multi}{cache}."
            )
        elif keyframes:
            detail = getattr(face, "detail", "")
            message = (
                f"Autozoom centré prêt : {len(keyframes)} keyframe(s) utile(s). "
                f"{detail}"
            )
        else:
            message = "Aucune séquence parlée assez longue pour générer un autozoom."
        self._autozoom_messages[clip_id] = message
        self._refresh_autozoom_ui()

    def set_autozoom_error(self, clip_id: str, message: str) -> None:
        self._autozoom_messages[str(clip_id)] = f"Autozoom impossible : {message}"
        self._refresh_autozoom_ui()

    def set_autozoom_cancelled(self, clip_id: str) -> None:
        self._autozoom_messages[str(clip_id)] = "Autozoom annulé."
        self._refresh_autozoom_ui()

    def _request_analysis(self) -> None:
        if not self._clip_id:
            return
        self.analysisRequested.emit(
            self._clip_id,
            {
                "threshold_db": self.threshold.value(),
                "min_silence_ms": self.minimum.value(),
                "margin_before_ms": self.margin_before.value(),
                "margin_after_ms": self.margin_after.value(),
                "adaptive_threshold": self.adaptive.isChecked(),
            },
        )

    def _request_autozoom(self) -> None:
        if not self._clip_id:
            return
        self.autoZoomRequested.emit(
            self._clip_id,
            {
                "intensity_percent": self.autozoom_intensity.value(),
                "minimum_speech_ms": self.autozoom_minimum.value(),
                "transition_ms": self.autozoom_transition.value(),
                "face_tracking_enabled": self.autozoom_face_tracking.isChecked(),
                "replace_existing": self.autozoom_replace.isChecked(),
            },
        )

    def _request_scene_detection(self) -> None:
        if not self._clip_id:
            return
        self.sceneDetectionRequested.emit(
            self._clip_id,
            {
                "sensitivity_percent": self.scene_sensitivity.value(),
                "minimum_interval_ms": self.scene_minimum.value(),
            },
        )

    def _request_scene_apply(self) -> None:
        if self._scene_result is None:
            return
        selected = self._selected_scene_cuts()
        if selected:
            self.sceneApplyRequested.emit(self._scene_result, selected)

    def _request_apply(self) -> None:
        if self._result is None:
            return
        selected = self._selected_proposals()
        if selected:
            if self.silence_action.currentData() == "speed_up":
                self.speedUpRequested.emit(
                    self._result,
                    selected,
                    float(self.silence_speed.currentData()),
                )
            else:
                self.applyRequested.emit(
                    self._result,
                    selected,
                    self.close_gaps.isChecked(),
                )

    def _selected_proposals(self) -> list[SilenceProposal]:
        if self._result is None:
            return []
        selected: list[SilenceProposal] = []
        for row in range(self.proposal_list.count()):
            item = self.proposal_list.item(row)
            if item.checkState() != Qt.CheckState.Checked:
                continue
            index = int(item.data(Qt.ItemDataRole.UserRole))
            if 0 <= index < len(self._result.proposals):
                selected.append(self._result.proposals[index])
        return selected

    def _selected_scene_cuts(self) -> list[SceneCut]:
        if self._scene_result is None:
            return []
        selected: list[SceneCut] = []
        for row in range(self.scene_list.count()):
            item = self.scene_list.item(row)
            if item.checkState() != Qt.CheckState.Checked:
                continue
            index = int(item.data(Qt.ItemDataRole.UserRole))
            if 0 <= index < len(self._scene_result.cuts):
                selected.append(self._scene_result.cuts[index])
        return selected

    def _selection_updated(self, _item: QListWidgetItem | None = None) -> None:
        if self._updating_list:
            return
        selected = self._selected_proposals()
        total = sum(item.duration_us for item in selected)
        count = len(selected)
        self.apply_button.setEnabled(count > 0 and not self._running)
        if self._result is None:
            summary = "Aucune analyse disponible."
        elif self.silence_action.currentData() == "speed_up":
            factor = float(self.silence_speed.currentData())
            saved = total * (1.0 - 1.0 / factor)
            summary = (
                f"{count} passage(s) coché(s) • {total / 1_000_000:.2f} s "
                f"à ×{factor:g} • gain estimé {saved / 1_000_000:.2f} s"
            )
        else:
            summary = (
                f"{count} passage(s) coché(s) • {total / 1_000_000:.2f} s à retirer"
            )
        self.summary_label.setText(summary)
        if self._result is None:
            self.previewRangesChanged.emit([])
            return
        self.previewRangesChanged.emit(
            [
                (
                    self._result.clip_id,
                    self._result.timeline_start_us + item.start_us,
                    self._result.timeline_start_us + item.end_us,
                )
                for item in selected
            ]
        )

    def _silence_action_changed(self, _index: int | None = None) -> None:
        speed_up = self.silence_action.currentData() == "speed_up"
        has_proposals = self._result is not None and bool(self._result.proposals)
        self.silence_action_label.setVisible(has_proposals)
        self.silence_action.setVisible(has_proposals)
        self.silence_speed_label.setVisible(speed_up and has_proposals)
        self.silence_speed.setVisible(speed_up and has_proposals)
        self.close_gaps.setVisible(not speed_up and has_proposals)
        self.apply_button.setText(
            "Accélérer les silences cochés"
            if speed_up
            else "Appliquer les coupes cochées"
        )
        self._selection_updated()

    def _seek_to_item(self, item: QListWidgetItem) -> None:
        if self._result is None:
            return
        index = int(item.data(Qt.ItemDataRole.UserRole))
        if 0 <= index < len(self._result.proposals):
            self.seekRequested.emit(
                self._result.timeline_start_us + self._result.proposals[index].start_us
            )

    def _scene_selection_updated(self, _item: QListWidgetItem | None = None) -> None:
        if self._scene_updating_list:
            return
        selected = self._selected_scene_cuts()
        count = len(selected)
        self.scene_apply_button.setEnabled(count > 0 and not self._scene_running)
        self.scene_summary.setText(
            f"{count} point(s) de coupe coché(s)."
            if self._scene_result is not None
            else "Aucune détection disponible."
        )
        if self._scene_result is None:
            self.scenePreviewPointsChanged.emit([])
            return
        self.scenePreviewPointsChanged.emit(
            [
                (
                    self._scene_result.clip_id,
                    self._scene_result.timeline_start_us + item.time_us,
                )
                for item in selected
            ]
        )

    def _seek_to_scene_item(self, item: QListWidgetItem) -> None:
        if self._scene_result is None:
            return
        index = int(item.data(Qt.ItemDataRole.UserRole))
        if 0 <= index < len(self._scene_result.cuts):
            self.seekRequested.emit(
                self._scene_result.timeline_start_us
                + self._scene_result.cuts[index].time_us
            )

    def _check_all(self, checked: bool) -> None:
        self._updating_list = True
        try:
            state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
            for index in range(self.proposal_list.count()):
                self.proposal_list.item(index).setCheckState(state)
        finally:
            self._updating_list = False
        self._selection_updated()

    def _check_all_scenes(self, checked: bool) -> None:
        self._scene_updating_list = True
        try:
            state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
            for index in range(self.scene_list.count()):
                self.scene_list.item(index).setCheckState(state)
        finally:
            self._scene_updating_list = False
        self._scene_selection_updated()

    def _settings_changed(self, _value=None) -> None:
        if self._result is not None:
            self.clear_result()
            self.status_label.setText(
                "Réglages modifiés. Relancez l’analyse pour actualiser les propositions."
            )

    def _scene_settings_changed(self, _value=None) -> None:
        if self._scene_result is not None:
            self.clear_scene_result()
            self.scene_status.setText(
                "Réglages modifiés. Relancez la détection de scènes."
            )

    def _face_tracking_toggled(self, checked: bool) -> None:
        if not hasattr(self, "autozoom_replace"):
            return
        if checked:
            self.autozoom_replace.setChecked(True)
            self.autozoom_replace.setToolTip(
                "Le suivi du visage remplace l’animation existante afin de ne pas "
                "mélanger deux systèmes de position."
            )
        else:
            self.autozoom_replace.setToolTip(
                "Décochez pour conserver les keyframes déjà présentes."
            )
        self.autozoom_replace.setEnabled(
            not checked and not self._running and not self._scene_running
        )

    def _refresh_analyze_enabled(self) -> None:
        if self._project is None:
            self.analyze_button.setEnabled(False)
            self.autozoom_button.setEnabled(False)
            self.scene_analyze_button.setEnabled(False)
            self.audio_enhance_button.setEnabled(False)
            return
        index = self._project.timeline.clip_index(self._clip_id)
        clip = self._project.timeline.clips[index] if index >= 0 else None
        media = self._project.media.get(clip.media_id) if clip is not None else None
        self.analyze_button.setEnabled(
            bool(
                not self._running
                and not self._scene_running
                and not self._autozoom_active_clip_id
                and clip is not None
                and media is not None
                and media.has_audio
                and media.is_online
            )
        )
        self.scene_analyze_button.setEnabled(
            bool(
                not self._running
                and not self._scene_running
                and not self._autozoom_active_clip_id
                and clip is not None
                and media is not None
                and media.has_video
                and media.is_online
            )
        )
        audio_available = bool(
            clip is not None
            and media is not None
            and media.has_audio
            and media.is_online
        )
        self.audio_enhance_button.setEnabled(audio_available)
        if clip is not None and clip.voice_enhancement_enabled:
            self.audio_enhance_button.setText(
                "✓ Audio amélioré — cliquer pour désactiver"
            )
        else:
            self.audio_enhance_button.setText("Améliorer l’audio")
        self._refresh_autozoom_ui()
        self._refresh_stabilization_ui()
        self._refresh_faces_ui()
        self._refresh_cutout_ui()

    def _refresh_autozoom_ui(self) -> None:
        active = self._autozoom_active_clip_id
        queued = self._autozoom_queued_clip_ids
        self.autozoom_progress.setVisible(bool(active))
        self.autozoom_cancel_button.setVisible(bool(active))
        self.autozoom_progress.setValue(self._autozoom_progress_value)
        if active:
            active_name = self._clip_name(active)
            waiting = f" • {len(queued)} en attente" if queued else ""
            self.autozoom_queue_status.setText(
                f"En cours : {active_name}{waiting}. Les autres clips peuvent être ajoutés."
            )
        else:
            self.autozoom_queue_status.setText("File d’attente vide.")

        index = self._project.timeline.clip_index(self._clip_id) if self._project else -1
        clip = self._project.timeline.clips[index] if self._project and index >= 0 else None
        media = self._project.media.get(clip.media_id) if self._project and clip else None
        available = bool(
            not self._running
            and not self._scene_running
            and clip is not None
            and media is not None
            and media.has_audio
            and media.has_video
            and media.is_online
        )
        self.analyze_button.setEnabled(
            bool(
                not active
                and not self._running
                and not self._scene_running
                and clip is not None
                and media is not None
                and media.has_audio
                and media.is_online
            )
        )
        self.scene_analyze_button.setEnabled(
            bool(
                not active
                and not self._running
                and not self._scene_running
                and clip is not None
                and media is not None
                and media.has_video
                and media.is_online
            )
        )
        if self._clip_id == active:
            self.autozoom_button.setText("Analyse en cours…")
            available = False
            selected_status = (
                f"Analyse locale en cours • {self._autozoom_progress_value} %."
            )
        elif self._clip_id in queued:
            position = queued.index(self._clip_id) + 1
            self.autozoom_button.setText(f"En attente • position {position}")
            available = False
            selected_status = f"Ce clip est en attente • position {position}."
        else:
            self.autozoom_button.setText("Ajouter l’autozoom à la file")
            selected_status = self._autozoom_messages.get(
                self._clip_id,
                "La parole règle le rythme du zoom ; le visage principal est "
                "verrouillé et stabilisé localement.",
            )
        self.autozoom_button.setEnabled(available)
        self.autozoom_status.setText(selected_status)
        self.scene_results_group.setEnabled(
            not active and not self._running and not self._scene_running
        )
        self._face_tracking_toggled(self.autozoom_face_tracking.isChecked())

    def _clip_name(self, clip_id: str) -> str:
        if self._project is None:
            return clip_id
        index = self._project.timeline.clip_index(clip_id)
        if index < 0:
            return clip_id
        clip = self._project.timeline.clips[index]
        media = self._project.media.get(clip.media_id)
        return media.filename if media is not None else clip_id
