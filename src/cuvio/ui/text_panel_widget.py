from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QColorDialog, QComboBox, QDoubleSpinBox, QFontComboBox, QFormLayout,
    QFrame, QGridLayout, QGroupBox, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea,
    QSizePolicy, QSpinBox, QTabWidget, QToolButton, QVBoxLayout, QWidget,
)

from cuvio.core.models import (
    Project, TITLE_ANIMATABLE_PROPERTIES, TITLE_SCALE_MAX_PERCENT, TitleClip, TitleStyle,
)
from cuvio.core.title_animation_catalog import (
    MAX_TITLE_ANIMATION_REPETITIONS,
    MAX_TITLE_ANIMATION_SPEED_PERCENT,
    MIN_TITLE_ANIMATION_SPEED_PERCENT,
    TitleAnimationDefinition,
    inferred_title_animation_speed,
    normalized_title_animation_repetitions,
    normalized_title_animation_speed,
    title_animation_definition,
    title_animation_duration_frames,
    title_animations_for_category,
)
from cuvio.core.title_presets import TITLE_PRESET_CATEGORIES, TitlePreset
from cuvio.services.title_preset_store import TitlePresetStore
from cuvio.services.bundled_fonts import qt_font_family
from cuvio.ui.title_style_editor import CollapsibleSection, TitleStyleEditor


def _rgba(color: QColor, alpha: float = 1.0) -> list[float]:
    return [color.redF(), color.greenF(), color.blueF(), max(0.0, min(1.0, alpha))]


def _color_button(button: QPushButton, color: QColor) -> None:
    suffix = f" · {round(color.alphaF() * 100)} %" if color.alphaF() < 0.999 else ""
    button.setText(color.name().upper() + suffix)
    foreground = "#111318" if color.lightnessF() > 0.62 else "white"
    button.setStyleSheet(
        f"QPushButton {{ background: {color.name()}; color: {foreground}; "
        "border: 1px solid #667187; }"
    )


class TitleVisualPropertiesWidget(QGroupBox):
    """Shared title controls used by both title interfaces."""

    changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("Propriétés visuelles", parent)
        self._gradient_color = QColor("#ffffff")
        self._secondary_outline_color = QColor(0, 0, 0, 0)
        self._extrusion_color = QColor(0, 0, 0, 0)
        self._glow_color = QColor(0, 0, 0, 0)
        self._line_color = QColor("#ffffff")
        form = QFormLayout(self)

        self.letter_spacing = QDoubleSpinBox()
        self.letter_spacing.setRange(-50, 200)
        self.letter_spacing.setSuffix(" px")
        form.addRow("Espacement lettres", self.letter_spacing)
        self.text_case = QComboBox()
        self.text_case.addItem("Normal", "normal")
        self.text_case.addItem("MAJUSCULES", "uppercase")
        self.text_case.addItem("minuscules", "lowercase")
        form.addRow("Casse", self.text_case)

        self.gradient_enabled = QCheckBox("Dégradé à deux couleurs")
        form.addRow(self.gradient_enabled)
        self.gradient_color = QPushButton()
        _color_button(self.gradient_color, self._gradient_color)
        self.gradient_color.clicked.connect(
            lambda _checked=False: self._choose("gradient", "Seconde couleur")
        )
        form.addRow("Couleur 2", self.gradient_color)
        self.gradient_angle = QDoubleSpinBox()
        self.gradient_angle.setRange(-180, 180)
        self.gradient_angle.setSuffix(" °")
        form.addRow("Angle dégradé", self.gradient_angle)

        self.secondary_outline_color = QPushButton()
        _color_button(self.secondary_outline_color, self._secondary_outline_color)
        self.secondary_outline_color.clicked.connect(
            lambda _checked=False: self._choose(
                "secondary_outline", "Second contour", 1.0
            )
        )
        self.secondary_outline_width = QDoubleSpinBox()
        self.secondary_outline_width.setRange(0, 128)
        self.secondary_outline_width.setSuffix(" px")
        form.addRow("Second contour", self.secondary_outline_color)
        form.addRow("Épaisseur 2", self.secondary_outline_width)

        self.extrusion_color = QPushButton()
        _color_button(self.extrusion_color, self._extrusion_color)
        self.extrusion_color.clicked.connect(
            lambda _checked=False: self._choose("extrusion", "Extrusion", 0.8)
        )
        self.extrusion_depth = QDoubleSpinBox()
        self.extrusion_depth.setRange(0, 256)
        self.extrusion_depth.setSuffix(" px")
        self.extrusion_angle = QDoubleSpinBox()
        self.extrusion_angle.setRange(-180, 180)
        self.extrusion_angle.setValue(45)
        self.extrusion_angle.setSuffix(" °")
        form.addRow("Extrusion", self.extrusion_color)
        form.addRow("Profondeur", self.extrusion_depth)
        form.addRow("Angle extrusion", self.extrusion_angle)

        self.glow_color = QPushButton()
        _color_button(self.glow_color, self._glow_color)
        self.glow_color.clicked.connect(
            lambda _checked=False: self._choose("glow", "Lueur", 0.7)
        )
        self.glow_radius = QDoubleSpinBox()
        self.glow_radius.setRange(0, 256)
        self.glow_radius.setSuffix(" px")
        form.addRow("Lueur", self.glow_color)
        form.addRow("Rayon lueur", self.glow_radius)

        self.line_enabled = QCheckBox("Ligne décorative")
        form.addRow(self.line_enabled)
        self.line_position = QComboBox()
        for label, value in (
            ("Au-dessus", "top"), ("En dessous", "bottom"),
            ("À gauche", "left"), ("À droite", "right"),
        ):
            self.line_position.addItem(label, value)
        self.line_position.setCurrentIndex(1)
        self.line_color = QPushButton()
        _color_button(self.line_color, self._line_color)
        self.line_color.clicked.connect(
            lambda _checked=False: self._choose("line", "Ligne décorative", 1.0)
        )
        self.line_width = QDoubleSpinBox()
        self.line_width.setRange(1, 128)
        self.line_width.setValue(4)
        self.line_width.setSuffix(" px")
        self.line_length = QDoubleSpinBox()
        self.line_length.setRange(5, 200)
        self.line_length.setValue(100)
        self.line_length.setSuffix(" %")
        self.line_offset = QDoubleSpinBox()
        self.line_offset.setRange(-256, 256)
        self.line_offset.setValue(12)
        self.line_offset.setSuffix(" px")
        form.addRow("Position ligne", self.line_position)
        form.addRow("Couleur ligne", self.line_color)
        form.addRow("Épaisseur ligne", self.line_width)
        form.addRow("Longueur ligne", self.line_length)
        form.addRow("Décalage ligne", self.line_offset)

        for control in (
            self.letter_spacing, self.gradient_angle,
            self.secondary_outline_width, self.extrusion_depth,
            self.extrusion_angle, self.glow_radius, self.line_width,
            self.line_length, self.line_offset,
        ):
            control.valueChanged.connect(self.changed)
        for control in (
            self.text_case, self.line_position,
        ):
            control.currentIndexChanged.connect(self.changed)
        self.gradient_enabled.toggled.connect(self.changed)
        self.line_enabled.toggled.connect(self.changed)

    def _choose(self, name: str, title: str, default_alpha: float = 1.0) -> None:
        attribute = f"_{name}_color"
        current = getattr(self, attribute)
        color = QColorDialog.getColor(
            current, self, title, QColorDialog.ColorDialogOption.ShowAlphaChannel
        )
        if not color.isValid():
            return
        if current.alphaF() <= 0.001 and color.alphaF() <= 0.001:
            color.setAlphaF(default_alpha)
        setattr(self, attribute, color)
        _color_button(getattr(self, f"{name}_color"), color)
        self.changed.emit()

    def style_values(self) -> dict[str, object]:
        return {
            "letter_spacing_px": self.letter_spacing.value(),
            "text_case": self.text_case.currentData(),
            "fill_gradient_enabled": self.gradient_enabled.isChecked(),
            "fill_gradient_rgba": _rgba(
                self._gradient_color, self._gradient_color.alphaF()
            ),
            "fill_gradient_angle_degrees": self.gradient_angle.value(),
            "secondary_outline_rgba": _rgba(
                self._secondary_outline_color,
                self._secondary_outline_color.alphaF(),
            ),
            "secondary_outline_width_px": self.secondary_outline_width.value(),
            "extrusion_rgba": _rgba(
                self._extrusion_color, self._extrusion_color.alphaF()
            ),
            "extrusion_depth_px": self.extrusion_depth.value(),
            "extrusion_angle_degrees": self.extrusion_angle.value(),
            "glow_rgba": _rgba(self._glow_color, self._glow_color.alphaF()),
            "glow_radius_px": self.glow_radius.value(),
            "decoration_line_enabled": self.line_enabled.isChecked(),
            "decoration_line_position": self.line_position.currentData(),
            "decoration_line_rgba": _rgba(
                self._line_color, self._line_color.alphaF()
            ),
            "decoration_line_width_px": self.line_width.value(),
            "decoration_line_length_percent": self.line_length.value(),
            "decoration_line_offset_px": self.line_offset.value(),
        }

    def load_style(self, style: TitleStyle) -> None:
        self.blockSignals(True)
        try:
            self.letter_spacing.setValue(style.letter_spacing_px)
            self.text_case.setCurrentIndex(max(0, self.text_case.findData(style.text_case)))
            self.gradient_enabled.setChecked(style.fill_gradient_enabled)
            self._gradient_color = QColor.fromRgbF(*style.fill_gradient_rgba)
            _color_button(self.gradient_color, self._gradient_color)
            self.gradient_angle.setValue(style.fill_gradient_angle_degrees)
            self._secondary_outline_color = QColor.fromRgbF(*style.secondary_outline_rgba)
            _color_button(self.secondary_outline_color, self._secondary_outline_color)
            self.secondary_outline_width.setValue(style.secondary_outline_width_px)
            self._extrusion_color = QColor.fromRgbF(*style.extrusion_rgba)
            _color_button(self.extrusion_color, self._extrusion_color)
            self.extrusion_depth.setValue(style.extrusion_depth_px)
            self.extrusion_angle.setValue(style.extrusion_angle_degrees)
            self._glow_color = QColor.fromRgbF(*style.glow_rgba)
            _color_button(self.glow_color, self._glow_color)
            self.glow_radius.setValue(style.glow_radius_px)
            self.line_enabled.setChecked(style.decoration_line_enabled)
            self.line_position.setCurrentIndex(max(
                0, self.line_position.findData(style.decoration_line_position)
            ))
            self._line_color = QColor.fromRgbF(*style.decoration_line_rgba)
            _color_button(self.line_color, self._line_color)
            self.line_width.setValue(style.decoration_line_width_px)
            self.line_length.setValue(style.decoration_line_length_percent)
            self.line_offset.setValue(style.decoration_line_offset_px)
        finally:
            self.blockSignals(False)


class TitlePresetLibrary(QGroupBox):
    """Compact native title-style browser backed by a durable user store."""

    presetApplied = Signal(object)
    saveRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("Styles de titre", parent)
        self.store = TitlePresetStore()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(7, 8, 7, 8)
        layout.setSpacing(6)
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Rechercher un style…")
        self.search_input.setClearButtonEnabled(True)
        layout.addWidget(self.search_input)
        filters = QHBoxLayout()
        self.category_input = QComboBox()
        self.category_input.addItem("Tous", "")
        self.category_input.addItem("Récents", "__recent__")
        for category in (*TITLE_PRESET_CATEGORIES, "Mes styles"):
            self.category_input.addItem(category, category)
        self.favorites_button = QToolButton()
        self.favorites_button.setText("★ Favoris")
        self.favorites_button.setCheckable(True)
        self.favorites_button.setToolTip("Afficher uniquement les favoris")
        filters.addWidget(self.category_input, 1)
        filters.addWidget(self.favorites_button)
        layout.addLayout(filters)
        self.list_widget = QListWidget()
        self.list_widget.setIconSize(QSize(92, 46))
        self.list_widget.setMinimumHeight(142)
        self.list_widget.setToolTip("Double-cliquez pour appliquer un style")
        layout.addWidget(self.list_widget)
        actions = QHBoxLayout()
        self.apply_button = QPushButton("Appliquer")
        self.favorite_button = QToolButton()
        self.favorite_button.setText("☆")
        self.favorite_button.setToolTip("Ajouter ou retirer des favoris")
        self.save_button = QToolButton()
        self.save_button.setText("Enregistrer")
        self.save_button.setToolTip("Enregistrer le style actuellement affiché")
        self.delete_button = QToolButton()
        self.delete_button.setText("×")
        self.delete_button.setAccessibleName("Supprimer le style personnel")
        self.delete_button.setToolTip("Supprimer le style utilisateur sélectionné")
        actions.addWidget(self.apply_button, 1)
        actions.addWidget(self.favorite_button)
        actions.addWidget(self.save_button)
        actions.addWidget(self.delete_button)
        layout.addLayout(actions)
        self.search_input.textChanged.connect(self._rebuild)
        self.category_input.currentIndexChanged.connect(self._rebuild)
        self.favorites_button.toggled.connect(self._rebuild)
        self.list_widget.currentItemChanged.connect(self._selection_changed)
        self.list_widget.itemDoubleClicked.connect(lambda _item: self._apply())
        self.apply_button.clicked.connect(lambda _checked=False: self._apply())
        self.favorite_button.clicked.connect(
            lambda _checked=False: self._toggle_favorite()
        )
        self.save_button.clicked.connect(
            lambda _checked=False: self.saveRequested.emit()
        )
        self.delete_button.clicked.connect(
            lambda _checked=False: self._delete_selected()
        )
        self._rebuild()

    def save_current_style(self, style: dict[str, object]) -> None:
        name, accepted = QInputDialog.getText(
            self, "Enregistrer le style", "Nom du style :"
        )
        if not accepted:
            return
        try:
            preset = self.store.save_user(name, style)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Style non enregistré", str(exc))
            return
        self.category_input.setCurrentIndex(
            max(0, self.category_input.findData("Mes styles"))
        )
        self.search_input.clear()
        self._rebuild(select_id=preset.id)

    def _selected_preset(self) -> TitlePreset | None:
        item = self.list_widget.currentItem()
        return self.store.get(str(item.data(Qt.ItemDataRole.UserRole))) if item else None

    def _rebuild(self, *_args, select_id: str | None = None) -> None:
        previous = select_id
        if previous is None and self.list_widget.currentItem() is not None:
            previous = str(self.list_widget.currentItem().data(Qt.ItemDataRole.UserRole))
        category = str(self.category_input.currentData() or "")
        recent_only = category == "__recent__"
        presets = self.store.filtered(
            self.search_input.text(),
            "" if recent_only else category,
            favorites_only=self.favorites_button.isChecked(),
            recent_only=recent_only,
        )
        blocked = self.list_widget.blockSignals(True)
        self.list_widget.clear()
        target_row = -1
        favorites = self.store.favorites
        for row, preset in enumerate(presets):
            star = "★ " if preset.id in favorites else ""
            item = QListWidgetItem(
                self._preview_icon(preset), f"{star}{preset.name}\n{preset.category}"
            )
            item.setData(Qt.ItemDataRole.UserRole, preset.id)
            item.setToolTip(preset.description)
            self.list_widget.addItem(item)
            if preset.id == previous:
                target_row = row
        if self.list_widget.count():
            self.list_widget.setCurrentRow(target_row if target_row >= 0 else 0)
        self.list_widget.blockSignals(blocked)
        self._selection_changed(self.list_widget.currentItem(), None)

    def _preview_icon(self, preset: TitlePreset) -> QIcon:
        style = TitleStyle.from_dict(preset.style)
        pixmap = QPixmap(184, 92)
        pixmap.fill(QColor("#242b36"))
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        fill = QColor.fromRgbF(*style.fill_rgba)
        background = QColor.fromRgbF(*style.background_rgba)
        preview_rect = pixmap.rect().adjusted(9, 13, -9, -13)
        if background.alpha() > 0:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(background)
            painter.drawRoundedRect(preview_rect, 11, 11)
        font = QFont(qt_font_family(style.font_family))
        font.setPixelSize(max(15, min(34, round(style.font_size_px / 4))))
        font.setWeight(QFont.Weight.Bold if style.font_weight >= 600 else QFont.Weight.Normal)
        font.setItalic(style.italic)
        painter.setFont(font)
        if style.outline_rgba[3] > 0 and style.outline_width_px > 0:
            painter.setPen(QPen(QColor.fromRgbF(*style.outline_rgba), 3))
            painter.drawText(preview_rect, Qt.AlignmentFlag.AlignCenter, "Aa")
        painter.setPen(fill)
        painter.drawText(preview_rect, Qt.AlignmentFlag.AlignCenter, "Aa")
        painter.end()
        return QIcon(pixmap)

    def _selection_changed(self, current: QListWidgetItem | None, _previous) -> None:
        preset = self._selected_preset() if current is not None else None
        enabled = preset is not None
        self.apply_button.setEnabled(enabled)
        self.favorite_button.setEnabled(enabled)
        self.favorite_button.setText(
            "★" if preset is not None and preset.id in self.store.favorites else "☆"
        )
        self.delete_button.setEnabled(preset is not None and not preset.builtin)

    def _apply(self) -> None:
        preset = self._selected_preset()
        if preset is None:
            return
        try:
            self.store.mark_recent(preset.id)
        except OSError as exc:
            QMessageBox.warning(self, "Historique non enregistré", str(exc))
        self.presetApplied.emit(preset.normalized_style())
        if self.category_input.currentData() == "__recent__":
            self._rebuild(select_id=preset.id)

    def _toggle_favorite(self) -> None:
        preset = self._selected_preset()
        if preset is None:
            return
        try:
            self.store.set_favorite(preset.id, preset.id not in self.store.favorites)
        except OSError as exc:
            QMessageBox.warning(self, "Favori non enregistré", str(exc))
            return
        self._rebuild(select_id=preset.id)

    def _delete_selected(self) -> None:
        preset = self._selected_preset()
        if preset is None or preset.builtin:
            return
        answer = QMessageBox.question(
            self,
            "Supprimer le style",
            f"Supprimer « {preset.name} » ? Les titres déjà créés ne seront pas modifiés.",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.store.delete_user(preset.id)
        except OSError as exc:
            QMessageBox.warning(self, "Style non supprimé", str(exc))
            return
        self._rebuild()


_DIRECTION_LABELS = {
    "left": "Gauche",
    "right": "Droite",
    "up": "Haut",
    "down": "Bas",
    "clockwise": "Horaire",
    "counterclockwise": "Antihoraire",
    "top_left": "Haut gauche",
    "top_center": "Haut centre",
    "top_right": "Haut droite",
}
_DIRECTION_GLYPHS = {
    "left": "←",
    "right": "→",
    "up": "↑",
    "down": "↓",
    "clockwise": "↻",
    "counterclockwise": "↺",
    "top_left": "↖",
    "top_center": "↑",
    "top_right": "↗",
}


def _animation_preview_pixmap(
    definition: TitleAnimationDefinition,
    direction: str = "",
    *,
    active: bool = False,
) -> QPixmap:
    """Create a lightweight, readable illustration without animated widgets."""

    pixmap = QPixmap(144, 58)
    pixmap.fill(QColor("#111722"))
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    color = QColor("#65a4ff" if active else "#8da3c7")
    faint = QColor(color)
    faint.setAlpha(70)
    painter.setPen(QPen(color, 2))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawRoundedRect(QRectF(1, 1, 142, 56), 7, 7)

    effect = definition.effect_id
    selected_direction = direction or definition.default_direction
    painter.setFont(QFont("Segoe UI", 15, QFont.Weight.DemiBold))
    text_rect = QRectF(53, 13, 38, 32)
    motion_effects = {
        "slide_in", "slide_out", "whip_in", "whip_out", "drop_in",
        "drop_out", "rise_settle", "blur_in", "blur_out",
    }
    scale_effects = {
        "zoom_in", "zoom_out", "pop", "pulse", "breathing", "impact",
        "bounce_in", "bounce_out", "elastic_in", "rubber_band",
    }
    rotation_effects = {
        "spin_in", "spin_out", "spiral_in", "spiral_out", "swing", "wobble",
    }
    reveal_effects = {"reveal", "wipe_out", "typewriter", "word_bounce", "letter_fade"}

    if effect in motion_effects:
        glyph = _DIRECTION_GLYPHS.get(
            selected_direction,
            "↓" if effect.startswith("drop") or effect == "rise_settle" else "→",
        )
        painter.setPen(QPen(faint, 2))
        painter.drawText(QRectF(14, 13, 38, 32), Qt.AlignmentFlag.AlignCenter, "T")
        painter.setPen(QPen(color, 2))
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, "T")
        painter.setFont(QFont("Segoe UI Symbol", 17))
        painter.drawText(QRectF(96, 13, 34, 32), Qt.AlignmentFlag.AlignCenter, glyph)
    elif effect in scale_effects:
        painter.setPen(QPen(faint, 2))
        painter.drawRoundedRect(QRectF(35, 14, 74, 30), 4, 4)
        painter.setPen(QPen(color, 2))
        painter.drawRoundedRect(QRectF(47, 9, 50, 40), 5, 5)
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, "T")
    elif effect in rotation_effects:
        glyph = _DIRECTION_GLYPHS.get(selected_direction, "↻")
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, "T")
        painter.setFont(QFont("Segoe UI Symbol", 22))
        painter.drawText(QRectF(91, 9, 38, 40), Qt.AlignmentFlag.AlignCenter, glyph)
    elif effect in reveal_effects:
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, "T")
        painter.setPen(QPen(color, 3))
        painter.drawLine(42, 47, 102, 47)
        painter.drawLine(72, 9, 72, 49)
    elif effect == "shake":
        painter.setPen(QPen(faint, 2))
        painter.drawText(QRectF(39, 13, 38, 32), Qt.AlignmentFlag.AlignCenter, "T")
        painter.drawText(QRectF(67, 13, 38, 32), Qt.AlignmentFlag.AlignCenter, "T")
        painter.setPen(QPen(color, 2))
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, "T")
    else:
        painter.setPen(QPen(faint, 2))
        painter.drawText(QRectF(31, 13, 38, 32), Qt.AlignmentFlag.AlignCenter, "T")
        painter.setPen(QPen(color, 2))
        painter.drawText(QRectF(72, 13, 38, 32), Qt.AlignmentFlag.AlignCenter, "T")
    painter.end()
    return pixmap


_UNSET = object()


class _TitleAnimationCard(QFrame):
    selected = Signal(str)

    def __init__(
        self,
        definition: TitleAnimationDefinition,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.definition = definition
        self._active = False
        self._direction = definition.default_direction
        self.setObjectName("titleAnimationCard")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumWidth(122)
        self.setMaximumWidth(210)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(5, 5, 5, 6)
        layout.setSpacing(3)
        self.preview = QToolButton()
        self.preview.setAutoRaise(True)
        # The inspector is deliberately narrow. Keeping the icon below 120 px
        # guarantees two real cards per row instead of a hidden horizontal
        # overflow on common 1080p Windows layouts.
        self.preview.setIconSize(QSize(110, 44))
        self.preview.setMinimumHeight(50)
        self.preview.clicked.connect(
            lambda _checked=False: self.selected.emit(self.definition.effect_id)
        )
        layout.addWidget(self.preview)
        heading = QHBoxLayout()
        heading.setContentsMargins(1, 0, 1, 0)
        self.name_label = QLabel(definition.label)
        self.name_label.setStyleSheet("font-weight: 600;")
        self.active_badge = QLabel("ACTIF")
        self.active_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.active_badge.setStyleSheet(
            "background:#2f73d9;color:white;border-radius:5px;"
            "font-size:9px;font-weight:700;padding:1px 4px;"
        )
        heading.addWidget(self.name_label, 1)
        heading.addWidget(self.active_badge)
        layout.addLayout(heading)
        self.description = QLabel(definition.description)
        self.description.setWordWrap(True)
        self.description.setStyleSheet("color:#9eabc0;font-size:10px;")
        self.description.setMinimumHeight(28)
        layout.addWidget(self.description)
        self.set_active(False)

    def set_active(self, active: bool, direction: str = "") -> None:
        self._active = bool(active)
        if direction:
            self._direction = direction
        self.active_badge.setVisible(self._active)
        border = "#4f91ff" if self._active else "#334054"
        background = "#18243a" if self._active else "#151b25"
        self.setStyleSheet(
            f"QFrame#titleAnimationCard {{ background:{background}; border:1px solid {border}; "
            "border-radius:7px; }"
        )
        self.preview.setIcon(
            QIcon(
                _animation_preview_pixmap(
                    self.definition,
                    self._direction,
                    active=self._active,
                )
            )
        )

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.selected.emit(self.definition.effect_id)
        super().mousePressEvent(event)


class TitleAnimationEditor(QGroupBox):
    animationChanged = Signal(str, str, int, object)
    animationRemoved = Signal(str)

    _CATEGORY_LABELS = {
        "entry": "Entrée",
        "accent": "Accent",
        "exit": "Sortie",
    }

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("Effets du titre", parent)
        self._updating = False
        self._shown_signature: object = _UNSET
        self._active_effects = {category: "" for category in self._CATEGORY_LABELS}
        self._parameters = {category: {} for category in self._CATEGORY_LABELS}
        self._directions = {category: "" for category in self._CATEGORY_LABELS}
        self._cards: dict[str, dict[str, _TitleAnimationCard]] = {}
        self._summary_labels: dict[str, QLabel] = {}
        self._active_labels: dict[str, QLabel] = {}
        self._remove_buttons: dict[str, QPushButton] = {}
        self._speed_inputs: dict[str, QSpinBox] = {}
        self._speed_labels: dict[str, QLabel] = {}
        self._letter_delay_inputs: dict[str, QDoubleSpinBox] = {}
        self._letter_delay_rows: dict[str, QWidget] = {}
        self._repeat_inputs: dict[str, QSpinBox] = {}
        self._duration_hints: dict[str, QLabel] = {}
        self._direction_rows: dict[str, QWidget] = {}
        self._direction_layouts: dict[str, QHBoxLayout] = {}
        self._direction_buttons: dict[str, dict[str, QToolButton]] = {}
        self._settings: dict[str, QFrame] = {}
        self._tab_indices: dict[str, int] = {}
        self._title_duration_seconds = 0.0

        root = QVBoxLayout(self)
        root.setContentsMargins(7, 9, 7, 9)
        root.setSpacing(9)

        composition = QGroupBox("Composition actuelle")
        composition_layout = QHBoxLayout(composition)
        composition_layout.setContentsMargins(5, 7, 5, 7)
        composition_layout.setSpacing(4)
        for category, label in self._CATEGORY_LABELS.items():
            summary = QLabel(f"{label}\nAucun")
            summary.setWordWrap(True)
            summary.setAlignment(Qt.AlignmentFlag.AlignCenter)
            summary.setMinimumHeight(34)
            summary.setStyleSheet(
                "background:#151b25;border:1px solid #334054;border-radius:6px;"
                "padding:4px;font-size:10px;"
            )
            composition_layout.addWidget(summary, 1)
            self._summary_labels[category] = summary
        root.addWidget(composition)

        self._category_tabs = QTabWidget()
        self._category_tabs.setDocumentMode(True)
        self._category_tabs.setStyleSheet(
            "QTabBar::tab { min-width:72px;padding:7px 10px;color:#aeb9ca;"
            "background:#141b26;border:1px solid #2f3b4e;border-bottom:0; }"
            "QTabBar::tab:selected { color:#ffffff;background:#2459a8;"
            "border-color:#69a7ff;font-weight:700; }"
            "QTabWidget::pane { border:1px solid #334054;border-radius:5px;"
            "background:#101720; }"
        )
        root.addWidget(self._category_tabs)

        for category, label in self._CATEGORY_LABELS.items():
            section = QGroupBox(label)
            section_layout = QVBoxLayout(section)
            section_layout.setContentsMargins(6, 8, 6, 8)
            section_layout.setSpacing(7)

            header = QHBoxLayout()
            active_label = QLabel("Aucun effet")
            active_label.setStyleSheet("font-weight:600;color:#aeb9ca;")
            remove = QPushButton("Retirer")
            remove.setToolTip(f"Retirer l’effet {label.lower()} sans toucher aux keyframes")
            remove.clicked.connect(
                lambda _checked=False, value=category: self._remove(value)
            )
            header.addWidget(active_label, 1)
            header.addWidget(remove)
            section_layout.addLayout(header)
            self._active_labels[category] = active_label
            self._remove_buttons[category] = remove

            settings = QFrame()
            settings.setStyleSheet(
                "QFrame { background:#121923;border:1px solid #2d394b;border-radius:6px; }"
                "QLabel { border:0;background:transparent; }"
            )
            settings_layout = QVBoxLayout(settings)
            settings_layout.setContentsMargins(7, 5, 7, 5)
            settings_layout.setSpacing(4)
            settings.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
            speed_row = QHBoxLayout()
            speed_row.setSpacing(6)
            speed_label = QLabel("Vitesse")
            speed_row.addWidget(speed_label)
            self._speed_labels[category] = speed_label
            speed = QSpinBox()
            speed.setRange(
                MIN_TITLE_ANIMATION_SPEED_PERCENT,
                MAX_TITLE_ANIMATION_SPEED_PERCENT,
            )
            speed.setSingleStep(5)
            speed.setValue(100)
            speed.setSuffix(" %")
            speed.setToolTip("100 % = vitesse normale · une valeur plus élevée accélère l’effet")
            speed.valueChanged.connect(
                lambda _value, value=category: self._control_changed(value)
            )
            speed_row.addWidget(speed, 1)
            settings_layout.addLayout(speed_row)
            self._speed_inputs[category] = speed
            # V0.12.4 : « Lettre par lettre » : délai entre deux lettres.
            delay_row = QWidget()
            delay_layout = QHBoxLayout(delay_row)
            delay_layout.setContentsMargins(0, 0, 0, 0)
            delay_layout.addWidget(QLabel("Entre chaque lettre"))
            delay = QDoubleSpinBox()
            delay.setRange(0.02, 5.0)
            delay.setDecimals(2)
            delay.setSingleStep(0.02)
            delay.setValue(0.10)
            delay.setSuffix(" s")
            delay.setToolTip("Temps entre l’apparition de deux lettres")
            delay.valueChanged.connect(
                lambda _value, value=category: self._control_changed(value)
            )
            delay_layout.addWidget(delay, 1)
            delay_row.setVisible(False)
            settings_layout.addWidget(delay_row)
            self._letter_delay_inputs[category] = delay
            self._letter_delay_rows[category] = delay_row

            repetitions = QSpinBox()
            repetitions.setRange(1, MAX_TITLE_ANIMATION_REPETITIONS)
            repetitions.setValue(1)
            repetitions.setSuffix(" ×")
            repetitions.setToolTip("Nombre de cycles joués pendant l’accent")
            repetitions.valueChanged.connect(
                lambda _value, value=category: self._control_changed(value)
            )
            repeat_row = QWidget()
            repeat_layout = QHBoxLayout(repeat_row)
            repeat_layout.setContentsMargins(0, 0, 0, 0)
            repeat_layout.addWidget(QLabel("Répétitions"))
            repeat_layout.addWidget(repetitions)
            repeat_row.setVisible(category == "accent")
            speed_row.addWidget(repeat_row, 1)
            self._repeat_inputs[category] = repetitions

            direction_row = QWidget()
            direction_layout = QHBoxLayout(direction_row)
            direction_layout.setContentsMargins(0, 0, 0, 0)
            direction_layout.setSpacing(4)
            settings_layout.addWidget(direction_row)
            self._direction_rows[category] = direction_row
            self._direction_layouts[category] = direction_layout
            self._direction_buttons[category] = {}

            duration_hint = QLabel()
            duration_hint.setStyleSheet("color:#8796ad;font-size:10px;border:0;")
            settings_layout.addWidget(duration_hint)
            self._duration_hints[category] = duration_hint
            self._settings[category] = settings
            section_layout.addWidget(settings)

            gallery = QGridLayout()
            gallery.setContentsMargins(0, 0, 0, 0)
            gallery.setHorizontalSpacing(6)
            gallery.setVerticalSpacing(6)
            gallery.setColumnStretch(0, 1)
            gallery.setColumnStretch(1, 1)
            cards: dict[str, _TitleAnimationCard] = {}
            for index, definition in enumerate(title_animations_for_category(category)):
                card = _TitleAnimationCard(definition)
                card.selected.connect(
                    lambda effect_id, value=category: self._select_effect(
                        value, effect_id
                    )
                )
                gallery.addWidget(card, index // 2, index % 2)
                cards[definition.effect_id] = card
            self._cards[category] = cards
            section_layout.addLayout(gallery)
            # Extra height goes below the gallery, never into the settings box.
            section_layout.addStretch(1)
            self._tab_indices[category] = self._category_tabs.addTab(section, label)

        self._category_tabs.currentChanged.connect(self._fit_tab_height)
        self._fit_tab_height(self._category_tabs.currentIndex())
        self.setEnabled(False)
        for category in self._CATEGORY_LABELS:
            self._update_category(category)

    def _fit_tab_height(self, current: int) -> None:
        """Size the tab box to the visible page only (no empty area).

        QTabWidget always reserves the height of its tallest page; the
        Entrée gallery is much longer than Accent, which left a large empty
        frame under the shorter tabs.
        """

        page = self._category_tabs.widget(current)
        if page is None:
            return
        page.adjustSize()
        height = (
            self._category_tabs.tabBar().sizeHint().height()
            + page.sizeHint().height()
            + 8
        )
        self._category_tabs.setFixedHeight(height)

    def set_title(self, title: TitleClip | None) -> None:
        # V0.9.3 : chaque modification du montage rappelle cette méthode (trois
        # fois par coupe) ; reconstruire les 34 vignettes animées coûtait
        # ~0,3 s à chaque fois. On ne refait rien si rien n'a changé.
        signature = (
            None
            if title is None
            else (int(title.duration_us), repr(title.animation))
        )
        if signature == self._shown_signature and self._shown_signature is not _UNSET:
            return
        self._shown_signature = signature
        self._updating = True
        try:
            self.setEnabled(title is not None)
            self._title_duration_seconds = (
                max(0.0, float(title.duration_us) / 1_000_000.0)
                if title is not None
                else 0.0
            )
            for category in self._CATEGORY_LABELS:
                slot = title.animation.slot(category) if title is not None else None
                effect_id = slot.effect_id if slot is not None else ""
                definition = title_animation_definition(effect_id)
                parameters = dict(slot.parameters) if slot is not None else {}
                repetitions = normalized_title_animation_repetitions(
                    parameters.get("repetitions", 1)
                )
                speed = (
                    normalized_title_animation_speed(parameters["speed_percent"])
                    if "speed_percent" in parameters
                    else inferred_title_animation_speed(
                        definition,
                        slot.duration_frames,
                        repetitions,
                    )
                    if definition is not None and slot is not None
                    else 100
                )
                self._active_effects[category] = effect_id
                self._parameters[category] = parameters
                self._speed_inputs[category].setValue(speed)
                self._repeat_inputs[category].setValue(repetitions)
                try:
                    letter_delay = float(parameters.get("letter_delay_s", 0.1))
                except (TypeError, ValueError):
                    letter_delay = 0.1
                self._letter_delay_inputs[category].setValue(letter_delay)
                requested = str(parameters.get("direction", ""))
                self._directions[category] = (
                    requested
                    if definition is not None and requested in definition.directions
                    else definition.default_direction if definition is not None else ""
                )
                self._rebuild_direction_buttons(category)
                self._update_category(category)
        finally:
            self._updating = False

    def _select_effect(self, category: str, effect_id: str) -> None:
        if self._updating:
            return
        definition = title_animation_definition(effect_id)
        if definition is None or definition.category != category:
            return
        changed_effect = self._active_effects[category] != effect_id
        self._updating = True
        try:
            self._active_effects[category] = effect_id
            if changed_effect:
                self._parameters[category] = {}
                self._speed_inputs[category].setValue(100)
                self._repeat_inputs[category].setValue(1)
                self._letter_delay_inputs[category].setValue(0.10)
                self._directions[category] = definition.default_direction
            self._rebuild_direction_buttons(category)
            self._update_category(category)
        finally:
            self._updating = False
        self._emit(category)

    def _remove(self, category: str) -> None:
        if self._updating or not self._active_effects[category]:
            return
        self._updating = True
        try:
            self._active_effects[category] = ""
            self._parameters[category] = {}
            self._directions[category] = ""
            self._rebuild_direction_buttons(category)
            self._update_category(category)
        finally:
            self._updating = False
        self._shown_signature = _UNSET
        self.animationRemoved.emit(category)

    def _control_changed(self, category: str) -> None:
        if self._updating or not self._active_effects[category]:
            return
        self._update_duration_hint(category)
        self._emit(category)

    def _direction_clicked(self, category: str, direction: str) -> None:
        if self._updating:
            return
        self._directions[category] = direction
        for value, button in self._direction_buttons[category].items():
            button.setChecked(value == direction)
        self._update_category(category)
        self._emit(category)

    def _rebuild_direction_buttons(self, category: str) -> None:
        layout = self._direction_layouts[category]
        while layout.count():
            item = layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self._direction_buttons[category] = {}
        definition = title_animation_definition(self._active_effects[category])
        if definition is None or not definition.directions:
            self._direction_rows[category].setVisible(False)
            return
        label = QLabel("Direction")
        layout.addWidget(label)
        selected = self._directions[category] or definition.default_direction
        for direction in definition.directions:
            button = QToolButton()
            button.setText(_DIRECTION_GLYPHS[direction])
            button.setToolTip(_DIRECTION_LABELS[direction])
            button.setCheckable(True)
            button.setChecked(direction == selected)
            button.setMinimumSize(30, 28)
            button.clicked.connect(
                lambda _checked=False, value=direction, slot=category: self._direction_clicked(
                    slot, value
                )
            )
            layout.addWidget(button)
            self._direction_buttons[category][direction] = button
        layout.addStretch(1)
        self._direction_rows[category].setVisible(True)

    def _update_category(self, category: str) -> None:
        effect_id = self._active_effects[category]
        definition = title_animation_definition(effect_id)
        direction = self._directions[category]
        label = definition.label if definition is not None else "Aucun"
        category_label = self._CATEGORY_LABELS[category]
        summary = self._summary_labels[category]
        summary.setText(
            f"{category_label}\n● {label}"
            if definition is not None
            else f"{category_label}\nAucun"
        )
        summary.setStyleSheet(
            "background:#2459a8;color:#ffffff;border:2px solid #78afff;"
            "border-radius:6px;padding:4px;font-size:10px;font-weight:700;"
            if definition is not None
            else
            "background:#151b25;color:#aeb9ca;border:1px solid #334054;"
            "border-radius:6px;padding:4px;font-size:10px;"
        )
        tab_index = self._tab_indices[category]
        self._category_tabs.setTabText(
            tab_index,
            f"{category_label} ●" if definition is not None else category_label,
        )
        self._active_labels[category].setText(
            f"● {label}" if definition is not None else "Aucun effet"
        )
        self._active_labels[category].setStyleSheet(
            "font-weight:600;color:#69a7ff;"
            if definition is not None
            else "font-weight:600;color:#aeb9ca;"
        )
        self._remove_buttons[category].setEnabled(definition is not None)
        self._settings[category].setVisible(definition is not None)
        letters = effect_id == "letter_fade"
        self._letter_delay_rows[category].setVisible(letters)
        self._speed_inputs[category].setVisible(not letters)
        self._speed_labels[category].setVisible(not letters)
        if self._category_tabs.currentIndex() == self._tab_indices.get(category, -1):
            self._fit_tab_height(self._category_tabs.currentIndex())
        for card_id, card in self._cards[category].items():
            card.set_active(card_id == effect_id, direction if card_id == effect_id else "")
        self._update_duration_hint(category)

    def _duration(self, category: str) -> int:
        definition = title_animation_definition(self._active_effects[category])
        if definition is None:
            return 1
        return title_animation_duration_frames(
            definition,
            self._speed_inputs[category].value(),
            self._repeat_inputs[category].value(),
        )

    def _update_duration_hint(self, category: str) -> None:
        definition = title_animation_definition(self._active_effects[category])
        if definition is None:
            self._duration_hints[category].clear()
            return
        duration = self._duration(category)
        if category == "accent":
            repetitions = self._repeat_inputs[category].value()
            if repetitions > 1:
                interval = self._title_duration_seconds / repetitions
                interval_text = (
                    f" · environ {interval:.2f} s entre chaque départ"
                    if interval > 0.0
                    else ""
                )
                self._duration_hints[category].setText(
                    f"{repetitions} cycles répartis uniformément sur le titre"
                    f"{interval_text}"
                )
            else:
                self._duration_hints[category].setText(
                    f"1 cycle · {duration} images"
                )
        elif self._active_effects[category] == "letter_fade":
            self._duration_hints[category].setText(
                "Durée : selon le nombre de lettres et le délai"
            )
        else:
            self._duration_hints[category].setText(
                f"Durée : {duration} images"
            )

    def _emit(self, category: str) -> None:
        if self._updating:
            return
        # L'affichage a changé côté utilisateur : le prochain set_title doit
        # tout réappliquer (même si le titre revient à son état précédent).
        self._shown_signature = _UNSET
        effect_id = self._active_effects[category]
        definition = title_animation_definition(effect_id)
        if definition is None:
            return
        parameters = dict(self._parameters[category])
        parameters["speed_percent"] = self._speed_inputs[category].value()
        if effect_id == "letter_fade":
            parameters["letter_delay_s"] = round(self._letter_delay_inputs[category].value(), 3)
        else:
            parameters.pop("letter_delay_s", None)
        if category == "accent":
            parameters["repetitions"] = self._repeat_inputs[category].value()
        else:
            parameters.pop("repetitions", None)
        if definition.directions:
            parameters["direction"] = (
                self._directions[category] or definition.default_direction
            )
        else:
            parameters.pop("direction", None)
        self._parameters[category] = parameters
        self.animationChanged.emit(
            category,
            effect_id,
            self._duration(category),
            parameters,
        )


# State of each title the first time it is selected in this session, used
# by « Annuler mes modifications ».  Shared by the left panel and inspector.
_ORIGINAL_TITLE_STATES: dict[str, dict[str, object]] = {}
_PLACEMENT_KEYS = ("timeline_start_us", "track")


def _comparable_title_state(title: TitleClip) -> dict[str, object]:
    state = title.to_dict()
    for key in _PLACEMENT_KEYS:
        state.pop(key, None)
    return state


def remember_original_title(title: TitleClip | None) -> None:
    if title is not None and title.id not in _ORIGINAL_TITLE_STATES:
        _ORIGINAL_TITLE_STATES[title.id] = title.to_dict()


def original_title_state(title_id: str | None) -> dict[str, object] | None:
    return _ORIGINAL_TITLE_STATES.get(str(title_id)) if title_id else None


def title_has_changes(title: TitleClip | None) -> bool:
    if title is None:
        return False
    original = _ORIGINAL_TITLE_STATES.get(title.id)
    if original is None:
        return False
    reference = dict(original)
    for key in _PLACEMENT_KEYS:
        reference.pop(key, None)
    return reference != _comparable_title_state(title)


def _restore_button() -> QPushButton:
    button = QPushButton("↺  Annuler mes modifications")
    button.setToolTip(
        "Remet le titre comme il était quand vous l’avez sélectionné : texte, "
        "style, position, animation. Ctrl+Z reste disponible ensuite."
    )
    button.setEnabled(False)
    return button


class TextPanelWidget(QWidget):
    addRequested = Signal(str, object)
    toolRequested = Signal()
    changeRequested = Signal(str, object)
    restoreRequested = Signal(str, object)
    animationSetRequested = Signal(str, str, str, int, object)
    animationRemoveRequested = Signal(str, str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.project: Project | None = None
        self.title_id: str | None = None
        self._updating = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(220)
        self._timer.timeout.connect(self._commit_selected_title)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)
        title = QLabel("Texte et titres")
        title.setObjectName("inspectorTitle")
        layout.addWidget(title)
        self.hint = QLabel(
            "Appuyez sur T puis cliquez dans le lecteur pour placer le titre. "
            "Modifiez-le ensuite dans l’onglet Texte de l’inspecteur."
        )
        self.hint.setWordWrap(True)
        self.hint.setObjectName("inspectorHint")
        layout.addWidget(self.hint)
        self.preset_library = TitlePresetLibrary()
        self.preset_library.presetApplied.connect(self._apply_preset)
        self.preset_library.saveRequested.connect(self._save_current_preset)
        layout.addWidget(self.preset_library)
        self.restore_button = _restore_button()
        self.restore_button.clicked.connect(self._restore)
        layout.addWidget(self.restore_button)
        self.text_input = QPlainTextEdit("Votre texte")
        self.text_input.setMaximumHeight(86)
        layout.addWidget(self.text_input)

        self.style_editor = TitleStyleEditor()
        self.style_editor.changed.connect(self._schedule_selected_title)
        self.duration_input = QDoubleSpinBox()
        self.duration_input.setRange(0.04, 3600.0)
        self.duration_input.setValue(5.0)
        self.duration_input.setDecimals(2)
        self.duration_input.setSuffix(" s")
        self.style_editor.basic_section.form.addRow("Durée", self.duration_input)
        layout.addWidget(self.style_editor)
        self._bind_style_aliases()

        self.animation_section = CollapsibleSection(
            "Effets d’animation", "entrée, accent, sortie", expanded=False
        )
        self.animation_editor = TitleAnimationEditor()
        self.animation_editor.setTitle("")
        self.animation_editor.animationChanged.connect(self._set_animation)
        self.animation_editor.animationRemoved.connect(self._remove_animation)
        self.animation_section.form.addRow(self.animation_editor)
        layout.addWidget(self.animation_section)

        self.tool_button = QPushButton("T  Placer dans le lecteur")
        self.tool_button.setCheckable(True)
        self.tool_button.clicked.connect(self.toolRequested)
        layout.addWidget(self.tool_button)
        self.add_button = QPushButton("+ Ajouter au centre")
        self.add_button.clicked.connect(self._emit_add)
        layout.addWidget(self.add_button)
        layout.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(content)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)
        self.text_input.textChanged.connect(self._schedule_selected_title)
        self.duration_input.valueChanged.connect(self._schedule_selected_title)

    def _bind_style_aliases(self) -> None:
        editor = self.style_editor
        self.font_input = editor.font_input
        self.size_input = editor.size_input
        self.bold_button = editor.bold_button
        self.italic_button = editor.italic_button
        self.align_input = editor.align_input

    @property
    def _color(self) -> QColor:
        return self.style_editor.color("fill")

    def draft(self) -> tuple[str, dict[str, object]]:
        return self.text_input.toPlainText().strip() or "Votre texte", {
            "duration_us": round(self.duration_input.value() * 1_000_000),
            "style": self.style_editor.style_values(),
        }

    def focus_text(self) -> None:
        self.text_input.setFocus()
        self.text_input.selectAll()

    def set_tool_active(self, active: bool) -> None:
        self.tool_button.setChecked(bool(active))
        self.tool_button.setText(
            "Cliquez dans le lecteur…" if active else "T  Placer dans le lecteur"
        )

    def _title(self) -> TitleClip | None:
        if self.project is None or not self.title_id:
            return None
        index = self.project.timeline.title_clip_index(self.title_id)
        return self.project.timeline.title_clips[index] if index >= 0 else None

    def set_title(self, project: Project | None, title_id: str | None) -> None:
        next_id = str(title_id) if title_id else None
        if self.title_id and self._timer.isActive():
            if project is not None and project.timeline.title_clip_index(self.title_id) >= 0:
                self.flush_pending()
            else:
                self._timer.stop()
        self.project = project
        self.title_id = next_id
        title = self._title()
        self._updating = True
        try:
            remember_original_title(title)
            self.restore_button.setEnabled(title_has_changes(title))
            self.restore_button.setVisible(title is not None)
            if title is None:
                self.animation_editor.set_title(None)
                self.hint.setText(
                    "Appuyez sur T puis cliquez dans le lecteur pour placer le titre. "
                    "Les valeurs ci-dessous servent au prochain titre."
                )
                return
            self.hint.setText(
                "Titre sélectionné — ces réglages sont synchronisés avec "
                "l’inspecteur de droite et le lecteur."
            )
            if self.text_input.toPlainText() != title.text:
                self.text_input.setPlainText(title.text)
            self.style_editor.load_style(title.style)
            self.duration_input.setValue(title.duration_us / 1_000_000)
            self.animation_editor.set_title(title)
        finally:
            self._updating = False

    def flush_pending(self) -> None:
        if self._timer.isActive() and self.title_id:
            self._timer.stop()
            self._commit_selected_title()

    def _restore(self) -> None:
        original = original_title_state(self.title_id)
        if original is None or not self.title_id:
            return
        self._timer.stop()
        self.restoreRequested.emit(self.title_id, dict(original))

    def _schedule_selected_title(self, *_args) -> None:
        if not self._updating and self.title_id:
            self._timer.start()

    def _commit_selected_title(self) -> None:
        if not self.title_id or self._updating:
            return
        _text, values = self.draft()
        self.changeRequested.emit(self.title_id, {
            "text": self.text_input.toPlainText(),
            "duration_us": values["duration_us"],
            "style": values["style"],
        })

    def _emit_add(self) -> None:
        text, values = self.draft()
        self.addRequested.emit(text, values)

    def _load_style_controls(self, style: TitleStyle) -> None:
        self.style_editor.load_style(style)

    def _apply_preset(self, raw_style: object) -> None:
        if not isinstance(raw_style, dict):
            return
        self._timer.stop()
        self._updating = True
        try:
            self._load_style_controls(TitleStyle.from_dict(raw_style))
        finally:
            self._updating = False
        if self.title_id:
            self._commit_selected_title()

    def _save_current_preset(self) -> None:
        _text, values = self.draft()
        self.preset_library.save_current_style(values["style"])

    def _set_animation(
        self, category: str, effect_id: str, duration_frames: int, parameters: object
    ) -> None:
        if self.title_id:
            self.flush_pending()
            self.animationSetRequested.emit(
                self.title_id, category, effect_id, duration_frames, parameters
            )

    def _remove_animation(self, category: str) -> None:
        if self.title_id:
            self.flush_pending()
            self.animationRemoveRequested.emit(self.title_id, category)


# Properties animated by the « Ajouter un point » button: the ones people
# actually animate by hand.  The advanced ones keep their own ◆ button.
MAIN_KEYFRAME_PROPERTIES = (
    "position_x", "position_y", "scale_percent", "rotation_degrees", "opacity_percent",
)

from cuvio.core.keyframes import INTERPOLATION_CHOICES as _INTERPOLATION_CHOICES  # noqa: E402


class TitleInspectorPage(QWidget):
    """Un seul champ de saisie pour les brouillons et les titres sélectionnés."""

    addRequested = Signal(str, object)
    toolRequested = Signal()
    newRequested = Signal()
    changeRequested = Signal(str, object)
    deleteRequested = Signal(str)
    propertyKeyframeToggleRequested = Signal(str, str, object, object)
    propertyKeyframeInterpolationRequested = Signal(str, str, object, str)
    animationSetRequested = Signal(str, str, str, int, object)
    animationRemoveRequested = Signal(str, str)
    # Keyframe « points » covering every main property at one instant.
    keyframePointRequested = Signal(str, object, object)
    keyframePointRemoveRequested = Signal(str, object)
    keyframePointInterpolationRequested = Signal(str, object, str)
    keyframesClearRequested = Signal(str, object)
    seekRequested = Signal(object)
    restoreRequested = Signal(str, object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.project: Project | None = None
        self.title_id: str | None = None
        self._updating = False
        self._playhead_position_us = 0
        self._active_animation_property = "position_x"
        self._keyframe_buttons: dict[str, QToolButton] = {}
        self._property_controls: dict[str, QDoubleSpinBox] = {}
        self._dirty_animation_properties: set[str] = set()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(280)
        self._timer.timeout.connect(self._commit)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(6, 6, 6, 10)
        layout.setSpacing(6)
        self.empty_label = QLabel("Écrivez un titre, puis choisissez où le placer.")
        self.empty_label.setObjectName("inspectorHint")
        self._draft = ("", 5.0, TitleStyle())
        self._initial_size = 96
        self.empty_label.setWordWrap(True)
        layout.addWidget(self.empty_label)
        self.editor = QFrame()
        editor_layout = QVBoxLayout(self.editor)
        editor_layout.setContentsMargins(0, 0, 0, 0)
        editor_layout.setSpacing(6)
        self.restore_button = _restore_button()
        self.restore_button.clicked.connect(self._restore)
        self.text_input = QPlainTextEdit()
        self.text_input.setAccessibleName("Contenu du titre")
        self.text_input.setObjectName("titleContent")
        self.text_input.setPlaceholderText("Votre texte")
        self.text_input.setFixedHeight(68)
        editor_layout.addWidget(self.text_input)
        self.create_row = QWidget()
        buttons = QHBoxLayout(self.create_row)
        buttons.setContentsMargins(0, 0, 0, 0)
        self.add_button = QPushButton("Ajouter au centre")
        self.add_button.setProperty("accent", True)
        self.add_button.clicked.connect(lambda: self.addRequested.emit(*self.draft()))
        self.tool_button = QPushButton("Placer à la souris")
        self.tool_button.setCheckable(True)
        self.tool_button.setToolTip("Activer ou quitter le placement dans le lecteur (T)")
        self.tool_button.clicked.connect(self.toolRequested)
        buttons.addWidget(self.add_button, 1)
        buttons.addWidget(self.tool_button, 1)
        editor_layout.addWidget(self.create_row)
        self.edit_row = QWidget()
        edits = QHBoxLayout(self.edit_row)
        edits.setContentsMargins(0, 0, 0, 0)
        self.new_button = QPushButton("+ Nouveau titre")
        self.new_button.clicked.connect(self.newRequested)
        self.restore_button.setText("Restaurer")
        self.restore_button.setToolTip("Annuler les modifications du titre sélectionné")
        edits.addWidget(self.new_button, 1)
        edits.addWidget(self.restore_button)
        editor_layout.addWidget(self.edit_row)
        self.preset_section = CollapsibleSection("Styles de titre", expanded=False)
        self.preset_library = TitlePresetLibrary()
        self.preset_library.setTitle("")
        self.preset_library.presetApplied.connect(self._apply_preset)
        self.preset_library.saveRequested.connect(
            lambda: self.preset_library.save_current_style(self.style_editor.style_values()))
        self.preset_section.form.addRow(self.preset_library)
        editor_layout.addWidget(self.preset_section)
        # V0.12.5 : plus de case encadrée (trop intrusive). Le titre passe derrière
        # la personne par clic droit sur le titre ou par l’onglet IA ; cet avertissement
        # n’apparaît que si « derrière » est actif sans clip détouré dessous.
        self.behind_subject_hint = QLabel("")
        self.behind_subject_hint.setWordWrap(True)
        self.behind_subject_hint.setObjectName("inspectorHint")
        self.behind_subject_hint.setVisible(False)
        editor_layout.addWidget(self.behind_subject_hint)

        self.style_editor = TitleStyleEditor()
        self.style_editor.changed.connect(self._schedule)
        basic = self.style_editor.basic_section.form
        self.duration_input = QDoubleSpinBox()
        self.duration_input.setRange(0.04, 3600)
        self.duration_input.setDecimals(2)
        self.duration_input.setSuffix(" s")
        self.duration_input.setValue(5.0)
        basic.addRow("Durée", self.duration_input)
        editor_layout.addWidget(self.style_editor)
        self.font_input = self.style_editor.font_input
        self.size_input = self.style_editor.size_input
        self.bold_button = self.style_editor.bold_button
        self.italic_button = self.style_editor.italic_button
        self.align_input = self.style_editor.align_input

        # -- Position & animation (simple level) --------------------------
        self.position_section = CollapsibleSection(
            "Position et animation", "placement, taille, rotation, opacité", expanded=False
        )
        form = self.position_section.form
        form.addRow(self._build_keyframe_bar())
        form.addRow("Placement", self._build_placement_grid())
        self.position_x = self._spin(-100, 100, " %", 1, 1)
        self.position_x.setToolTip("0 % = centre · −50 % = bord gauche · +50 % = bord droit")
        self.position_y = self._spin(-100, 100, " %", 1, 1)
        self.position_y.setToolTip("0 % = centre · −50 % = bord haut · +50 % = bord bas")
        form.addRow("Horizontal", self._animated_row("position_x", self.position_x))
        form.addRow("Vertical", self._animated_row("position_y", self.position_y))
        self.scale_input = self._spin(1, TITLE_SCALE_MAX_PERCENT, " %", 0, 5)
        form.addRow("Taille", self._animated_row("scale_percent", self.scale_input))
        self.rotation_input = self._spin(-180, 180, " °", 0, 5)
        form.addRow("Rotation", self._animated_row("rotation_degrees", self.rotation_input))
        self.opacity_input = self._spin(0, 100, " %", 0, 5)
        form.addRow("Opacité", self._animated_row("opacity_percent", self.opacity_input))
        editor_layout.addWidget(self.position_section)

        # -- Advanced transforms -------------------------------------------
        self.transform_section = CollapsibleSection(
            "Transformations avancées", "étirement, masque, flou", expanded=False
        )
        form = self.transform_section.form
        self.scale_x_input = self._spin(1, TITLE_SCALE_MAX_PERCENT, " %", 0, 5)
        self.scale_y_input = self._spin(1, TITLE_SCALE_MAX_PERCENT, " %", 0, 5)
        form.addRow("Étirer en largeur", self._animated_row("scale_x_percent", self.scale_x_input))
        form.addRow("Étirer en hauteur", self._animated_row("scale_y_percent", self.scale_y_input))
        self.crop_left_input = self._spin(0, 99, " %", 0, 5)
        self.crop_right_input = self._spin(0, 99, " %", 0, 5)
        self.crop_left_input.setToolTip("Cache le texte depuis la gauche (utile pour un effet de révélation)")
        self.crop_right_input.setToolTip("Cache le texte depuis la droite")
        form.addRow("Masquer à gauche", self._animated_row("crop_left_percent", self.crop_left_input))
        form.addRow("Masquer à droite", self._animated_row("crop_right_percent", self.crop_right_input))
        self.directional_blur_input = self._spin(0, 100, " %", 0, 5)
        self.directional_blur_input.setToolTip("Flou de mouvement : 0 % = net · 100 % = très flou")
        self.directional_blur_angle_input = self._spin(-180, 180, " °", 0, 15)
        self.directional_blur_angle_input.setToolTip("0° = flou horizontal · 90° = flou vertical")
        form.addRow("Flou de mouvement", self._animated_row("directional_blur_px", self.directional_blur_input))
        form.addRow("Sens du flou", self._animated_row("directional_blur_angle_degrees", self.directional_blur_angle_input))
        editor_layout.addWidget(self.transform_section)

        # La page Animations réutilise cette instance et ces signaux.
        self.animation_editor = TitleAnimationEditor(self)
        self.animation_editor.setVisible(False)
        self.animation_editor.animationChanged.connect(self._set_animation)
        self.animation_editor.animationRemoved.connect(self._remove_animation)

        self.delete_button = QPushButton("Supprimer le titre")
        self.delete_button.clicked.connect(self._delete)
        editor_layout.addWidget(self.delete_button)
        layout.addWidget(self.editor)
        self._simple_mode = False
        layout.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(content)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)
        self.text_input.textChanged.connect(self._schedule)
        self.duration_input.valueChanged.connect(self._schedule)
        for control in self._property_controls.values():
            control.valueChanged.connect(self._schedule)
        self.scroll = scroll
        self.set_title(None, None)

    def draft(self) -> tuple[str, dict[str, object]]:
        return self.text_input.toPlainText().strip() or "Votre texte", {
            "duration_us": round(self.duration_input.value() * 1_000_000),
            "style": self.style_editor.style_values(),
        }

    def set_tool_active(self, active: bool) -> None:
        self.tool_button.setChecked(active)
        self.tool_button.setText("Annuler le placement" if active else "Placer à la souris")

    def _apply_preset(self, raw_style: object) -> None:
        if not isinstance(raw_style, dict):
            return
        self._timer.stop()
        self._updating = True
        try:
            self.style_editor.load_style(TitleStyle.from_dict(raw_style))
        finally:
            self._updating = False
        self._commit()

    # -- construction helpers ---------------------------------------------

    @staticmethod
    def _spin(minimum: float, maximum: float, suffix: str, decimals: int, step: float) -> QDoubleSpinBox:
        spin = QDoubleSpinBox()
        spin.setRange(minimum, maximum)
        spin.setSuffix(suffix)
        spin.setDecimals(decimals)
        spin.setSingleStep(step)
        spin.setKeyboardTracking(False)
        return spin

    def set_simple_mode(self, simple: bool) -> None:
        """V0.14.2 : en mode Simple, les transformations avancées et la section
        « Avancés » du style sont cachées ; Position et animation reste."""

        self._simple_mode = bool(simple)
        self.transform_section.setVisible(bool(self.title_id) and not self._simple_mode)
        advanced = getattr(self.style_editor, "advanced_section", None)
        if advanced is not None:
            advanced.setVisible(not self._simple_mode)

    def _build_keyframe_bar(self) -> QWidget:
        box = QFrame()
        box.setObjectName("titleKeyframeBar")
        box.setStyleSheet(
            "QFrame#titleKeyframeBar { background:#121923; border:1px solid #2d394b;"
            "border-radius:6px; }"
        )
        layout = QVBoxLayout(box)
        layout.setContentsMargins(7, 7, 7, 7)
        layout.setSpacing(5)
        self.keyframe_status = QLabel()
        self.keyframe_status.setWordWrap(True)
        self.keyframe_status.setStyleSheet("font-weight:600;color:#c9d4e5;")
        layout.addWidget(self.keyframe_status)
        row = QHBoxLayout()
        row.setSpacing(4)
        self.keyframe_previous_button = QPushButton("◀")
        self.keyframe_previous_button.setFixedWidth(30)
        self.keyframe_previous_button.setToolTip("Aller au point précédent")
        self.keyframe_add_button = QPushButton("◆  Ajouter un point")
        self.keyframe_add_button.setToolTip(
            "Mémorise la position, la taille, la rotation et l’opacité "
            "à la tête de lecture"
        )
        self.keyframe_next_button = QPushButton("▶")
        self.keyframe_next_button.setFixedWidth(30)
        self.keyframe_next_button.setToolTip("Aller au point suivant")
        self.keyframe_remove_button = QPushButton("−")
        self.keyframe_remove_button.setFixedWidth(30)
        self.keyframe_remove_button.setToolTip("Supprimer le point placé à la tête de lecture")
        row.addWidget(self.keyframe_previous_button)
        row.addWidget(self.keyframe_add_button, 1)
        row.addWidget(self.keyframe_next_button)
        row.addWidget(self.keyframe_remove_button)
        layout.addLayout(row)
        row2 = QHBoxLayout()
        row2.setSpacing(4)
        self.interpolation_input = QComboBox()
        self.interpolation_input.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        for label, value in _INTERPOLATION_CHOICES:
            self.interpolation_input.addItem(label, value)
        self.interpolation_input.setToolTip("Façon d’aller de ce point au suivant")
        self.keyframe_clear_button = QPushButton("Tout effacer")
        self.keyframe_clear_button.setToolTip(
            "Supprime toute l’animation manuelle et garde l’état affiché"
        )
        row2.addWidget(self.interpolation_input, 1)
        row2.addWidget(self.keyframe_clear_button)
        layout.addLayout(row2)
        self.keyframe_help = QLabel(
            "1. Placez la tête de lecture et cliquez « Ajouter un point ».\n"
            "2. Avancez, puis déplacez le titre dans le lecteur ou changez une "
            "valeur : un nouveau point est créé automatiquement."
        )
        self.keyframe_help.setWordWrap(True)
        self.keyframe_help.setStyleSheet("color:#8796ad;font-size:10px;")
        layout.addWidget(self.keyframe_help)
        self.keyframe_previous_button.clicked.connect(lambda: self._seek_keyframe(-1))
        self.keyframe_next_button.clicked.connect(lambda: self._seek_keyframe(1))
        self.keyframe_add_button.clicked.connect(self._add_keyframe_point)
        self.keyframe_remove_button.clicked.connect(self._remove_keyframe_point)
        self.keyframe_clear_button.clicked.connect(self._clear_keyframes)
        self.interpolation_input.currentIndexChanged.connect(
            self._change_keyframe_interpolation
        )
        return box

    def _build_placement_grid(self) -> QWidget:
        grid_widget = QWidget()
        grid = QGridLayout(grid_widget)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(3)
        glyphs = (("↖", "↑", "↗"), ("←", "●", "→"), ("↙", "↓", "↘"))
        names = (
            ("Haut gauche", "Haut", "Haut droite"),
            ("Gauche", "Centre", "Droite"),
            ("Bas gauche", "Bas", "Bas droite"),
        )
        for row in range(3):
            for column in range(3):
                button = QToolButton()
                button.setText(glyphs[row][column])
                button.setToolTip(names[row][column])
                button.setFixedSize(30, 24)
                button.clicked.connect(
                    lambda _checked=False, r=row, c=column: self._place(c - 1, r - 1)
                )
                grid.addWidget(button, row, column)
        grid.setColumnStretch(3, 1)
        return grid_widget

    def _place(self, horizontal: int, vertical: int) -> None:
        # Inside the 80 % title-safe area, whatever the sequence format.
        if self._title() is None:
            return
        self.position_x.setValue(horizontal * 30.0)
        self.position_y.setValue(vertical * 35.0)
        self._dirty_animation_properties.update({"position_x", "position_y"})
        self._timer.start()
        self.flush_pending()

    def _animated_row(self, property_name: str, control: QDoubleSpinBox) -> QWidget:
        container = QWidget()
        row = QHBoxLayout(container)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        button = QToolButton()
        button.setText("◇")
        button.setFixedWidth(28)
        button.setToolTip(
            "Point d’animation pour cette seule valeur à la tête de lecture "
            "(◆ = un point existe ici)"
        )
        button.clicked.connect(
            lambda _checked=False, name=property_name: self._toggle_keyframe(name)
        )
        row.addWidget(control, 1)
        row.addWidget(button)
        self._keyframe_buttons[property_name] = button
        self._property_controls[property_name] = control
        return container

    # -- unit conversion ----------------------------------------------------

    def _frame_size(self) -> tuple[float, float]:
        if self.project is None:
            return 1920.0, 1080.0
        return (
            float(max(1, self.project.settings.width)),
            float(max(1, self.project.settings.height)),
        )

    def _display_value(self, property_name: str, model_value: float) -> float:
        width, height = self._frame_size()
        if property_name == "position_x":
            return model_value / width * 100.0
        if property_name == "position_y":
            return model_value / height * 100.0
        if property_name == "directional_blur_px":
            return model_value / 1.28
        return model_value

    def _model_value(self, property_name: str, display_value: float) -> float:
        width, height = self._frame_size()
        if property_name == "position_x":
            return round(display_value / 100.0 * width, 3)
        if property_name == "position_y":
            return round(display_value / 100.0 * height, 3)
        if property_name == "directional_blur_px":
            return round(display_value * 1.28, 3)
        return float(display_value)

    # -- state ---------------------------------------------------------------

    def _title(self) -> TitleClip | None:
        if self.project is None or not self.title_id:
            return None
        index = self.project.timeline.title_clip_index(self.title_id)
        return self.project.timeline.title_clips[index] if index >= 0 else None

    def set_title(self, project: Project | None, title_id: str | None) -> None:
        next_title_id = str(title_id) if title_id else None
        if self.title_id and self._timer.isActive():
            current_still_exists = (
                project is not None
                and project.timeline.title_clip_index(self.title_id) >= 0
            )
            if current_still_exists:
                # A refresh of the same selection must not overwrite text
                # typed during the debounce window.
                self.flush_pending()
            else:
                # The object was removed outside the inspector: never emit a
                # stale edit for an identifier that no longer exists.
                self.cancel_pending(self.title_id)
        previous = self.title_id
        if not previous and next_title_id:
            self._draft = (self.text_input.toPlainText(), self.duration_input.value(),
                           TitleStyle.from_dict(self.style_editor.style_values()))
        self.project = project
        self.title_id = next_title_id
        title = self._title()
        if title is None:
            self.title_id = None
        self._updating = True
        try:
            if previous != self.title_id:
                self.scroll.verticalScrollBar().setValue(0)
                self._dirty_animation_properties.clear()
            editing = title is not None
            self.empty_label.setVisible(not editing)
            self.create_row.setVisible(not editing)
            self.edit_row.setVisible(editing)
            self.delete_button.setVisible(editing)
            self.position_section.setVisible(editing)
            self.transform_section.setVisible(editing and not self._simple_mode)
            remember_original_title(title)
            self.restore_button.setEnabled(title_has_changes(title))
            if title is None:
                self.behind_subject_hint.hide()
                if previous:
                    text, seconds, style = self._draft
                    self.text_input.setPlainText(text)
                    self.duration_input.setValue(seconds)
                    self.style_editor.load_style(style)
                if (project and not self.text_input.toPlainText()
                        and self.style_editor.size_input.value() == self._initial_size):
                    # Rester dans la zone lisible en 480p ou 720p. Ne jamais
                    # redimensionner un titre existant ou un brouillon saisi.
                    side = min(project.settings.width, project.settings.height)
                    self._initial_size = max(12, min(96, round(side * 96 / 1080)))
                    self.style_editor.size_input.setValue(self._initial_size)
                self.animation_editor.set_title(None)
                return
            if self.text_input.toPlainText() != title.text:
                self.text_input.setPlainText(title.text)
            self.style_editor.load_style(title.style)
            self.duration_input.setValue(title.duration_us / 1_000_000)
            for property_name, control in self._property_controls.items():
                control.setValue(
                    self._display_value(property_name, float(getattr(title, property_name)))
                )
            self.animation_editor.set_title(title)
            self._update_behind_hint(title)
        finally:
            self._updating = False
        self.set_playhead_position(self._playhead_position_us)

    def _update_behind_hint(self, title: TitleClip) -> None:
        text = ""
        if title.behind_subject and self.project is not None:
            from cuvio.engines.subject_layer import subject_sources

            if not subject_sources(self.project, [title]):
                text = ("Aucun clip détouré sous ce titre : détoure d’abord la personne "
                        "(onglet IA › Détourage, « Fond d’origine »).")
        self.behind_subject_hint.setText(text)
        self.behind_subject_hint.setVisible(bool(text))

    def _frame_us(self) -> float:
        if self.project is None:
            return 1_000_000 / 30
        settings = self.project.settings
        return 1_000_000 * settings.fps_denominator / max(1, settings.fps_numerator)

    def _relative_frame_time(self, title: TitleClip) -> int:
        frame_us = self._frame_us()
        relative = max(
            0,
            min(self._playhead_position_us - title.timeline_start_us, title.duration_us),
        )
        return max(0, min(round(round(relative / frame_us) * frame_us), title.duration_us))

    def _playhead_inside(self, title: TitleClip) -> bool:
        return title.timeline_start_us <= self._playhead_position_us <= title.timeline_end_us

    def set_playhead_position(self, position_us: int) -> None:
        self._playhead_position_us = max(0, int(position_us))
        title = self._title()
        if title is None:
            self.interpolation_input.setEnabled(False)
            return
        relative_time = self._relative_frame_time(title)
        self._updating = True
        try:
            for property_name, control in self._property_controls.items():
                if not control.hasFocus():
                    control.setValue(
                        self._display_value(
                            property_name,
                            title.property_value_at(
                                property_name, title.timeline_start_us + relative_time
                            ),
                        )
                    )
                exact = any(
                    item.time_us == relative_time
                    for item in title.keyframes_for(property_name)
                )
                animated = title.has_property_animation(property_name)
                button = self._keyframe_buttons[property_name]
                button.setText("◆" if exact else "◇")
                button.setStyleSheet(
                    "color:#4f8cff;font-weight:700;" if animated else "color:#8796ad;"
                )
            self._refresh_keyframe_bar(title, relative_time)
        finally:
            self._updating = False

    def _refresh_keyframe_bar(self, title: TitleClip, relative_time: int) -> None:
        times = title.keyframe_times
        inside = self._playhead_inside(title)
        here = relative_time in times
        if not times:
            status = "Pas d’animation manuelle"
        else:
            count = len(times)
            status = f"Animation manuelle : {count} point{'s' if count > 1 else ''}"
            if here and inside:
                status += f" · ◆ point ici ({relative_time / 1_000_000:.2f} s)"
        if not inside:
            status += "\nPlacez la tête de lecture sur le titre pour ajouter un point."
        self.keyframe_status.setText(status)
        self.keyframe_add_button.setEnabled(inside)
        self.keyframe_add_button.setText(
            "◆  Mettre à jour le point" if here and inside else "◆  Ajouter un point"
        )
        self.keyframe_remove_button.setEnabled(here and inside)
        self.keyframe_clear_button.setEnabled(bool(times))
        tolerance = self._frame_us() / 2
        self.keyframe_previous_button.setEnabled(
            any(t < relative_time - tolerance for t in times) or (not inside and bool(times))
        )
        self.keyframe_next_button.setEnabled(
            any(t > relative_time + tolerance for t in times) or (not inside and bool(times))
        )
        keyframes_here = [
            item
            for name in TITLE_ANIMATABLE_PROPERTIES
            for item in title.keyframes_for(name)
            if item.time_us == relative_time
        ]
        self.interpolation_input.setEnabled(bool(keyframes_here) and inside)
        if keyframes_here:
            from cuvio.core.keyframes import select_interpolation

            blocked = self.interpolation_input.blockSignals(True)
            try:
                select_interpolation(self.interpolation_input, keyframes_here[0].interpolation)
            finally:
                self.interpolation_input.blockSignals(blocked)

    # -- keyframe actions -----------------------------------------------------

    def _current_model_values(self, names) -> dict[str, float]:
        return {
            name: self._model_value(name, float(self._property_controls[name].value()))
            for name in names
        }

    def _add_keyframe_point(self) -> None:
        title = self._title()
        if title is None or not self._playhead_inside(title):
            return
        values = self._current_model_values(MAIN_KEYFRAME_PROPERTIES)
        self._dirty_animation_properties.difference_update(MAIN_KEYFRAME_PROPERTIES)
        self.flush_pending()
        self.keyframePointRequested.emit(title.id, self._playhead_position_us, values)

    def _remove_keyframe_point(self) -> None:
        title = self._title()
        if title is None or not self._playhead_inside(title):
            return
        self.flush_pending()
        self.keyframePointRemoveRequested.emit(title.id, self._playhead_position_us)

    def _clear_keyframes(self) -> None:
        title = self._title()
        if title is None or not title.keyframe_times:
            return
        self.flush_pending()
        values = self._current_model_values(
            name for name in self._property_controls if title.has_property_animation(name)
        )
        self.keyframesClearRequested.emit(title.id, values)

    def _seek_keyframe(self, direction: int) -> None:
        title = self._title()
        if title is None:
            return
        times = title.keyframe_times
        if not times:
            return
        self.flush_pending()
        if not self._playhead_inside(title):
            target = times[0] if direction > 0 else times[-1]
        else:
            relative = self._relative_frame_time(title)
            tolerance = self._frame_us() / 2
            candidates = (
                [t for t in times if t > relative + tolerance]
                if direction > 0
                else [t for t in times if t < relative - tolerance]
            )
            if not candidates:
                return
            target = candidates[0] if direction > 0 else candidates[-1]
        self.seekRequested.emit(title.timeline_start_us + target)

    def _toggle_keyframe(self, property_name: str) -> None:
        title = self._title()
        control = self._property_controls.get(property_name)
        if title is None or control is None:
            return
        if not self._playhead_inside(title):
            self.keyframe_status.setText(
                "Placez d’abord la tête de lecture sur le titre."
            )
            return
        value = self._model_value(property_name, float(control.value()))
        if self._timer.isActive():
            # Commit text/style and other changed properties first, but keep
            # this value for the explicit keyframe operation below.
            self._dirty_animation_properties.discard(property_name)
            self.flush_pending()
        self._active_animation_property = property_name
        self.propertyKeyframeToggleRequested.emit(
            title.id,
            property_name,
            self._playhead_position_us,
            value,
        )

    def _change_keyframe_interpolation(self, _index: int) -> None:
        if self._updating:
            return
        title = self._title()
        if title is None or not self._playhead_inside(title):
            return
        self.keyframePointInterpolationRequested.emit(
            title.id,
            self._playhead_position_us,
            str(self.interpolation_input.currentData() or "smooth"),
        )

    def _set_animation(
        self, category: str, effect_id: str, duration_frames: int, parameters: object
    ) -> None:
        if self.title_id:
            self.flush_pending()
            self.animationSetRequested.emit(
                self.title_id, category, effect_id, duration_frames, parameters
            )

    def _remove_animation(self, category: str) -> None:
        if self.title_id:
            self.flush_pending()
            self.animationRemoveRequested.emit(self.title_id, category)

    # -- editing ---------------------------------------------------------------

    def focus_text(self) -> None:
        self.text_input.setFocus()
        self.text_input.selectAll()

    def flush_pending(self) -> None:
        if not self._timer.isActive() or not self.title_id:
            return
        self._timer.stop()
        self._commit()

    def cancel_pending(self, title_id: str | None = None) -> None:
        if title_id is None or self.title_id == str(title_id):
            self._timer.stop()

    def _restore(self) -> None:
        original = original_title_state(self.title_id)
        if original is None or not self.title_id:
            return
        # Pending edits would be applied on top of the restored state.
        self._timer.stop()
        self._dirty_animation_properties.clear()
        self.restoreRequested.emit(self.title_id, dict(original))

    def _schedule(self, *_args) -> None:
        if not self._updating and self.title_id:
            sender = self.sender()
            for property_name, control in self._property_controls.items():
                if sender is control:
                    self._dirty_animation_properties.add(property_name)
                    break
            self._timer.start()

    def _commit(self) -> None:
        if not self.title_id or self._updating:
            return
        values: dict[str, object] = {
            "text": self.text_input.toPlainText(),
            "duration_us": round(self.duration_input.value() * 1_000_000),
            "style": self.style_editor.style_values(),
        }
        for property_name in self._dirty_animation_properties:
            values[property_name] = self._model_value(
                property_name, float(self._property_controls[property_name].value())
            )
        self._dirty_animation_properties.clear()
        self.changeRequested.emit(self.title_id, values)

    def _delete(self) -> None:
        if self.title_id:
            self.deleteRequested.emit(self.title_id)
