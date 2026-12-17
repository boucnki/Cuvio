"""Gallery of the 17 subtitle styles (V0.4.8.3) + word effects (V0.4.8.4).

Thumbnails are rendered by the real title engine (DirectWrite on Windows) and
kept in the shared texture cache, so they look exactly like the result and
are instant after the first launch.  One click applies the style to the whole
subtitle track as a single undoable change.
"""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QColorDialog, QComboBox, QGridLayout, QHBoxLayout, QLabel,
    QPushButton, QSizePolicy, QSpinBox, QToolButton, QVBoxLayout, QWidget, QScrollArea, QFrame, QMenu,
)

from cuvio.core.models import Project, ProjectSettings, TitleClip
from cuvio.core.subtitle_styles import (
    SUBTITLE_STYLES,
    style_matches_definition,
    subtitle_style_definition,
)

_THUMB = QSize(156, 70)

# Word-by-word effects (V0.4.8.4): label, colour parameter edited, its label.
WORD_EFFECT_CHOICES: tuple[tuple[str, str, str, str], ...] = (
    ("none", "Aucune — phrase entière", "", ""),
    ("highlight", "Surlignage du mot prononcé", "accent_rgba", "Couleur du mot"),
    ("karaoke", "Karaoké (pastille)", "highlight_rgba", "Couleur de la pastille"),
    ("emphasis", "Mot clé (Emphasis)", "accent_rgba", "Couleur du mot clé"),
    ("typewriter", "Machine à écrire", "", ""),
    ("reveal", "Mots qui apparaissent", "", ""),
    ("pending", "Mots à venir grisés", "pending_text_rgba", "Couleur des mots à venir"),
)
_EFFECT_DEFAULT_COLORS = {
    "accent_rgba": (0.973, 0.910, 0.0, 1.0),
    "highlight_rgba": (0.0, 0.282, 0.784, 1.0),
    "pending_text_rgba": (0.6, 0.6, 0.6, 1.0),
}

# Styles whose look only exists word by word (V0.4.9.6): their thumbnail is
# the last state of a short sample caption, rendered by the layout engine.
_LAYOUT_PREVIEW_STYLES = {
    "hormozi", "bubble", "highlighter", "stack", "word_boxes", "underline",
    "neon", "documentary", "gradient_karaoke", "retro_3d",
}


def _layout_preview(style_id: str):
    if style_id not in _LAYOUT_PREVIEW_STYLES:
        return None
    from cuvio.core.models import Project, SubtitleCue, SubtitleWord
    from cuvio.engines.subtitle_render import subtitle_cue_layers

    definition = subtitle_style_definition(style_id)
    project = Project()
    project.settings.width, project.settings.height = 1920, 1080
    for key, value in definition.track_values().items():
        setattr(project.subtitle_track, key, value)
    project.subtitle_track.entry_animation = "none"
    project.subtitle_track.exit_animation = "none"
    project.subtitle_track.burn_in = True
    project.subtitle_track.clamp()
    words = ["Mes", "*sous-titres*", "ici"] if style_id != "stack" else ["Mes", "sous-titres"]
    project.subtitles = [SubtitleCue(
        0, 2_000_000, " ".join(words),
        words=[SubtitleWord(w.strip("*"), i * 300_000, (i + 1) * 300_000)
               for i, w in enumerate(words)],
    )]
    layers = subtitle_cue_layers(project, project.subtitles[0])
    if not layers:
        return None
    layer = layers[-1]
    layer.id = f"subtitle-style-preview:{style_id}"
    layer.position_y = 0.0
    return layer


def _thumbnail(style_id: str, size: QSize = _THUMB) -> QPixmap:
    definition = subtitle_style_definition(style_id)
    pixmap = QPixmap(size)
    pixmap.fill(QColor("#7d8590"))
    try:
        from cuvio.services.title_texture_cache import shared_title_texture_cache

        title = _layout_preview(style_id)
        if title is None:
            style = definition.title_style()
            style.font_size_px = max(8.0, style.font_size_px)
            title = TitleClip(
                id=f"subtitle-style-preview:{style_id}",
                text="Sous-titres\n" + definition.label,
                duration_us=1_000_000,
                style=style,
            )
        descriptor = shared_title_texture_cache().descriptor(
            title, ProjectSettings(width=1920, height=1080)
        )
        image = QImage(str(descriptor.path))
        if image.isNull():
            raise OSError("texture")
        cell = image.copy(0, 0, descriptor.width, descriptor.height)
        # The texture keeps the full layout width: crop to the visible text.
        bounds = _alpha_bounds(cell)
        if bounds is not None:
            cell = cell.copy(bounds)
        target = cell.size().scaled(
            size.width() - 8, size.height() - 8, Qt.AspectRatioMode.KeepAspectRatio
        )
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.drawImage(
            (size.width() - target.width()) // 2,
            (size.height() - target.height()) // 2,
            cell.scaled(
                target,
                Qt.AspectRatioMode.IgnoreAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            ),
        )
        painter.end()
    except Exception:  # noqa: BLE001 - a missing thumbnail must not break the UI
        painter = QPainter(pixmap)
        painter.setPen(QColor("white"))
        painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, definition.label)
        painter.end()
    return pixmap


def _alpha_bounds(image: QImage):
    from PySide6.QtCore import QRect

    try:
        import numpy as np

        converted = image.convertToFormat(QImage.Format.Format_ARGB32)
        width, height = converted.width(), converted.height()
        data = np.frombuffer(converted.constBits(), np.uint8).reshape(
            height, converted.bytesPerLine()
        )[:, : width * 4].reshape(height, width, 4)
        ys, xs = np.nonzero(data[:, :, 3] > 8)
        if not len(xs):
            return None
        pad = 6
        left, top = max(0, int(xs.min()) - pad), max(0, int(ys.min()) - pad)
        right = min(width - 1, int(xs.max()) + pad)
        bottom = min(height - 1, int(ys.max()) + pad)
        return QRect(left, top, right - left + 1, bottom - top + 1)
    except Exception:  # noqa: BLE001
        return None


class SubtitleStyleGallery(QWidget):
    """Grid of style buttons + text size; emits track setting changes."""

    trackChangeRequested = Signal(object)

    def __init__(
        self,
        columns: int = 3,
        thumbnail_width: int = 156,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._thumb = QSize(int(thumbnail_width), round(int(thumbnail_width) * 0.45))
        self._project: Project | None = None
        self._updating = False
        self._thumbnails_loaded = False
        self._buttons: dict[str, QToolButton] = {}
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)

        layout = QVBoxLayout(self)
        layout.setSizeConstraint(QVBoxLayout.SizeConstraint.SetMinimumSize)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        header = QHBoxLayout()
        self.title_label = QLabel("Style des sous-titres")
        self.title_label.setStyleSheet("font-weight:700;")
        self.state_label = QLabel("")
        self.state_label.setStyleSheet("color:#8796ad;font-size:10px;")
        header.addWidget(self.title_label)
        header.addStretch(1)
        header.addWidget(self.state_label)
        layout.addLayout(header)

        grid = QGridLayout()
        grid.setHorizontalSpacing(4)
        grid.setVerticalSpacing(6)
        for index, definition in enumerate(SUBTITLE_STYLES):
            button = QToolButton()
            button.setCheckable(True)
            button.setText(definition.label.replace("&", "&&"))
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            button.setIconSize(self._thumb)
            button.setMinimumWidth(self._thumb.width() + 8)
            button.setFixedHeight(self._thumb.height() + 30)
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            tooltip = definition.description
            if definition.animation:
                tooltip += f"\nAnimation : {definition.animation}"
            button.setToolTip(tooltip)
            button.setStyleSheet(
                "QToolButton { border:1px solid #2f3b4e; border-radius:6px;"
                "padding:3px; background:#141b26; color:#d5deec; }"
                "QToolButton:checked { border:2px solid #69a7ff; background:#1f3150;"
                "color:white; font-weight:700; }"
            )
            button.clicked.connect(
                lambda _checked=False, style_id=definition.style_id: self._apply(style_id)
            )
            self._group.addButton(button)
            self._buttons[definition.style_id] = button
            grid.addWidget(button, index // columns, index % columns)
        # 29 styles (V0.4.9.6): only the thumbnails scroll, vertically, so the
        # window keeps its height and every setting stays visible.
        grid_host = QWidget()
        grid_host.setLayout(grid)
        grid.setContentsMargins(0, 0, 0, 0)
        self.style_scroll = QScrollArea()
        self.style_scroll.setWidget(grid_host)
        self.style_scroll.setWidgetResizable(True)
        self.style_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.style_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.style_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._narrow = columns < 4
        rows = (len(SUBTITLE_STYLES) + columns - 1) // columns
        row_height = self._thumb.height() + 30 + 6
        if self._narrow:
            self.style_scroll.setFixedHeight(min(rows, 4) * row_height + 4)
        else:
            # V0.13.4 : onglet « Style » de la fenêtre Sous-titres, la galerie
            # prend toute la hauteur disponible.
            self.style_scroll.setMinimumHeight(min(rows, 2) * row_height + 4)
            self.style_scroll.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._build_controls()
        if self._narrow:
            layout.addWidget(self.style_scroll)
            self._arrange_narrow(layout)
        else:
            layout.addWidget(self.style_scroll, 1)
            self._arrange_window(layout)
        self._connect_controls()

    # -- réglages (V0.13.4 : créés une fois, rangés selon la place) ---------

    def _build_controls(self) -> None:
        # « Mes styles » (V0.4.9.11): the current look saved under a name,
        # reusable in every project.
        self.user_style_label = QLabel("Mes styles")
        self.user_style_combo = QComboBox()
        self.user_style_combo.setToolTip("Appliquer un style que tu as enregistré")
        self.user_style_combo.setMinimumWidth(90)
        self.user_style_save_button = QPushButton("Enregistrer…")
        self.user_style_save_button.setToolTip(
            "Enregistrer le style actuel (couleurs, options, animations, position)\n"
            "pour le réutiliser dans tous les projets"
        )
        self.user_style_delete_button = QPushButton("Suppr.")
        self.user_style_delete_button.setToolTip("Supprimer le style choisi de « Mes styles »")
        self._refresh_user_styles()

        self.size_input = QSpinBox()
        self.size_input.setRange(40, 250)
        self.size_input.setSingleStep(5)
        self.size_input.setSuffix(" %")
        self.size_input.setValue(100)
        self.size_input.setKeyboardTracking(False)
        self.size_input.setToolTip("Taille du texte. 100 % = taille prévue par le style")

        self.effect_combo = QComboBox()
        for effect_id, label, _parameter, _color_label in WORD_EFFECT_CHOICES:
            self.effect_combo.addItem(label, effect_id)
        self.effect_combo.setToolTip(
            "Animation mot à mot. Utilise le minutage de chaque mot mesuré par la "
            "transcription.\nMot clé : le mot le plus fort (hors petits mots), ou ceux "
            "écrits entre *étoiles*."
        )
        # V0.4.9.9: one menu with every colour of the current style (text,
        # mot clé, palette of Bubble, band of Surligneur, boxes, gradient…).
        self.color_button = QPushButton("Toutes les couleurs" if not self._narrow else "Couleurs")
        self.color_menu = QMenu(self.color_button)
        self.color_menu.aboutToShow.connect(self._fill_color_menu)
        self.color_button.setMenu(self.color_menu)

        # V0.13.4 : couleur du texte et contour (couleur + épaisseur) en direct,
        # même pour un style qui n'a pas de contour.
        # V0.13.5 : vrais boutons avec texte (une pastille seule passait
        # inaperçue).
        self.text_color_button = QToolButton()
        self.text_color_button.setText("Couleur…")
        self.text_color_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.text_color_button.setToolTip("Couleur du texte")
        self.text_color_button.clicked.connect(self._pick_text_color)
        self.outline_color_button = QToolButton()
        self.outline_color_button.setText("Couleur…")
        self.outline_color_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.outline_color_button.setToolTip(
            "Couleur du contour des lettres (un contour de 4 px est ajouté si le style "
            "n’en a pas)")
        self.outline_color_button.clicked.connect(self._pick_outline_color)
        self.outline_width_input = QSpinBox()
        self.outline_width_input.setRange(0, 24)
        self.outline_width_input.setSuffix(" px")
        self.outline_width_input.setSpecialValueText("Aucun")
        self.outline_width_input.setKeyboardTracking(False)
        self.outline_width_input.setToolTip(
            "Épaisseur du contour (pour une vidéo 1080p ; suit la résolution du projet)")

        # Word layout (V0.4.9.4): keyword size, fades, sweep, Title Case.
        self.keyword_size_input = QSpinBox()
        self.keyword_size_input.setRange(100, 250)
        self.keyword_size_input.setSingleStep(10)
        self.keyword_size_input.setSuffix(" %")
        self.keyword_size_input.setValue(100)
        self.keyword_size_input.setKeyboardTracking(False)
        self.keyword_size_input.setToolTip(
            "Taille du mot clé par rapport au texte (100 % = même taille).\n"
            "Mot clé : le plus fort de la phrase, ou ceux écrits entre *étoiles*."
        )
        self.grow_checkbox = QCheckBox("Grossit")
        self.grow_checkbox.setToolTip(
            "Le mot clé garde la taille normale, puis grossit (avec un petit rebond)\n"
            "au moment où il est prononcé. Décoché : il est gros dès l’apparition."
        )
        self.sweep_checkbox = QCheckBox("Balayage")
        self.sweep_checkbox.setToolTip(
            "Mot clé (Emphasis) : la couleur balaie le mot de gauche à droite"
        )
        self.fade_checkbox = QCheckBox("Fondu")
        self.fade_checkbox.setToolTip(
            "Chaque mot passe en fondu à son nouvel aspect (≈ 0,15 s)\n"
            "au lieu de changer d’un coup : surlignage, mots à venir, apparition…"
        )
        self.ghost_checkbox = QCheckBox("Fantôme")
        self.ghost_checkbox.setToolTip(
            "Mots à venir (Podcast) : le mot clé reste gris translucide\n"
            "au lieu de passer en couleur. Exclusif avec Balayage."
        )
        self.title_case_checkbox = QCheckBox("Majuscule À Chaque Mot")
        self.title_case_checkbox.setToolTip("Met une majuscule au début de chaque mot")

        # Motion of the whole caption (V0.4.9.0).
        from cuvio.core.models.subtitle import (
            SUBTITLE_ENTRY_ANIMATIONS, SUBTITLE_EXIT_ANIMATIONS,
        )
        from cuvio.core.title_animation_catalog import title_animation_definition

        def motion_combo(ids) -> QComboBox:
            combo = QComboBox()
            for effect_id in ids:
                definition = title_animation_definition(effect_id)
                combo.addItem(
                    "Aucune" if definition is None else definition.label, effect_id
                )
                if definition is not None:
                    combo.setItemData(
                        combo.count() - 1, definition.description, Qt.ItemDataRole.ToolTipRole
                    )
            return combo

        self.entry_combo = motion_combo(SUBTITLE_ENTRY_ANIMATIONS)
        self.exit_combo = motion_combo(SUBTITLE_EXIT_ANIMATIONS)
        self.speed_input = QSpinBox()
        self.speed_input.setRange(25, 400)
        self.speed_input.setSingleStep(10)
        self.speed_input.setSuffix(" %")
        self.speed_input.setValue(100)
        self.speed_input.setKeyboardTracking(False)
        self.speed_input.setToolTip("100 % = durée prévue ; 200 % = deux fois plus rapide")
        # Quick vertical placement (V0.4.9.1); fine placement stays a drag in
        # the player.
        self.position_buttons: dict[float, QToolButton] = {}
        for label, percent in (("Haut", 15.0), ("Centre", 50.0), ("Bas", 80.0)):
            button = QToolButton()
            button.setText(label)
            button.setToolTip(f"Placer les sous-titres à {percent:.0f} % de la hauteur")
            button.clicked.connect(
                lambda _checked=False, value=percent: self._motion_changed(
                    "position_y_percent", value
                )
            )
            self.position_buttons[percent] = button
        for combo in (self.effect_combo, self.entry_combo, self.exit_combo):
            # Long labels must not widen the narrow inspector.
            combo.setSizeAdjustPolicy(
                QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
            )
            combo.setMinimumContentsLength(8)

    @staticmethod
    def _row(*items, stretch_last: bool = True) -> QHBoxLayout:
        row = QHBoxLayout()
        for item in items:
            if item is None:
                row.addStretch(1)
            elif isinstance(item, int):
                row.addSpacing(item)
            elif isinstance(item, str):
                row.addWidget(QLabel(item))
            elif isinstance(item, tuple):
                row.addWidget(item[0], item[1])
            else:
                row.addWidget(item)
        return row

    def _arrange_narrow(self, layout: QVBoxLayout) -> None:
        """Inspecteur du clip (colonne étroite) : une idée par ligne."""

        layout.addLayout(self._row("Mes styles", (self.user_style_combo, 1)))
        layout.addLayout(self._row(None, self.user_style_save_button,
                                   self.user_style_delete_button))
        layout.addLayout(self._row("Taille du texte", self.size_input, 10))
        layout.addLayout(self._row("Mot à mot", (self.effect_combo, 1), self.color_button))
        for button in (self.text_color_button, self.outline_color_button):
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
            button.setText("")
        layout.addLayout(self._row("Texte", self.text_color_button, 10, "Contour",
                                   self.outline_color_button, self.outline_width_input, None))
        layout.addLayout(self._row("Mot clé", self.keyword_size_input, self.grow_checkbox, None))
        layout.addLayout(self._row(self.sweep_checkbox, self.fade_checkbox,
                                   self.ghost_checkbox, None))
        layout.addLayout(self._row(self.title_case_checkbox, None))
        layout.addLayout(self._row("Entrée", (self.entry_combo, 1)))
        layout.addLayout(self._row("Sortie", (self.exit_combo, 1)))
        layout.addLayout(self._row("Vitesse", self.speed_input))
        layout.addLayout(self._row("Position", *self.position_buttons.values()))

    def _arrange_window(self, layout: QVBoxLayout) -> None:
        """Onglet « Style » (V0.13.4) : l'essentiel sur une ligne, le reste replié."""

        self.title_label.setText("Choisis un style")
        layout.addLayout(self._row(
            "Taille", self.size_input, 14,
            "Texte", self.text_color_button, 14,
            "Contour", self.outline_color_button, "Épaisseur", self.outline_width_input, 14,
            "Animation", (self.effect_combo, 1), 14,
            *self.position_buttons.values(),
        ))
        self.more_button = QToolButton()
        self.more_button.setText("▸ Plus de réglages")
        self.more_button.setCheckable(True)
        self.more_button.setStyleSheet("QToolButton { border:none; color:#9fb3d1; }")
        self.more_panel = QWidget()
        more = QVBoxLayout(self.more_panel)
        more.setContentsMargins(14, 0, 0, 0)
        more.addLayout(self._row(
            "Mot clé", self.keyword_size_input, self.grow_checkbox, self.sweep_checkbox,
            self.fade_checkbox, self.ghost_checkbox, self.title_case_checkbox, None))
        more.addLayout(self._row(
            "Entrée", (self.entry_combo, 1), 10, "Sortie", (self.exit_combo, 1), 10,
            "Vitesse", self.speed_input))
        self.user_style_combo.setMinimumWidth(130)
        more.addLayout(self._row(
            self.color_button, 14, "Mes styles", self.user_style_combo,
            self.user_style_save_button, self.user_style_delete_button, None))
        self.more_panel.setVisible(False)
        self.more_button.toggled.connect(self._toggle_more)
        layout.addWidget(self.more_button)
        layout.addWidget(self.more_panel)

    def _toggle_more(self, shown: bool) -> None:
        self.more_panel.setVisible(bool(shown))
        self.more_button.setText(("▾ " if shown else "▸ ") + "Plus de réglages")

    def _connect_controls(self) -> None:
        self.user_style_combo.activated.connect(self._apply_user_style)
        self.user_style_save_button.clicked.connect(self._save_user_style)
        self.user_style_delete_button.clicked.connect(self._delete_user_style)
        self.size_input.valueChanged.connect(self._size_changed)
        self.effect_combo.currentIndexChanged.connect(self._effect_changed)
        self.outline_width_input.valueChanged.connect(self._outline_width_changed)
        self.keyword_size_input.valueChanged.connect(
            lambda value: self._parameters_changed({"keyword_scale": round(value / 100.0, 2)})
        )
        self.grow_checkbox.toggled.connect(self._grow_toggled)
        self.sweep_checkbox.toggled.connect(
            lambda on: self._parameters_changed(
                {"keyword_sweep_ms": 350 if on else 0}
                | ({"keyword_ghost": False} if on else {})
            )
        )
        self.ghost_checkbox.toggled.connect(
            lambda on: self._parameters_changed(
                {"keyword_ghost": bool(on)} | ({"keyword_sweep_ms": 0} if on else {})
            )
        )
        self.fade_checkbox.toggled.connect(
            lambda on: self._parameters_changed({"word_fade_ms": 150 if on else 0})
        )
        self.title_case_checkbox.toggled.connect(
            lambda on: self._parameters_changed({"title_case": bool(on)})
        )
        self.entry_combo.currentIndexChanged.connect(
            lambda _i: self._motion_changed("entry_animation", self.entry_combo.currentData())
        )
        self.exit_combo.currentIndexChanged.connect(
            lambda _i: self._motion_changed("exit_animation", self.exit_combo.currentData())
        )
        self.speed_input.valueChanged.connect(
            lambda value: self._motion_changed("animation_speed_percent", int(value))
        )

    # -- couleur du texte et contour (V0.13.4) ---------------------------

    @staticmethod
    def _swatch(button: QToolButton, color: QColor, empty: bool = False) -> None:
        pixmap = QPixmap(28, 16)
        pixmap.fill(QColor(0, 0, 0, 0))
        painter = QPainter(pixmap)
        painter.setPen(QColor("#5b6b82"))
        if empty:
            painter.setBrush(QColor(0, 0, 0, 0))
            painter.drawRect(0, 0, 27, 15)
            painter.setPen(QColor("#d05050"))
            painter.drawLine(1, 14, 26, 1)
        else:
            painter.setBrush(color)
            painter.drawRect(0, 0, 27, 15)
        painter.end()
        button.setIcon(QIcon(pixmap))
        button.setIconSize(QSize(28, 16))

    def _refresh_text_outline(self) -> None:
        if self._project is None:
            return
        style = self._project.subtitle_track.style
        self._swatch(self.text_color_button, QColor.fromRgbF(*style.fill_rgba))
        has_outline = style.outline_width_px > 0 and style.outline_rgba[3] > 0
        self._swatch(self.outline_color_button, QColor.fromRgbF(*style.outline_rgba),
                     empty=not has_outline)
        self.outline_width_input.setValue(round(style.outline_width_px) if has_outline else 0)

    @staticmethod
    def _rgba(color: QColor) -> list[float]:
        return [round(color.redF(), 4), round(color.greenF(), 4),
                round(color.blueF(), 4), round(color.alphaF(), 4)]

    def _pick_text_color(self) -> None:
        if self._project is None:
            return
        color = QColorDialog.getColor(
            QColor.fromRgbF(*self._project.subtitle_track.style.fill_rgba), self,
            "Couleur du texte", QColorDialog.ColorDialogOption.ShowAlphaChannel)
        if color.isValid():
            self.trackChangeRequested.emit({"style": {"fill_rgba": self._rgba(color)}})

    def _pick_outline_color(self) -> None:
        if self._project is None:
            return
        style = self._project.subtitle_track.style
        start = QColor.fromRgbF(*style.outline_rgba)
        if style.outline_rgba[3] <= 0:
            start = QColor("black")
        color = QColorDialog.getColor(
            start, self, "Couleur du contour", QColorDialog.ColorDialogOption.ShowAlphaChannel)
        if not color.isValid():
            return
        values = {"outline_rgba": self._rgba(color)}
        if style.outline_width_px <= 0:
            values["outline_width_px"] = 4.0   # un contour visible tout de suite
        self.trackChangeRequested.emit({"style": values})

    def _outline_width_changed(self, width: int) -> None:
        if self._updating or self._project is None:
            return
        style = self._project.subtitle_track.style
        values: dict = {"outline_width_px": float(width)}
        if width > 0 and style.outline_rgba[3] <= 0:
            values["outline_rgba"] = [0.0, 0.0, 0.0, 1.0]
        self.trackChangeRequested.emit({"style": values})

    # -- thumbnails are rendered lazily the first time the gallery is shown --

    def showEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().showEvent(event)
        if not self._thumbnails_loaded:
            self._thumbnails_loaded = True
            QTimer.singleShot(0, self._load_thumbnails)

    def _load_thumbnails(self) -> None:
        # V1.5.0 : une vignette par tour de boucle (toutes d'un coup : 0,5 s de gel).
        self._thumbnail_queue = list(self._buttons.items())
        self._load_next_thumbnail()

    def _load_next_thumbnail(self) -> None:
        queue = getattr(self, "_thumbnail_queue", [])
        if not queue:
            return
        style_id, button = queue.pop(0)
        try:
            button.setIcon(QIcon(_thumbnail(style_id, self._thumb)))
        except RuntimeError:  # fenêtre fermée
            return
        if queue:
            QTimer.singleShot(0, self._load_next_thumbnail)

    # -- state --------------------------------------------------------------

    def set_project(self, project: Project | None) -> None:
        self._project = project
        self._updating = True
        try:
            if project is None:
                self.setEnabled(False)
                return
            track = project.subtitle_track
            self.setEnabled(not track.locked)
            button = self._buttons.get(track.style_id)
            if button is not None:
                button.setChecked(True)
            definition = subtitle_style_definition(track.style_id)
            reference = max(1.0, float(definition.style.get("font_size_px", 60)))
            self.size_input.setValue(round(track.style.font_size_px / reference * 100))
            self.effect_combo.setCurrentIndex(
                max(0, self.effect_combo.findData(track.word_effect))
            )
            self.entry_combo.setCurrentIndex(
                max(0, self.entry_combo.findData(track.entry_animation))
            )
            self.exit_combo.setCurrentIndex(
                max(0, self.exit_combo.findData(track.exit_animation))
            )
            self.speed_input.setValue(int(track.animation_speed_percent))
            from cuvio.engines.subtitle_render import layout_parameters

            params = layout_parameters(track)
            self.keyword_size_input.setValue(round(params["keyword_scale"] * 100))
            self.grow_checkbox.setChecked(params["keyword_grow_ms"] > 0)
            self.sweep_checkbox.setChecked(params["keyword_sweep_ms"] > 0)
            self.ghost_checkbox.setChecked(params["keyword_ghost"])
            self.fade_checkbox.setChecked(params["word_fade_ms"] > 0)
            self.title_case_checkbox.setChecked(params["title_case"])
            self._refresh_color_button()
            self._refresh_text_outline()
            from cuvio.engines.subtitle_render import (
                FALLBACK_SUBTITLE_FONT, subtitle_font_available,
            )

            if not subtitle_font_available(track.style.font_family):
                self.state_label.setText(
                    f"Police « {track.style.font_family} » absente de ce PC : "
                    f"remplacée par {FALLBACK_SUBTITLE_FONT}"
                )
                self.state_label.setStyleSheet("color:#f5c76b;font-size:10px;")
            elif not track.burn_in:
                self.state_label.setText("Choisir un style active l’affichage")
            elif style_matches_definition(track.style_id, track.style):
                self.state_label.setText("")
            else:
                self.state_label.setText("Style personnalisé")
            if subtitle_font_available(track.style.font_family):
                self.state_label.setStyleSheet("color:#8796ad;font-size:10px;")
        finally:
            self._updating = False

    def _apply(self, style_id: str) -> None:
        if self._updating:
            return
        definition = subtitle_style_definition(style_id)
        values = definition.track_values()
        # Picking a look means wanting to see it.
        values["burn_in"] = True
        self.trackChangeRequested.emit(values)

    def _effect_parameter(self) -> tuple[str, str]:
        effect = self.effect_combo.currentData()
        for effect_id, _label, parameter, color_label in WORD_EFFECT_CHOICES:
            if effect_id == effect:
                return parameter, color_label
        return "", ""

    def _current_color(self, parameter: str) -> QColor:
        values = None
        if self._project is not None:
            values = self._project.subtitle_track.style_parameters.get(parameter)
        if not (isinstance(values, (list, tuple)) and len(values) == 4):
            values = _EFFECT_DEFAULT_COLORS.get(parameter, (1.0, 1.0, 1.0, 1.0))
        return QColor.fromRgbF(*[max(0.0, min(1.0, float(v))) for v in values])

    def _refresh_color_button(self) -> None:
        self.color_button.setEnabled(self._project is not None)
        self.color_button.setText("Couleurs" if self._narrow else "Toutes les couleurs")
        self.color_button.setToolTip(
            "Couleurs du style : texte, mot clé, couleurs des mots, surligneur, "
            "boîtes, dégradé, contour, lueur…"
        )
        self.color_button.setStyleSheet("")

    def _color_roles(self) -> list[tuple[str, str, object]]:
        """(label, target, key) of every colour the current style uses.

        target: "style" (TitleStyle field), "param" (style_parameters key)
        or "palette" (index in word_palette).
        """

        if self._project is None:
            return []
        from cuvio.engines.subtitle_render import layout_parameters

        track = self._project.subtitle_track
        style = track.style
        params = layout_parameters(track)
        effect = track.word_effect
        roles: list[tuple[str, str, object]] = [("Texte", "style", "fill_rgba")]
        shape = params["word_shape"]
        if shape == "underline":
            roles.append(("Trait de soulignement", "param", "accent_rgba"))
        elif (effect in {"highlight", "emphasis"} or params["keyword_color"]
              or params["keyword_sweep_ms"] > 0):
            roles.append(("Mot clé / mot prononcé", "param", "accent_rgba"))
        if effect == "karaoke":
            roles.append(("Pastille", "param", "highlight_rgba"))
        if shape == "boxes":
            roles.append(("Boîte du mot prononcé", "param", "highlight_rgba"))
            roles.append(("Boîtes", "param", "box_rgba"))
            roles.append(("Texte du mot prononcé", "param", "accent_rgba"))
        if shape == "marker":
            roles.append(("Bande du surligneur", "param", "marker_rgba"))
            roles.append(("Texte surligné", "param", "marker_text_rgba"))
        if effect == "pending" or params["keyword_ghost"] or params["gradient_sweep"]:
            roles.append(("Mots à venir / fantôme", "param", "pending_text_rgba"))
        if params["gradient_sweep"]:
            roles.append(("Dégradé : début", "param", "gradient_from_rgba"))
            roles.append(("Dégradé : fin", "param", "gradient_to_rgba"))
        for index, _color in enumerate(params["word_palette"]):
            roles.append((f"Couleur du mot {index + 1}", "palette", index))
        # V0.13.5 : toujours proposé, même pour un style sans contour.
        roles.append(("Contour", "style", "outline_rgba"))
        if style.secondary_outline_width_px > 0:
            roles.append(("Second contour", "style", "secondary_outline_rgba"))
        if style.extrusion_depth_px > 0:
            roles.append(("Relief", "style", "extrusion_rgba"))
        if style.glow_radius_px > 0:
            roles.append(("Lueur", "style", "glow_rgba"))
        if style.background_rgba[3] > 0:
            roles.append(("Fond", "style", "background_rgba"))
        if style.shadow_rgba[3] > 0:
            roles.append(("Ombre", "style", "shadow_rgba"))
        return roles

    def _role_color(self, target: str, key) -> QColor:
        track = self._project.subtitle_track
        values = None
        if target == "style":
            values = getattr(track.style, str(key), None)
        elif target == "palette":
            palette = list((track.style_parameters or {}).get("word_palette") or [])
            values = palette[key] if key < len(palette) else None
        else:
            values = (track.style_parameters or {}).get(key)
            if values is None:
                from cuvio.engines.subtitle_render import _effect_colors, _layout_colors, layout_parameters

                known = {
                    "accent_rgba": "accent", "highlight_rgba": "pill",
                    "pending_text_rgba": "pending", "box_rgba": "box",
                    "marker_rgba": "marker", "marker_text_rgba": "marker_text",
                }
                colors = {**_effect_colors(self._project),
                          **_layout_colors(self._project, layout_parameters(track))}
                if key in known:
                    values = colors.get(known[key])
                elif key in {"gradient_from_rgba", "gradient_to_rgba"} and "gradient" in colors:
                    pair = colors["gradient"]
                    values = pair[:4] if key == "gradient_from_rgba" else pair[4:8]
        if not (isinstance(values, (list, tuple)) and len(values) == 4):
            values = _EFFECT_DEFAULT_COLORS.get(str(key), (1.0, 1.0, 1.0, 1.0))
        return QColor.fromRgbF(*[max(0.0, min(1.0, float(v))) for v in values])

    def _fill_color_menu(self) -> None:
        self.color_menu.clear()
        for label, target, key in self._color_roles():
            swatch = QPixmap(14, 14)
            swatch.fill(self._role_color(target, key))
            action = self.color_menu.addAction(QIcon(swatch), label)
            action.triggered.connect(
                lambda _checked=False, l=label, t=target, k=key: self._pick_role_color(l, t, k)
            )

    def _pick_role_color(self, label: str, target: str, key) -> None:
        if self._project is None:
            return
        color = QColorDialog.getColor(
            self._role_color(target, key), self, label,
            QColorDialog.ColorDialogOption.ShowAlphaChannel,
        )
        if color.isValid():
            self._apply_role_color(target, key, color)

    def _apply_role_color(self, target: str, key, color: QColor) -> None:
        rgba = [round(color.redF(), 4), round(color.greenF(), 4),
                round(color.blueF(), 4), round(color.alphaF(), 4)]
        track = self._project.subtitle_track
        if target == "style":
            values = {str(key): rgba}
            if key == "outline_rgba" and track.style.outline_width_px <= 0:
                values["outline_width_px"] = 4.0
            self.trackChangeRequested.emit({"style": values})
            return
        parameters = dict(track.style_parameters or {})
        if target == "palette":
            palette = [list(c) for c in (parameters.get("word_palette") or [])]
            if key < len(palette):
                palette[key] = rgba
            parameters["word_palette"] = palette
        else:
            parameters[str(key)] = rgba
        self.trackChangeRequested.emit({"style_parameters": parameters})

    def _motion_changed(self, key: str, value) -> None:
        if self._updating or self._project is None:
            return
        self.trackChangeRequested.emit({key: value})

    # -- « Mes styles » ---------------------------------------------------

    def _refresh_user_styles(self, current: str = "") -> None:
        from cuvio.services.user_styles import load_user_styles

        combo = self.user_style_combo
        combo.blockSignals(True)
        combo.clear()
        combo.addItem("— choisir —", "")
        for item in load_user_styles():
            combo.addItem(item["name"], item["name"])
        combo.setCurrentIndex(max(0, combo.findData(current)))
        combo.blockSignals(False)
        self.user_style_delete_button.setEnabled(combo.count() > 1)

    def _apply_user_style(self, _index: int) -> None:
        from cuvio.services.user_styles import user_style

        name = self.user_style_combo.currentData()
        if not name or self._project is None or self._updating:
            return
        values = user_style(name)
        if values:
            self.trackChangeRequested.emit(values)

    def _save_user_style(self) -> None:
        if self._project is None:
            return
        from PySide6.QtWidgets import QInputDialog

        from cuvio.services.user_styles import save_user_style, track_look

        name, ok = QInputDialog.getText(
            self, "Mes styles", "Nom du style :",
            text=subtitle_style_definition(self._project.subtitle_track.style_id).label + " perso",
        )
        name = str(name or "").strip()
        if not ok or not name:
            return
        try:
            save_user_style(name, track_look(self._project.subtitle_track))
        except (OSError, ValueError) as exc:
            self.state_label.setText(f"Style non enregistré : {exc}")
            return
        self._refresh_user_styles(name)
        self.state_label.setText(f"« {name} » enregistré dans Mes styles")

    def _delete_user_style(self) -> None:
        from cuvio.services.user_styles import delete_user_style

        name = self.user_style_combo.currentData()
        if not name:
            return
        try:
            delete_user_style(name)
        except OSError as exc:
            self.state_label.setText(f"Suppression impossible : {exc}")
            return
        self._refresh_user_styles()

    def _grow_toggled(self, on: bool) -> None:
        """« Grossit » on: the keyword grows when said. Off (V0.4.9.10): the
        keyword goes back to the normal text size (it used to stay big)."""

        if self._project is None:
            return
        defaults = subtitle_style_definition(self._project.subtitle_track.style_id).parameters
        if on:
            current = self.keyword_size_input.value() / 100.0
            scale = float(defaults.get("keyword_scale", 1.0) or 1.0)
            values = {
                "keyword_grow_ms": int(defaults.get("keyword_grow_ms") or 160),
                "keyword_scale": round(current, 2) if current > 1.0 else (scale if scale > 1.0 else 1.4),
                "other_scale": float(defaults.get("other_scale", 1.0) or 1.0),
            }
        else:
            values = {"keyword_grow_ms": 0, "keyword_scale": 1.0, "other_scale": 1.0}
        self._parameters_changed(values)

    def _parameters_changed(self, values: dict) -> None:
        if self._updating or self._project is None:
            return
        parameters = dict(self._project.subtitle_track.style_parameters or {})
        parameters.update(values)
        self.trackChangeRequested.emit({"style_parameters": parameters})

    def _effect_changed(self, _index: int) -> None:
        self._refresh_color_button()
        if self._updating or self._project is None:
            return
        self.trackChangeRequested.emit({"word_effect": self.effect_combo.currentData()})

    def _pick_color(self) -> None:
        parameter, color_label = self._effect_parameter()
        if not parameter or self._project is None:
            return
        color = QColorDialog.getColor(
            self._current_color(parameter), self, color_label,
            QColorDialog.ColorDialogOption.ShowAlphaChannel,
        )
        if not color.isValid():
            return
        parameters = dict(self._project.subtitle_track.style_parameters or {})
        parameters[parameter] = [
            round(color.redF(), 4), round(color.greenF(), 4),
            round(color.blueF(), 4), round(color.alphaF(), 4),
        ]
        self.trackChangeRequested.emit({"style_parameters": parameters})

    def _size_changed(self, percent: int) -> None:
        if self._updating or self._project is None:
            return
        definition = subtitle_style_definition(self._project.subtitle_track.style_id)
        reference = float(definition.style.get("font_size_px", 60))
        self.trackChangeRequested.emit(
            {"style": {"font_size_px": round(reference * percent / 100.0, 2)}}
        )


__all__ = ["SubtitleStyleGallery"]
