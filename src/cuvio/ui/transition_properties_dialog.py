from __future__ import annotations

from random import SystemRandom

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog, QFormLayout,
    QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from cuvio.core.models.transition import (
    FIXED_TRANSITION_DURATIONS_US,
    TRANSITION_ALIGNMENT_LABELS, TRANSITION_EASING_LABELS, TRANSITION_LABELS,
    TimelineTransition, default_transition_alignment,
    transition_duration_is_editable,
)
from cuvio.core.transition_recipes import (
    DYNAMIC_TRANSITION_DIRECTIONS, LEGACY_SLIDE_DIRECTIONS, TRANSITION_DIRECTIONS,
    TRANSITION_DIRECTION_LABELS, default_recipe_parameters,
    normalize_recipe_parameters, transition_has_visual_controls,
)
from cuvio.core.transition_studio import studio_recipe, studio_transition_ids
from cuvio.core.transition_package import package_transition_ids, transition_package
from cuvio.ui.transition_package_properties import TransitionPackagePropertiesPanel


CREATIVE_TRANSITIONS = ("studio_mouse_bite",)
EDITABLE_STUDIO_TRANSITIONS = tuple(
    kind for kind in studio_transition_ids() if kind not in CREATIVE_TRANSITIONS
)


def _families() -> dict[str, tuple[str, tuple[str, ...]]]:
    # V0.20 : les mêmes familles que la bibliothèque (77 transitions)
    from cuvio.core.transition_library import library_families

    out = {family.key: (family.label, tuple(item.kind for item in family.items))
           for family in library_families()}
    out["fade"] = out.get("fades", ("Fondus", ("crossfade",)))
    return out


TRANSITION_FAMILIES: dict[str, tuple[str, tuple[str, ...]]] = _families()


def transition_family(kind: str) -> str:
    value = str(kind)
    for key, (_label, kinds) in TRANSITION_FAMILIES.items():
        if key != "fade" and value in kinds:
            return key
    return "fade"


def transition_family_definition(family: str) -> tuple[str, tuple[str, ...]]:
    return TRANSITION_FAMILIES.get(family, TRANSITION_FAMILIES["fade"])


class EasingPreview(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.easing = "smooth"
        self.acceleration = 50.0
        self.deceleration = 50.0
        self.setMinimumHeight(86)

    def set_curve(self, easing: str, acceleration: float = 50.0, deceleration: float = 50.0) -> None:
        self.easing = str(easing)
        self.acceleration = float(acceleration)
        self.deceleration = float(deceleration)
        self.update()

    def paintEvent(self, event) -> None:
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = self.rect().adjusted(12, 10, -12, -12)
        painter.fillRect(rect, QColor("#14111e"))
        painter.setPen(QPen(QColor("#3a3056"), 1))
        painter.drawLine(rect.bottomLeft(), rect.bottomRight())
        painter.drawLine(rect.bottomLeft(), rect.topLeft())
        path = QPainterPath(QPointF(rect.left(), rect.bottom()))
        if self.easing == "linear":
            path.lineTo(rect.right(), rect.top())
        elif self.easing == "ease_in":
            path.cubicTo(
                QPointF(rect.left() + rect.width() * 0.55, rect.bottom()),
                QPointF(rect.right() - rect.width() * 0.12, rect.top()),
                QPointF(rect.right(), rect.top()),
            )
        elif self.easing == "ease_out":
            path.cubicTo(
                QPointF(rect.left() + rect.width() * 0.12, rect.bottom()),
                QPointF(rect.right() - rect.width() * 0.55, rect.top()),
                QPointF(rect.right(), rect.top()),
            )
        elif self.easing == "custom":
            first = 0.08 + 0.48 * self.acceleration / 100.0
            second = 0.08 + 0.48 * self.deceleration / 100.0
            path.cubicTo(
                QPointF(rect.left() + rect.width() * first, rect.bottom()),
                QPointF(rect.right() - rect.width() * second, rect.top()),
                QPointF(rect.right(), rect.top()),
            )
        else:
            path.cubicTo(
                QPointF(rect.left() + rect.width() * 0.28, rect.bottom()),
                QPointF(rect.right() - rect.width() * 0.28, rect.top()),
                QPointF(rect.right(), rect.top()),
            )
        painter.setPen(QPen(QColor("#ac7efa"), 2.2))
        painter.drawPath(path)


class TransitionPropertiesDialog(QDialog):
    """Compact recipe editor for one transition family."""

    def __init__(self, *, transition: TimelineTransition | None = None,
                 family: str | None = None, initial_kind: str | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._editing_existing = transition is not None
        original_kind = transition.kind if transition is not None else str(initial_kind or "")
        self.family = family or transition_family(original_kind)
        if self.family == "slide":
            self.family = "movement"
        if self.family not in TRANSITION_FAMILIES:
            self.family = "fade"
        family_label, family_kinds = transition_family_definition(self.family)
        if not family_kinds:
            raise ValueError("Aucune transition V2 n'est installée.")
        current_kind = "slide" if original_kind in LEGACY_SLIDE_DIRECTIONS else original_kind
        if current_kind not in family_kinds:
            current_kind = family_kinds[0]
        initial_parameters = dict(transition.recipe_parameters if transition is not None else {})
        if original_kind in LEGACY_SLIDE_DIRECTIONS:
            initial_parameters["direction"] = LEGACY_SLIDE_DIRECTIONS[original_kind]
        initial_parameters = normalize_recipe_parameters(current_kind, initial_parameters)
        self._random_seed = int(transition.random_seed if transition is not None else 0)

        self.setWindowTitle(f"Propriétés — {family_label}")
        self.setModal(True)
        self.setMinimumWidth(410)
        title = QLabel(family_label)
        title.setObjectName("transitionDialogTitle")
        self.hint = QLabel("Ajustez la recette, puis validez. Les changements restent annulables avec Ctrl+Z.")
        self.hint.setWordWrap(True)
        self.hint.setObjectName("inspectorHint")

        panel = QFrame()
        panel.setObjectName("inspectorSection")
        form = QFormLayout(panel)
        form.setContentsMargins(12, 11, 12, 11)
        form.setSpacing(9)

        self.type_label = QLabel("Type de fondu" if self.family == "fade" else "Style")
        self.type_combo = QComboBox()
        for kind in family_kinds:
            self.type_combo.addItem(TRANSITION_LABELS.get(kind, kind), kind)
        self.type_combo.setCurrentIndex(max(0, self.type_combo.findData(current_kind)))
        form.addRow(self.type_label, self.type_combo)

        self.direction_label = QLabel("Direction")
        self.direction_combo = QComboBox()
        direction_choices = (
            DYNAMIC_TRANSITION_DIRECTIONS
            if self.family == "dynamic" else TRANSITION_DIRECTIONS
        )
        for direction in direction_choices:
            self.direction_combo.addItem(TRANSITION_DIRECTION_LABELS[direction], direction)
        self.direction_combo.setCurrentIndex(max(0, self.direction_combo.findData(initial_parameters.get("direction", "left"))))
        form.addRow(self.direction_label, self.direction_combo)

        self.angle_label = QLabel("Angle libre")
        self.angle_input = QDoubleSpinBox()
        self.angle_input.setRange(-180.0, 180.0)
        self.angle_input.setDecimals(1)
        self.angle_input.setSingleStep(5.0)
        self.angle_input.setSuffix("°")
        self.angle_input.setValue(float(initial_parameters.get("angle_degrees", 180.0)))
        form.addRow(self.angle_label, self.angle_input)

        self.duration_input = QDoubleSpinBox()
        self.duration_input.setRange(0.08, 10.0)
        self.duration_input.setDecimals(2)
        self.duration_input.setSingleStep(0.05)
        self.duration_input.setSuffix(" s")
        self.duration_input.setKeyboardTracking(False)
        package = transition_package(current_kind)
        initial_duration = (
            transition.duration_us / 1_000_000
            if transition is not None
            else (
                package.default_duration_us / 1_000_000
                if package is not None else (1.60 if current_kind == "studio_mouse_bite" else 0.80)
            )
        )
        self.duration_input.setValue(initial_duration)
        form.addRow("Durée", self.duration_input)

        self.alignment_label = QLabel("Alignement")
        self.alignment_combo = QComboBox()
        form.addRow(self.alignment_label, self.alignment_combo)
        self.easing_label = QLabel("Courbe")
        self.easing_combo = QComboBox()
        for key in ("smooth", "linear", "ease_in", "ease_out", "custom"):
            self.easing_combo.addItem(TRANSITION_EASING_LABELS[key], key)
        easing = transition.easing if transition is not None else "smooth"
        self.easing_combo.setCurrentIndex(max(0, self.easing_combo.findData(easing)))
        form.addRow(self.easing_label, self.easing_combo)

        self.acceleration_label = QLabel("Accélération")
        self.acceleration_input = self._percent_input(float(initial_parameters.get("curve_acceleration", 50.0)))
        form.addRow(self.acceleration_label, self.acceleration_input)
        self.deceleration_label = QLabel("Décélération")
        self.deceleration_input = self._percent_input(float(initial_parameters.get("curve_deceleration", 50.0)))
        form.addRow(self.deceleration_label, self.deceleration_input)

        self.rotation_label = QLabel("Rotation légère")
        self.rotation_input = QDoubleSpinBox()
        self.rotation_input.setRange(-8.0, 8.0)
        self.rotation_input.setSingleStep(0.25)
        self.rotation_input.setSuffix("°")
        self.rotation_input.setValue(float(initial_parameters.get("rotation_degrees", 0.0)))
        form.addRow(self.rotation_label, self.rotation_input)
        self.overshoot_label = QLabel("Dépassement")
        self.overshoot_input = self._percent_input(float(initial_parameters.get("overshoot_percent", 0.0)), maximum=35.0)
        form.addRow(self.overshoot_label, self.overshoot_input)
        self.bounce_label = QLabel("Rebond")
        self.bounce_input = self._percent_input(float(initial_parameters.get("bounce_percent", 0.0)), maximum=35.0)
        form.addRow(self.bounce_label, self.bounce_input)

        self.intensity_label = QLabel("Intensité")
        self.intensity_input = self._percent_input(float(initial_parameters.get("intensity_percent", 65.0)))
        form.addRow(self.intensity_label, self.intensity_input)
        self.center_x_label = QLabel("Centre horizontal")
        self.center_x_input = self._percent_input(float(initial_parameters.get("center_x_percent", 50.0)))
        form.addRow(self.center_x_label, self.center_x_input)
        self.center_y_label = QLabel("Centre vertical")
        self.center_y_input = self._percent_input(float(initial_parameters.get("center_y_percent", 50.0)))
        form.addRow(self.center_y_label, self.center_y_input)
        self.motion_blur_label = QLabel("Flou de mouvement")
        self.motion_blur_input = self._percent_input(float(initial_parameters.get("motion_blur_percent", 25.0)))
        form.addRow(self.motion_blur_label, self.motion_blur_input)
        self.perspective_label = QLabel("Perspective")
        self.perspective_input = self._percent_input(float(initial_parameters.get("perspective_percent", 0.0)))
        form.addRow(self.perspective_label, self.perspective_input)
        self.elasticity_label = QLabel("Élasticité")
        self.elasticity_input = self._percent_input(float(initial_parameters.get("elasticity_percent", 0.0)))
        form.addRow(self.elasticity_label, self.elasticity_input)

        self.softness_label = QLabel("Douceur du masque")
        self.softness_input = self._percent_input(float(initial_parameters.get("softness_percent", 12.0)))
        form.addRow(self.softness_label, self.softness_input)
        self.complexity_label = QLabel("Complexité")
        self.complexity_input = QDoubleSpinBox()
        self.complexity_input.setRange(3.0, 18.0)
        self.complexity_input.setDecimals(0)
        self.complexity_input.setSingleStep(1.0)
        self.complexity_input.setValue(float(initial_parameters.get("complexity", 8)))
        form.addRow(self.complexity_label, self.complexity_input)
        self.stagger_label = QLabel("Décalage des éléments")
        self.stagger_input = self._percent_input(float(initial_parameters.get("stagger_percent", 38.0)), maximum=80.0)
        form.addRow(self.stagger_label, self.stagger_input)

        self.shake_label = QLabel("Secousse")
        self.shake_enabled = QCheckBox("Activer")
        self.shake_enabled.setChecked(bool(initial_parameters.get("shake_enabled", False)))
        form.addRow(self.shake_label, self.shake_enabled)
        self.shake_amount_label = QLabel("Force de la secousse")
        self.shake_amount_input = self._percent_input(float(initial_parameters.get("shake_amount_percent", 12.0)))
        form.addRow(self.shake_amount_label, self.shake_amount_input)
        self.spin_label = QLabel("Spin")
        self.spin_enabled = QCheckBox("Activer")
        self.spin_enabled.setChecked(bool(initial_parameters.get("spin_enabled", False)))
        form.addRow(self.spin_label, self.spin_enabled)
        self.spin_degrees_label = QLabel("Amplitude du spin")
        self.spin_degrees_input = QDoubleSpinBox()
        self.spin_degrees_input.setRange(-45.0, 45.0)
        self.spin_degrees_input.setDecimals(1)
        self.spin_degrees_input.setSingleStep(1.0)
        self.spin_degrees_input.setSuffix("°")
        self.spin_degrees_input.setValue(float(initial_parameters.get("spin_degrees", 8.0)))
        form.addRow(self.spin_degrees_label, self.spin_degrees_input)

        self.spiral_turns_label = QLabel("Tours de spirale")
        self.spiral_turns_input = QDoubleSpinBox()
        self.spiral_turns_input.setRange(0.5, 2.5)
        self.spiral_turns_input.setDecimals(2)
        self.spiral_turns_input.setSingleStep(0.10)
        self.spiral_turns_input.setValue(float(initial_parameters.get("spiral_turns", 1.15)))
        form.addRow(self.spiral_turns_label, self.spiral_turns_input)
        self.spiral_clockwise_label = QLabel("Sens de rotation")
        self.spiral_clockwise_input = QComboBox()
        self.spiral_clockwise_input.addItem("Horaire", True)
        self.spiral_clockwise_input.addItem("Antihoraire", False)
        self.spiral_clockwise_input.setCurrentIndex(
            0 if bool(initial_parameters.get("spiral_clockwise", True)) else 1
        )
        form.addRow(self.spiral_clockwise_label, self.spiral_clockwise_input)

        self.curve_label = QLabel("Aperçu")
        self.curve = EasingPreview()
        form.addRow(self.curve_label, self.curve)
        self.surprise_button = QPushButton("✦  Surprenez-moi")
        self.surprise_button.setObjectName("transitionSurpriseButton")
        self.surprise_button.setToolTip("Crée une recette aléatoire qui restera identique à la réouverture.")
        form.addRow("", self.surprise_button)

        # V0.22 : réglages des transitions pro (point du zoom, texte, logo)
        from cuvio.core.xfade_pro import DEFAULT_PARAMETERS

        self.pro_point_x_label = QLabel("Point du zoom (horizontal)")
        self.pro_point_x = self._percent_input(float(initial_parameters.get(
            "point_x", DEFAULT_PARAMETERS["point_x"])))
        self.pro_point_x.setToolTip("0 % = bord gauche, 100 % = bord droit.")
        form.addRow(self.pro_point_x_label, self.pro_point_x)
        self.pro_point_y_label = QLabel("Point du zoom (vertical)")
        self.pro_point_y = self._percent_input(float(initial_parameters.get(
            "point_y", DEFAULT_PARAMETERS["point_y"])))
        self.pro_point_y.setToolTip("0 % = haut, 100 % = bas.")
        form.addRow(self.pro_point_y_label, self.pro_point_y)
        self.pro_text_label = QLabel("Texte")
        self.pro_text = QLineEdit(str(initial_parameters.get("text", DEFAULT_PARAMETERS["text"])))
        self.pro_text.setMaxLength(40)
        form.addRow(self.pro_text_label, self.pro_text)
        self.pro_logo_label = QLabel("Logo (image)")
        self.pro_logo_row = QWidget()
        logo_layout = QHBoxLayout(self.pro_logo_row)
        logo_layout.setContentsMargins(0, 0, 0, 0)
        self.pro_logo = QLineEdit(str(initial_parameters.get("logo_path", "")))
        self.pro_logo.setPlaceholderText("PNG transparent conseillé")
        self.pro_logo_button = QPushButton("Choisir…")
        self.pro_logo_button.clicked.connect(self._choose_logo)
        logo_layout.addWidget(self.pro_logo, 1)
        logo_layout.addWidget(self.pro_logo_button)
        form.addRow(self.pro_logo_label, self.pro_logo_row)

        self.package_panel_container = QWidget()
        self.package_panel_layout = QVBoxLayout(self.package_panel_container)
        self.package_panel_layout.setContentsMargins(0, 0, 0, 0)
        self.package_panel = None
        form.addRow(self.package_panel_container)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Appliquer" if transition is None else "Mettre à jour")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Annuler")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 13, 14, 13)
        layout.setSpacing(9)
        layout.addWidget(title)
        layout.addWidget(self.hint)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setMinimumHeight(__import__("cuvio.ui.screen_fit", fromlist=["x"]).fit_height(
            self, 570 if self.family == "dynamic" else 440))
        scroll.setWidget(panel)
        layout.addWidget(scroll)
        layout.addWidget(buttons)

        self.type_combo.currentIndexChanged.connect(self._type_changed)
        self.direction_combo.currentIndexChanged.connect(self._refresh_controls)
        self.easing_combo.currentIndexChanged.connect(self._refresh_controls)
        self.acceleration_input.valueChanged.connect(self._refresh_curve)
        self.deceleration_input.valueChanged.connect(self._refresh_curve)
        self.shake_enabled.toggled.connect(self._refresh_controls)
        self.spin_enabled.toggled.connect(self._refresh_controls)
        self.surprise_button.clicked.connect(self._surprise_me)
        self._refresh_alignments(transition.alignment if transition is not None else default_transition_alignment(current_kind))
        self._rebuild_package_panel(initial_parameters)
        self._refresh_controls()

    @staticmethod
    def _percent_input(value: float, *, maximum: float = 100.0) -> QDoubleSpinBox:
        widget = QDoubleSpinBox()
        widget.setRange(0.0, maximum)
        widget.setDecimals(1)
        widget.setSingleStep(1.0)
        widget.setSuffix(" %")
        widget.setValue(value)
        return widget

    @property
    def kind(self) -> str:
        return str(self.type_combo.currentData())

    @property
    def duration_us(self) -> int:
        return round(self.duration_input.value() * 1_000_000)

    @property
    def alignment(self) -> str:
        return str(self.alignment_combo.currentData())

    @property
    def easing(self) -> str:
        return str(self.easing_combo.currentData())

    def _choose_logo(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Choisir un logo", "", "Images (*.png *.jpg *.jpeg *.webp *.bmp)")
        if path:
            self.pro_logo.setText(path)

    def _pro_values(self) -> dict:
        from cuvio.core.xfade_pro import PARAMETER_KINDS

        names = PARAMETER_KINDS.get(self.kind, ())
        values = {
            "point_x": round(self.pro_point_x.value(), 1),
            "point_y": round(self.pro_point_y.value(), 1),
            "text": self.pro_text.text().strip() or "CUVIO",
            "logo_path": self.pro_logo.text().strip(),
        }
        return {name: values[name] for name in names}

    @property
    def recipe_parameters(self) -> dict:
        from cuvio.core.xfade_pro import PARAMETER_KINDS

        if self.kind in PARAMETER_KINDS:
            return self._pro_values()
        if self.package_panel is not None:
            return self.package_panel.values()
        return normalize_recipe_parameters(self.kind, {
            "direction": str(self.direction_combo.currentData()),
            "rotation_degrees": self.rotation_input.value(),
            "overshoot_percent": self.overshoot_input.value(),
            "bounce_percent": self.bounce_input.value(),
            "curve_acceleration": self.acceleration_input.value(),
            "curve_deceleration": self.deceleration_input.value(),
            "angle_degrees": self.angle_input.value(),
            "intensity_percent": self.intensity_input.value(),
            "center_x_percent": self.center_x_input.value(),
            "center_y_percent": self.center_y_input.value(),
            "motion_blur_percent": self.motion_blur_input.value(),
            "perspective_percent": self.perspective_input.value(),
            "elasticity_percent": self.elasticity_input.value(),
            "shake_enabled": self.shake_enabled.isChecked(),
            "shake_amount_percent": self.shake_amount_input.value(),
            "spin_enabled": self.spin_enabled.isChecked(),
            "spin_degrees": self.spin_degrees_input.value(),
            "spiral_turns": self.spiral_turns_input.value(),
            "spiral_clockwise": bool(self.spiral_clockwise_input.currentData()),
            "softness_percent": self.softness_input.value(),
            "complexity": round(self.complexity_input.value()),
            "stagger_percent": self.stagger_input.value(),
        })

    @property
    def random_seed(self) -> int:
        if self._random_seed <= 0:
            self._random_seed = SystemRandom().randrange(1, 2**31)
        return self._random_seed

    def _supported_alignments(self, kind: str) -> tuple[str, ...]:
        from cuvio.core.xfade_catalog import XFADE_KINDS

        if kind in XFADE_KINDS:
            return ("center", "before", "after")
        package = transition_package(kind)
        if package is not None:
            return package.alignments
        if studio_recipe(kind) is not None:
            return ("after",)
        if kind in {
            "cinema_shutter", "zoom_soft", "zoom_impact", "lens_blur",
            "flash_bloom", "light_sweep", "light_leak",
        }:
            return ("center",)
        if kind in {"crossfade", "soft_dissolve", "fade_black", "fade_white"}:
            return ("before", "center", "after")
        return ("before", "after")

    def _refresh_alignments(self, preferred: str | None = None) -> None:
        preferred = str(preferred or default_transition_alignment(self.kind))
        self.alignment_combo.blockSignals(True)
        self.alignment_combo.clear()
        for key in self._supported_alignments(self.kind):
            self.alignment_combo.addItem(TRANSITION_ALIGNMENT_LABELS[key], key)
        index = self.alignment_combo.findData(preferred)
        if index < 0:
            index = self.alignment_combo.findData(default_transition_alignment(self.kind))
        self.alignment_combo.setCurrentIndex(max(0, index))
        self.alignment_combo.blockSignals(False)

    def _type_changed(self, _index: int) -> None:
        # A variant owns its visual defaults. Previously, switching from Whip
        # Pan to Pop or Dépliage kept Whip's 90 % intensity and 75 % blur, so
        # all four recipes were both overloaded and visually misleading.
        if self.family in {"dynamic", "studio"}:
            values = default_recipe_parameters(self.kind)
            self.direction_combo.setCurrentIndex(max(
                0, self.direction_combo.findData(values.get("direction", "left"))
            ))
            self.angle_input.setValue(float(values.get("angle_degrees", 180.0)))
            self.intensity_input.setValue(float(values.get("intensity_percent", 65.0)))
            self.center_x_input.setValue(float(values.get("center_x_percent", 50.0)))
            self.center_y_input.setValue(float(values.get("center_y_percent", 50.0)))
            self.motion_blur_input.setValue(float(values.get("motion_blur_percent", 0.0)))
            self.perspective_input.setValue(float(values.get("perspective_percent", 0.0)))
            self.elasticity_input.setValue(float(values.get("elasticity_percent", 0.0)))
            self.overshoot_input.setValue(float(values.get("overshoot_percent", 0.0)))
            self.bounce_input.setValue(float(values.get("bounce_percent", 0.0)))
            self.softness_input.setValue(float(values.get("softness_percent", 12.0)))
            self.complexity_input.setValue(float(values.get("complexity", 8)))
            self.stagger_input.setValue(float(values.get("stagger_percent", 38.0)))
            self.spiral_turns_input.setValue(float(values.get("spiral_turns", 1.15)))
            self.spiral_clockwise_input.setCurrentIndex(
                0 if bool(values.get("spiral_clockwise", True)) else 1
            )
        self._rebuild_package_panel(default_recipe_parameters(self.kind))
        package = transition_package(self.kind)
        if package is not None:
            self.duration_input.setValue(package.default_duration_us / 1_000_000)
        self._refresh_alignments(default_transition_alignment(self.kind))
        self._refresh_controls()

    def _refresh_controls(self, *_args) -> None:
        movement = self.family == "movement"
        dynamic = self.family == "dynamic"
        studio = self.family == "studio"
        package_family = self.family == "package"
        customizable = transition_has_visual_controls(self.kind)
        studio_parameters = {
            parameter.name
            for parameter in (studio_recipe(self.kind).parameters if studio_recipe(self.kind) else ())
        }
        for widget in (self.direction_label, self.direction_combo,
                       self.overshoot_label, self.overshoot_input,
                       self.bounce_label, self.bounce_input):
            if widget in (self.direction_label, self.direction_combo):
                widget.setVisible(customizable and (movement or dynamic or "direction" in studio_parameters))
            else:
                widget.setVisible(customizable and (movement or dynamic))
        for widget in (self.rotation_label, self.rotation_input):
            widget.setVisible(customizable and movement)
        free_angle = dynamic and self.direction_combo.currentData() == "free"
        self.angle_label.setVisible(free_angle)
        self.angle_input.setVisible(free_angle)
        dynamic_widgets = (
            self.intensity_label, self.intensity_input,
            self.center_x_label, self.center_x_input,
            self.center_y_label, self.center_y_input,
            self.motion_blur_label, self.motion_blur_input,
            self.perspective_label, self.perspective_input,
            self.elasticity_label, self.elasticity_input,
            self.shake_label, self.shake_enabled,
            self.spin_label, self.spin_enabled,
        )
        for widget in dynamic_widgets:
            visible = dynamic
            if widget in (self.intensity_label, self.intensity_input):
                visible = dynamic or "intensity_percent" in studio_parameters
            elif widget in (self.center_x_label, self.center_x_input):
                visible = dynamic or "center_x_percent" in studio_parameters
            elif widget in (self.center_y_label, self.center_y_input):
                visible = dynamic or "center_y_percent" in studio_parameters
            widget.setVisible(customizable and visible)
        for widget, name in (
            (self.softness_label, "softness_percent"),
            (self.softness_input, "softness_percent"),
            (self.complexity_label, "complexity"),
            (self.complexity_input, "complexity"),
            (self.stagger_label, "stagger_percent"),
            (self.stagger_input, "stagger_percent"),
        ):
            widget.setVisible(customizable and studio and name in studio_parameters)
        self.shake_amount_label.setVisible(customizable and dynamic and self.shake_enabled.isChecked())
        self.shake_amount_input.setVisible(customizable and dynamic and self.shake_enabled.isChecked())
        self.spin_degrees_label.setVisible(customizable and dynamic and self.spin_enabled.isChecked())
        self.spin_degrees_input.setVisible(customizable and dynamic and self.spin_enabled.isChecked())
        spiral = customizable and dynamic and self.kind == "spiral"
        self.spiral_turns_label.setVisible(spiral)
        self.spiral_turns_input.setVisible(spiral)
        self.spiral_clockwise_label.setVisible(spiral)
        self.spiral_clockwise_input.setVisible(spiral)
        custom = customizable and self.easing == "custom"
        for widget in (self.acceleration_label, self.acceleration_input,
                       self.deceleration_label, self.deceleration_input):
            widget.setVisible(custom)
        for widget in (
            self.alignment_label, self.alignment_combo,
            self.easing_label, self.easing_combo,
            self.curve_label, self.curve,
            self.surprise_button,
        ):
            widget.setVisible(customizable and not package_family)
        self.alignment_label.setVisible(package_family or customizable)
        self.alignment_combo.setVisible(package_family or customizable)
        self.package_panel_container.setVisible(package_family)
        from cuvio.core.xfade_pro import PARAMETER_KINDS

        pro = PARAMETER_KINDS.get(self.kind, ())
        for name, widgets in (
            ("point_x", (self.pro_point_x_label, self.pro_point_x)),
            ("point_y", (self.pro_point_y_label, self.pro_point_y)),
            ("text", (self.pro_text_label, self.pro_text)),
            ("logo_path", (self.pro_logo_label, self.pro_logo_row)),
        ):
            for widget in widgets:
                widget.setVisible(name in pro)
        # Editing an existing fixed-render transition must still allow a
        # switch to another transition in the same family (for example Fondu
        # au noir -> Fondu enchaîné).  Only the per-effect controls are fixed;
        # the family selector itself is not.
        self.type_combo.setEnabled(self.type_combo.count() > 1)
        duration_editable = transition_duration_is_editable(self.kind)
        if not duration_editable:
            package = transition_package(self.kind)
            fixed_duration_us = (
                package.default_duration_us
                if package is not None
                else FIXED_TRANSITION_DURATIONS_US.get(self.kind, 1_600_000)
            )
            self.duration_input.setValue(fixed_duration_us / 1_000_000.0)
        self.duration_input.setEnabled(duration_editable)
        self.hint.setText(
            "Ajustez la recette, puis validez. Les changements restent annulables avec Ctrl+Z."
            if customizable
            else (
                "Transition synchronisée : animation et durée verrouillées pour cette variante. Vous pouvez choisir un autre style V2."
                if not duration_editable
                else "Cette variante possède un rendu fixe. Vous pouvez changer de type dans la même famille."
            )
        )
        self._refresh_curve()

    def _rebuild_package_panel(self, values: dict | None = None) -> None:
        if self.package_panel is not None:
            self.package_panel.setParent(None)
            self.package_panel.deleteLater()
            self.package_panel = None
        package = transition_package(self.kind)
        if package is None:
            return
        self.package_panel = TransitionPackagePropertiesPanel(package, values)
        self.package_panel_layout.addWidget(self.package_panel)

    def _refresh_curve(self, *_args) -> None:
        self.curve.set_curve(self.easing, self.acceleration_input.value(), self.deceleration_input.value())
        from cuvio.core.xfade_catalog import XFADE_KINDS

        if self.kind in XFADE_KINDS:
            # V0.20 : le rythme de ces transitions est fixé par FFmpeg
            for widget in (self.easing_label, self.easing_combo, self.curve_label, self.curve,
                           self.surprise_button):
                widget.setVisible(False)

    def _surprise_me(self) -> None:
        rng = SystemRandom()
        self.type_combo.setCurrentIndex(rng.randrange(self.type_combo.count()))
        self._refresh_alignments(default_transition_alignment(self.kind))
        self.duration_input.setValue(rng.choice((0.35, 0.45, 0.55, 0.65, 0.80, 1.0, 1.2)))
        self.easing_combo.setCurrentIndex(rng.randrange(self.easing_combo.count()))
        if self.family == "movement":
            self.direction_combo.setCurrentIndex(rng.randrange(self.direction_combo.count()))
            self.rotation_input.setValue(rng.choice((-3.0, -1.5, 0.0, 1.5, 3.0)))
            self.overshoot_input.setValue(rng.choice((0.0, 6.0, 10.0, 14.0)))
            self.bounce_input.setValue(rng.choice((0.0, 4.0, 7.0, 10.0)))
        elif self.family == "dynamic":
            self.direction_combo.setCurrentIndex(rng.randrange(self.direction_combo.count()))
            self.angle_input.setValue(rng.randrange(-180, 181, 15))
            self.intensity_input.setValue(rng.randrange(40, 101, 5))
            self.center_x_input.setValue(rng.randrange(25, 76, 5))
            self.center_y_input.setValue(rng.randrange(25, 76, 5))
            self.motion_blur_input.setValue(rng.randrange(0, 81, 10))
            self.perspective_input.setValue(rng.randrange(0, 61, 10))
            self.overshoot_input.setValue(rng.choice((0.0, 6.0, 10.0, 14.0)))
            self.bounce_input.setValue(rng.choice((0.0, 5.0, 10.0, 16.0)))
            self.elasticity_input.setValue(rng.choice((0.0, 15.0, 30.0, 45.0)))
            self.shake_enabled.setChecked(rng.choice((False, False, True)))
            self.shake_amount_input.setValue(rng.choice((8.0, 12.0, 18.0)))
            self.spin_enabled.setChecked(rng.choice((False, False, True)))
            self.spin_degrees_input.setValue(rng.choice((-12.0, -8.0, 8.0, 12.0)))
        elif self.family == "studio":
            recipe = studio_recipe(self.kind)
            names = {parameter.name for parameter in recipe.parameters} if recipe else set()
            if "direction" in names:
                self.direction_combo.setCurrentIndex(rng.randrange(4))
            if "intensity_percent" in names:
                self.intensity_input.setValue(rng.randrange(45, 101, 5))
            if "center_x_percent" in names:
                self.center_x_input.setValue(rng.randrange(20, 81, 5))
            if "center_y_percent" in names:
                self.center_y_input.setValue(rng.randrange(20, 81, 5))
            if "softness_percent" in names:
                self.softness_input.setValue(rng.randrange(0, 41, 5))
            if "complexity" in names:
                self.complexity_input.setValue(rng.randrange(4, 17))
            if "stagger_percent" in names:
                self.stagger_input.setValue(rng.randrange(10, 71, 5))
        self.acceleration_input.setValue(rng.randrange(20, 81))
        self.deceleration_input.setValue(rng.randrange(20, 81))
        self._random_seed = rng.randrange(1, 2**31)
        self._refresh_controls()
