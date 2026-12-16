"""Simplified title style editor shared by the left panel and the inspector.

The model keeps storing pixel values (``TitleStyle``) so projects, presets,
the native renderer and the export stay unchanged.  The interface instead
shows intensities relative to the text size (0–100 %): « Épaisseur 30 % »
always looks the same whatever the font size, and nobody has to guess how
many pixels a shadow needs.

Controls are grouped in three levels:

* Basiques — police, taille, style, alignement, couleur, casse ;
* Simples  — contour, ombre, fond ;
* Avancé   — mise en page, dégradé, second contour, relief, lueur, ligne.
"""
from __future__ import annotations

from math import atan2, cos, degrees, hypot, radians, sin

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QColorDialog, QComboBox, QFontComboBox, QFormLayout,
    QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QSlider, QSpinBox,
    QToolButton, QVBoxLayout, QWidget,
)

from cuvio.core.models import TitleStyle


# ---------------------------------------------------------------------------
# Small building blocks


def rgba_list(color: QColor, alpha: float | None = None) -> list[float]:
    value = color.alphaF() if alpha is None else alpha
    return [color.redF(), color.greenF(), color.blueF(), max(0.0, min(1.0, value))]


def paint_color_button(button: QPushButton, color: QColor) -> None:
    suffix = f" · {round(color.alphaF() * 100)} %" if color.alphaF() < 0.999 else ""
    button.setText(color.name().upper() + suffix)
    foreground = "#131118" if color.lightnessF() > 0.62 else "white"
    button.setStyleSheet(
        f"QPushButton {{ background: {color.name()}; color: {foreground}; "
        "border: 1px solid #667187; border-radius:4px; padding:3px 6px; }"
    )


class CollapsibleSection(QWidget):
    """Header button + body; the body hides when the section is folded."""

    toggled = Signal(bool)

    def __init__(
        self,
        title: str,
        subtitle: str = "",
        *,
        expanded: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._title = title
        self._subtitle = subtitle
        self.header = QToolButton()
        self.header.setCheckable(True)
        self.header.setChecked(expanded)
        self.header.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.header.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.header.setStyleSheet(
            "QToolButton { text-align:left; padding:7px 8px; font-weight:700;"
            "color:#e8eef8; background:#1f1932; border:1px solid #362e4f;"
            "border-radius:5px; }"
            "QToolButton:checked { background:#2c204f; border-color:#7a4fc4; }"
        )
        self.body = QFrame()
        self.body.setObjectName("collapsibleBody")
        self.body.setStyleSheet(
            "QFrame#collapsibleBody { border:1px solid #2d2543; border-top:0;"
            "border-bottom-left-radius:5px; border-bottom-right-radius:5px; }"
        )
        self.form = QFormLayout(self.body)
        self.form.setContentsMargins(8, 8, 8, 8)
        self.form.setHorizontalSpacing(8)
        self.form.setVerticalSpacing(6)
        self.form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.header)
        layout.addWidget(self.body)
        self.header.toggled.connect(self._apply)
        self._apply(expanded)

    def _apply(self, expanded: bool) -> None:
        arrow = "▾" if expanded else "▸"
        self.header.setText(f"{arrow}  {self._title}")
        self.header.setToolTip(self._subtitle)
        self.body.setVisible(expanded)
        self.toggled.emit(expanded)

    def is_expanded(self) -> bool:
        return self.header.isChecked()

    def set_expanded(self, expanded: bool) -> None:
        self.header.setChecked(expanded)


def _word_scale(value: int) -> str:
    if value <= 0:
        return "Aucun"
    if value < 25:
        return "Léger"
    if value < 55:
        return "Moyen"
    if value < 85:
        return "Fort"
    return "Très fort"


class LevelSlider(QWidget):
    """Horizontal slider with a readable value: « Moyen · 40 % »."""

    valueChanged = Signal(int)

    def __init__(
        self,
        minimum: int = 0,
        maximum: int = 100,
        *,
        formatter=None,
        tooltip: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._formatter = formatter or (lambda v: f"{_word_scale(v)} · {v} %")
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(minimum, maximum)
        self.slider.setSingleStep(1)
        self.slider.setPageStep(10)
        self.label = QLabel()
        self.label.setMinimumWidth(92)
        self.label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.label.setStyleSheet("color:#c9d4e5;")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addWidget(self.slider, 1)
        layout.addWidget(self.label)
        if tooltip:
            self.setToolTip(tooltip)
        self.slider.valueChanged.connect(self._changed)
        self._changed(self.slider.value(), emit=False)

    def _changed(self, value: int, emit: bool = True) -> None:
        self.label.setText(self._formatter(int(value)))
        if emit:
            self.valueChanged.emit(int(value))

    def value(self) -> int:
        return int(self.slider.value())

    def setValue(self, value: float) -> None:  # noqa: N802 - Qt naming
        self.slider.setValue(int(round(value)))
        self.label.setText(self._formatter(self.slider.value()))


# Direction choices shared by the shadow and the 3D relief.
_DIRECTIONS = (
    ("↘  Bas droite", 45.0),
    ("↓  Bas", 90.0),
    ("↙  Bas gauche", 135.0),
    ("←  Gauche", 180.0),
    ("↖  Haut gauche", -135.0),
    ("↑  Haut", -90.0),
    ("↗  Haut droite", -45.0),
    ("→  Droite", 0.0),
)


def _direction_combo() -> QComboBox:
    combo = QComboBox()
    for label, angle in _DIRECTIONS:
        combo.addItem(label, angle)
    return combo


def _nearest_direction_index(angle: float) -> int:
    best, best_distance = 0, 1e9
    for index, (_label, candidate) in enumerate(_DIRECTIONS):
        distance = abs(((angle - candidate) + 180.0) % 360.0 - 180.0)
        if distance < best_distance:
            best, best_distance = index, distance
    return best


# Pixel value represented by 100 % for each relative control, as a fraction
# of the font size.  Example: outline 100 % = 15 % of the text height.
RELATIVE_SCALES: dict[str, float] = {
    "outline": 0.15,
    "shadow_distance": 0.30,
    "shadow_softness": 0.40,
    "background_margin": 0.80,
    "background_radius": 0.60,
    "letter_spacing": 0.50,
    "secondary_outline": 0.30,
    "extrusion": 0.50,
    "glow": 0.50,
    "line_width": 0.15,
    "line_offset": 1.00,
}

_PIXEL_LIMITS: dict[str, tuple[float, float]] = {
    "outline": (0.0, 64.0),
    "shadow_distance": (0.0, 500.0),
    "shadow_softness": (0.0, 128.0),
    "background_margin": (0.0, 500.0),
    "background_radius": (0.0, 500.0),
    "letter_spacing": (-50.0, 200.0),
    "secondary_outline": (0.0, 128.0),
    "extrusion": (0.0, 256.0),
    "glow": (0.0, 256.0),
    "line_width": (1.0, 128.0),
    "line_offset": (-256.0, 256.0),
}


def level_to_px(key: str, level: float, font_size_px: float) -> float:
    low, high = _PIXEL_LIMITS[key]
    value = float(level) / 100.0 * max(4.0, float(font_size_px)) * RELATIVE_SCALES[key]
    return round(max(low, min(high, value)), 3)


def px_to_level(key: str, value_px: float, font_size_px: float) -> float:
    reference = max(4.0, float(font_size_px)) * RELATIVE_SCALES[key]
    return float(value_px) / reference * 100.0 if reference > 0 else 0.0


# ---------------------------------------------------------------------------
# The editor


class TitleStyleEditor(QWidget):
    """All typographic and visual style controls of a title."""

    changed = Signal()

    _ENABLE_DEFAULT_ALPHA = {
        "outline": 1.0,
        "shadow": 0.6,
        "background": 0.75,
        "secondary_outline": 1.0,
        "extrusion": 1.0,
        "glow": 0.8,
    }

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._loading = False
        # Exact pixel values of the loaded style.  A value is recomputed only
        # when its own control (or the font size) changes, so editing one
        # setting never rounds the others.
        self._px: dict[str, float] = {}
        self._shadow_xy = (0.0, 0.0)
        self._extrusion_angle = 45.0
        self._colors: dict[str, QColor] = {
            "fill": QColor("#ffffff"),
            "outline": QColor(0, 0, 0, 255),
            "shadow": QColor(0, 0, 0, 153),
            "background": QColor(0, 0, 0, 191),
            "gradient": QColor("#ffffff"),
            "secondary_outline": QColor(0, 0, 0, 255),
            "extrusion": QColor(0, 0, 0, 255),
            "glow": QColor(255, 255, 255, 204),
            "line": QColor("#ffffff"),
        }
        self._color_buttons: dict[str, QPushButton] = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self.basic_section = CollapsibleSection("Police et couleur", "police, taille, couleur")
        self.simple_section = CollapsibleSection("Contour, ombre et fond")
        self.advanced_section = CollapsibleSection(
            "Avancé", "espacement, dégradé, relief, lueur, ligne", expanded=False
        )
        for section in (self.basic_section, self.simple_section, self.advanced_section):
            layout.addWidget(section)

        self._build_basic(self.basic_section.form)
        self._build_simple(self.simple_section.form)
        self._build_advanced(self.advanced_section.form)
        self._refresh_visibility()

    # -- construction -----------------------------------------------------

    def _color_button(self, key: str, title: str) -> QPushButton:
        button = QPushButton()
        button.setMinimumHeight(26)
        paint_color_button(button, self._colors[key])
        button.clicked.connect(
            lambda _checked=False, name=key, caption=title: self._choose_color(name, caption)
        )
        self._color_buttons[key] = button
        return button

    def _level(self, key: str, tooltip: str, minimum: int = 0, maximum: int = 100,
               formatter=None) -> LevelSlider:
        slider = LevelSlider(minimum, maximum, formatter=formatter, tooltip=tooltip)
        slider.valueChanged.connect(
            lambda value, name=key: self._level_changed(name, value)
        )
        return slider

    @staticmethod
    def _hint(text: str) -> QLabel:
        label = QLabel(text)
        label.setWordWrap(True)
        label.setStyleSheet("color:#8796ad;font-size:10px;")
        return label

    def _build_basic(self, form: QFormLayout) -> None:
        self.font_input = QFontComboBox()
        self.font_input.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.font_input.setCurrentFont(QFont("Segoe UI"))
        form.addRow("Police", self.font_input)

        size_row = QWidget()
        size_layout = QHBoxLayout(size_row)
        size_layout.setContentsMargins(0, 0, 0, 0)
        size_layout.setSpacing(6)
        self.size_slider = QSlider(Qt.Orientation.Horizontal)
        self.size_slider.setRange(12, 300)
        self.size_input = QSpinBox()
        self.size_input.setRange(4, 1000)
        self.size_input.setValue(96)
        self.size_input.setToolTip(
            "Hauteur du texte. 96 = taille standard d’un titre en 1080p."
        )
        size_layout.addWidget(self.size_slider, 1)
        size_layout.addWidget(self.size_input)
        form.addRow("Taille", size_row)
        self.size_slider.setValue(96)
        self.size_slider.valueChanged.connect(self._size_slider_moved)
        self.size_input.valueChanged.connect(self._size_changed)

        style_row = QWidget()
        style_layout = QHBoxLayout(style_row)
        style_layout.setContentsMargins(0, 0, 0, 0)
        style_layout.setSpacing(4)
        self.bold_button = QToolButton()
        self.bold_button.setText("G")
        self.bold_button.setToolTip("Gras")
        self.bold_button.setCheckable(True)
        bold_font = self.bold_button.font()
        bold_font.setBold(True)
        self.bold_button.setFont(bold_font)
        self.italic_button = QToolButton()
        self.italic_button.setText("I")
        self.italic_button.setToolTip("Italique")
        self.italic_button.setCheckable(True)
        italic_font = self.italic_button.font()
        italic_font.setItalic(True)
        self.italic_button.setFont(italic_font)
        style_layout.addWidget(self.bold_button)
        style_layout.addWidget(self.italic_button)
        style_layout.addSpacing(10)
        self.align_group = QButtonGroup(self)
        self.align_group.setExclusive(True)
        self.align_buttons: dict[str, QToolButton] = {}
        for value, glyph, tip in (
            ("left", "⇤", "Aligner à gauche"),
            ("center", "≡", "Centrer"),
            ("right", "⇥", "Aligner à droite"),
        ):
            button = QToolButton()
            button.setText(glyph)
            button.setToolTip(tip)
            button.setCheckable(True)
            button.setMinimumWidth(30)
            self.align_group.addButton(button)
            self.align_buttons[value] = button
            style_layout.addWidget(button)
        self.align_buttons["center"].setChecked(True)
        style_layout.addStretch(1)
        form.addRow("Style", style_row)
        # Compatibility with the former combo-box API.
        self.align_input = _AlignmentAdapter(self.align_buttons)

        form.addRow("Couleur", self._color_button("fill", "Couleur du texte"))

        self.text_case = QComboBox()
        self.text_case.addItem("Normal", "normal")
        self.text_case.addItem("MAJUSCULES", "uppercase")
        self.text_case.addItem("minuscules", "lowercase")
        form.addRow("Casse", self.text_case)

        self.font_input.currentFontChanged.connect(self._emit)
        self.bold_button.toggled.connect(self._emit)
        self.italic_button.toggled.connect(self._emit)
        self.align_group.buttonToggled.connect(
            lambda _button, checked: checked and self._emit()
        )
        self.text_case.currentIndexChanged.connect(self._emit)

    def _toggle(self, text: str, key: str) -> QCheckBox:
        box = QCheckBox(text)
        box.setStyleSheet("QCheckBox { font-weight:600; }")
        box.toggled.connect(lambda checked, name=key: self._enable_toggled(name, checked))
        return box

    def _build_simple(self, form: QFormLayout) -> None:
        form.addRow(self._hint(
            "Les intensités suivent la taille du texte : 0 % = aucun effet, "
            "100 % = effet très marqué."
        ))
        # Outline
        self.outline_enabled = self._toggle("Contour", "outline")
        form.addRow(self.outline_enabled)
        self.outline_color_button = self._color_button("outline", "Couleur du contour")
        self.outline_level = self._level(
            "outline", "Épaisseur du contour autour des lettres"
        )
        self._outline_rows = [
            self._add_row(form, "Couleur", self.outline_color_button),
            self._add_row(form, "Épaisseur", self.outline_level),
        ]
        # Shadow
        self.shadow_enabled = self._toggle("Ombre", "shadow")
        form.addRow(self.shadow_enabled)
        self.shadow_color_button = self._color_button("shadow", "Couleur de l’ombre")
        self.shadow_direction = _direction_combo()
        self.shadow_direction.currentIndexChanged.connect(self._shadow_geometry_changed)
        self.shadow_distance = self._level(
            "shadow_distance", "Distance entre le texte et son ombre"
        )
        self.shadow_softness = self._level(
            "shadow_softness",
            "0 % = ombre nette · 100 % = ombre très diffuse",
            formatter=lambda v: "Nette" if v <= 0 else f"{_word_scale(v)} · {v} %",
        )
        self._shadow_rows = [
            self._add_row(form, "Couleur", self.shadow_color_button),
            self._add_row(form, "Direction", self.shadow_direction),
            self._add_row(form, "Distance", self.shadow_distance),
            self._add_row(form, "Douceur", self.shadow_softness),
        ]
        # Background box
        self.background_enabled = self._toggle("Fond derrière le texte", "background")
        form.addRow(self.background_enabled)
        self.background_color_button = self._color_button(
            "background", "Couleur du fond"
        )
        self.background_margin = self._level(
            "background_margin", "Espace entre le texte et le bord du fond"
        )
        self.background_radius = self._level(
            "background_radius",
            "0 % = coins carrés · 100 % = coins très arrondis",
            formatter=lambda v: "Carrés" if v <= 0 else f"{_word_scale(v)} · {v} %",
        )
        self._background_rows = [
            self._add_row(form, "Couleur", self.background_color_button),
            self._add_row(form, "Marge", self.background_margin),
            self._add_row(form, "Coins arrondis", self.background_radius),
        ]

    def _build_advanced(self, form: QFormLayout) -> None:
        layout_title = QLabel("Mise en page")
        layout_title.setStyleSheet("font-weight:700;color:#aeb9ca;")
        form.addRow(layout_title)
        self.letter_spacing_level = self._level(
            "letter_spacing",
            "Écart entre les lettres (négatif = lettres serrées)",
            -20,
            100,
            formatter=lambda v: "Normal" if v == 0 else (
                f"Serré · {v} %" if v < 0 else f"Large · +{v} %"
            ),
        )
        form.addRow("Espacement", self.letter_spacing_level)
        self.line_spacing_level = LevelSlider(
            50, 300, formatter=lambda v: f"× {v / 100:.2f}",
            tooltip="Écart entre les lignes (× 1,00 = normal)",
        )
        self.line_spacing_level.setValue(100)
        self.line_spacing_level.valueChanged.connect(self._emit)
        form.addRow("Interligne", self.line_spacing_level)
        self.width_level = LevelSlider(
            5, 100, formatter=lambda v: f"{v} % de l’image",
            tooltip="Largeur maximale avant retour à la ligne",
        )
        self.width_level.setValue(80)
        self.width_level.valueChanged.connect(self._emit)
        form.addRow("Largeur max", self.width_level)

        # Gradient
        self.gradient_enabled = QCheckBox("Dégradé à deux couleurs")
        self.gradient_enabled.setStyleSheet("QCheckBox { font-weight:600; }")
        self.gradient_enabled.toggled.connect(self._enable_toggled_simple)
        form.addRow(self.gradient_enabled)
        self.gradient_color_button = self._color_button("gradient", "Seconde couleur")
        self.gradient_angle = QComboBox()
        for label, angle in (
            ("↓  Haut → bas", 90.0), ("→  Gauche → droite", 0.0),
            ("↘  Diagonale", 45.0), ("↗  Diagonale inverse", -45.0),
            ("↑  Bas → haut", -90.0), ("←  Droite → gauche", 180.0),
        ):
            self.gradient_angle.addItem(label, angle)
        self.gradient_angle.currentIndexChanged.connect(self._emit)
        self._gradient_custom_angle: float | None = None
        self._gradient_rows = [
            self._add_row(form, "Couleur 2", self.gradient_color_button),
            self._add_row(form, "Sens", self.gradient_angle),
        ]
        # Second outline
        self.secondary_outline_enabled = self._toggle(
            "Second contour", "secondary_outline"
        )
        form.addRow(self.secondary_outline_enabled)
        self.secondary_outline_color_button = self._color_button(
            "secondary_outline", "Second contour"
        )
        self.secondary_outline_level = self._level(
            "secondary_outline", "Épaisseur du contour extérieur"
        )
        self._secondary_outline_rows = [
            self._add_row(form, "Couleur", self.secondary_outline_color_button),
            self._add_row(form, "Épaisseur", self.secondary_outline_level),
        ]
        # Extrusion
        self.extrusion_enabled = self._toggle("Relief 3D", "extrusion")
        form.addRow(self.extrusion_enabled)
        self.extrusion_color_button = self._color_button("extrusion", "Relief 3D")
        self.extrusion_level = self._level("extrusion", "Profondeur du relief")
        self.extrusion_direction = _direction_combo()
        self.extrusion_direction.currentIndexChanged.connect(self._extrusion_direction_changed)
        self._extrusion_rows = [
            self._add_row(form, "Couleur", self.extrusion_color_button),
            self._add_row(form, "Profondeur", self.extrusion_level),
            self._add_row(form, "Direction", self.extrusion_direction),
        ]
        # Glow
        self.glow_enabled = self._toggle("Lueur", "glow")
        form.addRow(self.glow_enabled)
        self.glow_color_button = self._color_button("glow", "Lueur")
        self.glow_level = self._level("glow", "Taille du halo lumineux")
        self._glow_rows = [
            self._add_row(form, "Couleur", self.glow_color_button),
            self._add_row(form, "Intensité", self.glow_level),
        ]
        # Decorative line
        self.line_enabled = QCheckBox("Ligne décorative")
        self.line_enabled.setStyleSheet("QCheckBox { font-weight:600; }")
        self.line_enabled.toggled.connect(self._enable_toggled_simple)
        form.addRow(self.line_enabled)
        self.line_position = QComboBox()
        for label, value in (
            ("En dessous", "bottom"), ("Au-dessus", "top"),
            ("À gauche", "left"), ("À droite", "right"),
        ):
            self.line_position.addItem(label, value)
        self.line_position.currentIndexChanged.connect(self._emit)
        self.line_color_button = self._color_button("line", "Ligne décorative")
        self.line_width_level = self._level("line_width", "Épaisseur du trait", 1, 100)
        self.line_length_level = LevelSlider(
            5, 200, formatter=lambda v: f"{v} % du texte",
            tooltip="Longueur du trait par rapport au texte",
        )
        self.line_length_level.setValue(100)
        self.line_length_level.valueChanged.connect(self._emit)
        self.line_offset_level = self._level(
            "line_offset", "Écart entre le texte et le trait", -100, 100,
            formatter=lambda v: f"{v:+d} %" if v else "Collée",
        )
        self._line_rows = [
            self._add_row(form, "Position", self.line_position),
            self._add_row(form, "Couleur", self.line_color_button),
            self._add_row(form, "Épaisseur", self.line_width_level),
            self._add_row(form, "Longueur", self.line_length_level),
            self._add_row(form, "Écart", self.line_offset_level),
        ]
        # Defaults matching TitleStyle.
        self._loading = True
        try:
            self._set_level_from_px(self.line_width_level, "line_width", 4.0)
            self._set_level_from_px(self.line_offset_level, "line_offset", 12.0)
            self.extrusion_direction.setCurrentIndex(_nearest_direction_index(45.0))
        finally:
            self._loading = False

    @staticmethod
    def _add_row(form: QFormLayout, label: str, widget: QWidget) -> tuple[QLabel, QWidget]:
        caption = QLabel(label)
        caption.setContentsMargins(14, 0, 0, 0)
        form.addRow(caption, widget)
        return caption, widget

    # -- behaviour --------------------------------------------------------

    def _emit(self, *_args) -> None:
        if not self._loading:
            self.changed.emit()

    def _font_size(self) -> float:
        return float(self.size_input.value())

    def _size_slider_moved(self, value: int) -> None:
        if self.size_input.value() != value:
            self.size_input.setValue(value)

    def _size_changed(self, value: int) -> None:
        self.size_slider.blockSignals(True)
        self.size_slider.setValue(max(self.size_slider.minimum(), min(self.size_slider.maximum(), value)))
        self.size_slider.blockSignals(False)
        if self._loading:
            return
        # Relative effects keep their look when the text grows or shrinks.
        for key, slider in self._relative_sliders().items():
            self._px[key] = level_to_px(key, slider.value(), self._font_size())
        self._recompute_shadow()
        self._emit()

    def _relative_sliders(self) -> dict[str, LevelSlider]:
        return {
            "outline": self.outline_level,
            "shadow_distance": self.shadow_distance,
            "shadow_softness": self.shadow_softness,
            "background_margin": self.background_margin,
            "background_radius": self.background_radius,
            "letter_spacing": self.letter_spacing_level,
            "secondary_outline": self.secondary_outline_level,
            "extrusion": self.extrusion_level,
            "glow": self.glow_level,
            "line_width": self.line_width_level,
            "line_offset": self.line_offset_level,
        }

    def _level_changed(self, key: str, value: int) -> None:
        if self._loading:
            return
        self._px[key] = level_to_px(key, value, self._font_size())
        if key == "shadow_distance":
            self._recompute_shadow()
        self._emit()

    def _shadow_geometry_changed(self, *_args) -> None:
        if self._loading:
            return
        self._px["shadow_distance"] = level_to_px(
            "shadow_distance", self.shadow_distance.value(), self._font_size()
        )
        self._recompute_shadow()
        self._emit()

    def _recompute_shadow(self) -> None:
        distance = self._px.get("shadow_distance", 0.0)
        angle = radians(float(self.shadow_direction.currentData() or 45.0))
        self._shadow_xy = (round(distance * cos(angle), 3), round(distance * sin(angle), 3))

    def _extrusion_direction_changed(self, *_args) -> None:
        if self._loading:
            return
        self._extrusion_angle = float(self.extrusion_direction.currentData() or 45.0)
        self._emit()

    def _enable_toggled(self, key: str, checked: bool) -> None:
        if not self._loading and checked:
            color = self._colors[key]
            if color.alphaF() <= 0.001:
                color.setAlphaF(self._ENABLE_DEFAULT_ALPHA[key])
                paint_color_button(self._color_buttons[key], color)
            # A freshly enabled effect must be visible immediately.
            defaults = {
                "outline": (self.outline_level, "outline", 30),
                "shadow": (self.shadow_distance, "shadow_distance", 20),
                "background": (self.background_margin, "background_margin", 30),
                "secondary_outline": (self.secondary_outline_level, "secondary_outline", 30),
                "extrusion": (self.extrusion_level, "extrusion", 20),
                "glow": (self.glow_level, "glow", 40),
            }
            slider, px_key, level = defaults[key]
            if slider.value() <= 0:
                self._loading = True
                try:
                    slider.setValue(level)
                finally:
                    self._loading = False
                self._px[px_key] = level_to_px(px_key, level, self._font_size())
                if key == "shadow":
                    if self.shadow_softness.value() <= 0:
                        self._loading = True
                        try:
                            self.shadow_softness.setValue(25)
                        finally:
                            self._loading = False
                        self._px["shadow_softness"] = level_to_px(
                            "shadow_softness", 25, self._font_size()
                        )
                    self._recompute_shadow()
        self._refresh_visibility()
        self._emit()

    def _enable_toggled_simple(self, _checked: bool) -> None:
        self._refresh_visibility()
        self._emit()

    def _refresh_visibility(self) -> None:
        for enabled, rows in (
            (self.outline_enabled, self._outline_rows),
            (self.shadow_enabled, self._shadow_rows),
            (self.background_enabled, self._background_rows),
            (self.gradient_enabled, self._gradient_rows),
            (self.secondary_outline_enabled, self._secondary_outline_rows),
            (self.extrusion_enabled, self._extrusion_rows),
            (self.glow_enabled, self._glow_rows),
            (self.line_enabled, self._line_rows),
        ):
            for caption, widget in rows:
                caption.setVisible(enabled.isChecked())
                widget.setVisible(enabled.isChecked())

    def _choose_color(self, key: str, title: str) -> None:
        current = QColor(self._colors[key])
        if key == "fill":
            color = QColorDialog.getColor(current, self, title)
        else:
            color = QColorDialog.getColor(
                current, self, title, QColorDialog.ColorDialogOption.ShowAlphaChannel
            )
        if not color.isValid():
            return
        if key != "fill" and color.alphaF() <= 0.001:
            color.setAlphaF(self._ENABLE_DEFAULT_ALPHA.get(key, 1.0))
        self.set_color(key, color)
        self._emit()

    def color(self, key: str) -> QColor:
        return QColor(self._colors[key])

    def set_color(self, key: str, color: QColor) -> None:
        self._colors[key] = QColor(color)
        paint_color_button(self._color_buttons[key], self._colors[key])

    def _set_level_from_px(self, slider: LevelSlider, key: str, value_px: float) -> None:
        self._px[key] = float(value_px)
        slider.setValue(px_to_level(key, value_px, self._font_size()))

    # -- public API -------------------------------------------------------

    def alignment(self) -> str:
        for value, button in self.align_buttons.items():
            if button.isChecked():
                return value
        return "center"

    def load_style(self, style: TitleStyle) -> None:
        self._loading = True
        try:
            self.font_input.setCurrentFont(QFont(style.font_family))
            self.size_input.setValue(round(style.font_size_px))
            self.bold_button.setChecked(style.font_weight >= 600)
            self.italic_button.setChecked(style.italic)
            self.align_buttons.get(style.alignment, self.align_buttons["center"]).setChecked(True)
            self.text_case.setCurrentIndex(max(0, self.text_case.findData(style.text_case)))
            self.set_color("fill", QColor.fromRgbF(*style.fill_rgba))

            outline = QColor.fromRgbF(*style.outline_rgba)
            self.outline_enabled.setChecked(outline.alphaF() > 0.001 and style.outline_width_px > 0)
            if outline.alphaF() <= 0.001:
                outline.setAlphaF(0.0)
            self.set_color("outline", outline)
            self._set_level_from_px(self.outline_level, "outline", style.outline_width_px)

            shadow = QColor.fromRgbF(*style.shadow_rgba)
            x, y = style.shadow_offset_x_px, style.shadow_offset_y_px
            self.shadow_enabled.setChecked(
                shadow.alphaF() > 0.001 and (abs(x) + abs(y) + style.shadow_blur_px) > 0
            )
            self.set_color("shadow", shadow)
            distance = hypot(x, y)
            self._shadow_xy = (float(x), float(y))
            self._set_level_from_px(self.shadow_distance, "shadow_distance", distance)
            self.shadow_direction.setCurrentIndex(
                _nearest_direction_index(degrees(atan2(y, x)) if distance > 0 else 45.0)
            )
            self._set_level_from_px(self.shadow_softness, "shadow_softness", style.shadow_blur_px)

            background = QColor.fromRgbF(*style.background_rgba)
            self.background_enabled.setChecked(background.alphaF() > 0.001)
            self.set_color("background", background)
            self._set_level_from_px(
                self.background_margin, "background_margin",
                max(style.background_padding_x_px, style.background_padding_y_px),
            )
            self._background_padding = (
                float(style.background_padding_x_px), float(style.background_padding_y_px)
            )
            self._set_level_from_px(
                self.background_radius, "background_radius", style.background_radius_px
            )

            self._set_level_from_px(
                self.letter_spacing_level, "letter_spacing", style.letter_spacing_px
            )
            self.line_spacing_level.setValue(style.line_spacing_multiplier * 100)
            self.width_level.setValue(style.maximum_width_percent)

            self.gradient_enabled.setChecked(style.fill_gradient_enabled)
            self.set_color("gradient", QColor.fromRgbF(*style.fill_gradient_rgba))
            angle = float(style.fill_gradient_angle_degrees)
            index = self.gradient_angle.findData(angle)
            if index < 0:
                self._gradient_custom_angle = angle
                self.gradient_angle.addItem(f"Personnalisé ({angle:.0f}°)", angle)
                index = self.gradient_angle.count() - 1
            self.gradient_angle.setCurrentIndex(index)

            second = QColor.fromRgbF(*style.secondary_outline_rgba)
            self.secondary_outline_enabled.setChecked(
                second.alphaF() > 0.001 and style.secondary_outline_width_px > 0
            )
            self.set_color("secondary_outline", second)
            self._set_level_from_px(
                self.secondary_outline_level, "secondary_outline",
                style.secondary_outline_width_px,
            )

            extrusion = QColor.fromRgbF(*style.extrusion_rgba)
            self.extrusion_enabled.setChecked(
                extrusion.alphaF() > 0.001 and style.extrusion_depth_px > 0
            )
            self.set_color("extrusion", extrusion)
            self._set_level_from_px(self.extrusion_level, "extrusion", style.extrusion_depth_px)
            self._extrusion_angle = float(style.extrusion_angle_degrees)
            self.extrusion_direction.setCurrentIndex(
                _nearest_direction_index(self._extrusion_angle)
            )

            glow = QColor.fromRgbF(*style.glow_rgba)
            self.glow_enabled.setChecked(glow.alphaF() > 0.001 and style.glow_radius_px > 0)
            self.set_color("glow", glow)
            self._set_level_from_px(self.glow_level, "glow", style.glow_radius_px)

            self.line_enabled.setChecked(style.decoration_line_enabled)
            self.line_position.setCurrentIndex(
                max(0, self.line_position.findData(style.decoration_line_position))
            )
            self.set_color("line", QColor.fromRgbF(*style.decoration_line_rgba))
            self._set_level_from_px(
                self.line_width_level, "line_width", style.decoration_line_width_px
            )
            self.line_length_level.setValue(style.decoration_line_length_percent)
            self._set_level_from_px(
                self.line_offset_level, "line_offset", style.decoration_line_offset_px
            )
        finally:
            self._loading = False
        self._refresh_visibility()

    def style_values(self) -> dict[str, object]:
        px = self._px
        font_size = self._font_size()

        def value(key: str) -> float:
            if key not in px:
                px[key] = level_to_px(key, self._relative_sliders()[key].value(), font_size)
            return px[key]

        outline_on = self.outline_enabled.isChecked()
        shadow_on = self.shadow_enabled.isChecked()
        background_on = self.background_enabled.isChecked()
        second_on = self.secondary_outline_enabled.isChecked()
        extrusion_on = self.extrusion_enabled.isChecked()
        glow_on = self.glow_enabled.isChecked()

        def color_value(key: str, enabled: bool = True) -> list[float]:
            color = self._colors[key]
            return rgba_list(color, color.alphaF() if enabled else 0.0)

        margin = value("background_margin")
        padding_x, padding_y = getattr(self, "_background_padding", (margin, margin))
        if abs(max(padding_x, padding_y) - margin) > 0.001:
            # The margin slider was changed: keep the historical 2:1 look.
            padding_x, padding_y = margin, margin * 0.5
        return {
            "font_family": self.font_input.currentFont().family(),
            "font_size_px": font_size,
            "font_weight": 700 if self.bold_button.isChecked() else 400,
            "italic": self.italic_button.isChecked(),
            "alignment": self.alignment(),
            "fill_rgba": rgba_list(self._colors["fill"], 1.0),
            "text_case": self.text_case.currentData(),
            "line_spacing_multiplier": self.line_spacing_level.value() / 100.0,
            "maximum_width_percent": float(self.width_level.value()),
            "letter_spacing_px": value("letter_spacing"),
            "outline_rgba": color_value("outline", outline_on),
            "outline_width_px": value("outline") if outline_on else 0.0,
            "shadow_rgba": color_value("shadow", shadow_on),
            "shadow_offset_x_px": self._shadow_xy[0],
            "shadow_offset_y_px": self._shadow_xy[1],
            "shadow_blur_px": value("shadow_softness"),
            "background_rgba": color_value("background", background_on),
            "background_padding_x_px": padding_x,
            "background_padding_y_px": padding_y,
            "background_radius_px": value("background_radius"),
            "fill_gradient_enabled": self.gradient_enabled.isChecked(),
            "fill_gradient_rgba": color_value("gradient"),
            "fill_gradient_angle_degrees": float(self.gradient_angle.currentData() or 0.0),
            "secondary_outline_rgba": color_value("secondary_outline", second_on),
            "secondary_outline_width_px": value("secondary_outline") if second_on else 0.0,
            "extrusion_rgba": color_value("extrusion", extrusion_on),
            "extrusion_depth_px": value("extrusion") if extrusion_on else 0.0,
            "extrusion_angle_degrees": self._extrusion_angle,
            "glow_rgba": color_value("glow", glow_on),
            "glow_radius_px": value("glow") if glow_on else 0.0,
            "decoration_line_enabled": self.line_enabled.isChecked(),
            "decoration_line_position": self.line_position.currentData(),
            "decoration_line_rgba": color_value("line"),
            "decoration_line_width_px": value("line_width"),
            "decoration_line_length_percent": float(self.line_length_level.value()),
            "decoration_line_offset_px": value("line_offset"),
        }


class _AlignmentAdapter:
    """Minimal QComboBox-like facade over the three alignment buttons."""

    _ORDER = ("left", "center", "right")

    def __init__(self, buttons: dict[str, QToolButton]) -> None:
        self._buttons = buttons

    def currentData(self) -> str:  # noqa: N802 - Qt naming
        for value, button in self._buttons.items():
            if button.isChecked():
                return value
        return "center"

    def findData(self, value: str) -> int:  # noqa: N802
        return self._ORDER.index(value) if value in self._ORDER else -1

    def setCurrentIndex(self, index: int) -> None:  # noqa: N802
        if 0 <= index < len(self._ORDER):
            self._buttons[self._ORDER[index]].setChecked(True)
