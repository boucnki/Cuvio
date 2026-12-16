"""Panneau « Effets » d'un clip : pile d'effets + effets combinés (V0.10.0, V0.10.1)."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QSlider,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from cuvio.core.clip_effects import EFFECT_CATALOG, EFFECT_GROUPS
from cuvio.core.effect_recipes import FAMILIES, INTENSITY_LABELS, recipes_by_family
from cuvio.core.models import TimelineClip


class _EffectRow(QFrame):
    def __init__(self, panel: "ClipEffectsPanel", effect_id: str, label: str) -> None:
        super().__init__()
        self.effect_id = effect_id
        self.setObjectName("effectRow")
        self.setStyleSheet(
            "#effectRow{background:#191525;border:1px solid #312948;border-radius:6px;}"
            "#effectRow QCheckBox, #effectRow QLabel{color:#dfe7f3;background:transparent;}"
        )
        layout = QGridLayout(self)
        layout.setContentsMargins(6, 4, 6, 4)
        layout.setHorizontalSpacing(4)
        layout.setVerticalSpacing(2)
        self.enabled = QCheckBox(label)
        self.enabled.setToolTip("Activer / désactiver l'effet sans le perdre")
        # « clicked » : seulement un clic de l'utilisateur. « toggled » partait
        # aussi quand le panneau recoche la case en affichant le clip, ce qui
        # créait une modification fantôme (V0.10.0.1).
        self.enabled.clicked.connect(
            lambda value: panel.enabledToggled.emit(self.effect_id, bool(value))
        )
        layout.addWidget(self.enabled, 0, 0, 1, 2)
        buttons = QHBoxLayout()
        buttons.setSpacing(2)
        self.keyframe = QToolButton()
        self.keyframe.setText("◆")
        self.keyframe.setCheckable(True)
        self.keyframe.setToolTip(
            "Point d'animation de l'intensité à la tête de lecture\n"
            "(deux points ou plus : l'intensité varie dans le temps)"
        )
        self.keyframe.clicked.connect(lambda: panel.keyframeToggleRequested.emit(self.effect_id))
        up = self.up = QToolButton()
        up.setText("▲")
        up.setToolTip(
            "Monter l'effet dans la pile : il s'applique avant ceux du dessous\n"
            "(utile avec plusieurs effets, par ex. grain avant ou après le noir et blanc)"
        )
        up.clicked.connect(lambda: panel.moveRequested.emit(self.effect_id, -1))
        down = self.down = QToolButton()
        down.setText("▼")
        down.setToolTip("Descendre l'effet dans la pile : il s'applique après ceux du dessus")
        down.clicked.connect(lambda: panel.moveRequested.emit(self.effect_id, 1))
        remove = QToolButton()
        remove.setText("✕")
        remove.setToolTip("Retirer l'effet")
        remove.clicked.connect(lambda: panel.removeRequested.emit(self.effect_id))
        for button in (self.keyframe, up, down, remove):
            button.setFixedSize(22, 22)
            buttons.addWidget(button)
        layout.addLayout(buttons, 0, 2)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 100)
        self.slider.setToolTip("Intensité")
        self.value = QLabel("100 %")
        self.value.setMinimumWidth(38)
        self.slider.valueChanged.connect(self._slider_moved)
        self.slider.sliderReleased.connect(
            lambda: panel.amountChanged.emit(self.effect_id, float(self.slider.value()))
        )
        self._panel = panel
        layout.addWidget(self.slider, 1, 0, 1, 2)
        layout.addWidget(self.value, 1, 2)
        layout.setColumnStretch(1, 1)

    def _slider_moved(self, value: int) -> None:
        self.value.setText(f"{value} %")
        # Pendant un glissement, la valeur n'est envoyée qu'au relâchement
        # (une mise à jour du montage par position du curseur serait lente).
        if not self._panel._updating and not self.slider.isSliderDown():
            self._panel.amountChanged.emit(self.effect_id, float(value))


class ClipEffectsPanel(QWidget):
    addRequested = Signal(str)
    amountChanged = Signal(str, float)
    enabledToggled = Signal(str, bool)
    removeRequested = Signal(str)
    moveRequested = Signal(str, int)
    keyframeToggleRequested = Signal(str)
    recipeRequested = Signal(str, str, int, bool, str, bool, float)
    backgroundBlurRequested = Signal()
    kenBurnsPhotosRequested = Signal(str)
    alternateZoomRequested = Signal(str, float)
    copyEffectsRequested = Signal()
    animationRemoveRequested = Signal(str)   # V0.13.3 : « zoom », « position »…

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._updating = False
        self._rows: dict[str, _EffectRow] = {}
        self._row_signature: tuple = ()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        title = QLabel("EFFETS DU CLIP")
        title.setObjectName("inspectorSectionTitle")
        layout.addWidget(title)
        self.hint = QLabel("Sélectionnez un clip pour lui ajouter des effets.")
        self.hint.setWordWrap(True)
        self.hint.setObjectName("inspectorHint")
        layout.addWidget(self.hint)
        self.rows_layout = QVBoxLayout()
        self.rows_layout.setSpacing(4)
        layout.addLayout(self.rows_layout)
        # V0.13.3 : effets combinés posés (Punch-in, Zoom…) et animations
        # qu'ils ont créées : visibles et retirables ici.
        self.recipes_label = QLabel("")
        self.recipes_label.setWordWrap(True)
        self.recipes_label.setObjectName("inspectorHint")
        self.recipes_label.hide()
        layout.addWidget(self.recipes_label)
        self.motion_layout = QVBoxLayout()
        self.motion_layout.setSpacing(2)
        layout.addLayout(self.motion_layout)
        self._motion_rows: dict[str, QWidget] = {}
        self._motion_signature: tuple = ()
        self.add_button = QToolButton()
        self.add_button.setText("+ Ajouter un effet")
        self.add_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.add_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        menu = QMenu(self.add_button)
        menu.setToolTipsVisible(True)
        self._effect_submenus: list[QMenu] = []
        # V0.10.4 : une rubrique par famille (Image, Looks, Stylisé…).
        for group in EFFECT_GROUPS:
            specs = [spec for spec in EFFECT_CATALOG.values() if spec.group == group]
            if not specs:
                continue
            # Sous-menu créé avec un parent et gardé en référence : celui
            # renvoyé par addMenu(str) était détruit par PySide.
            sub = QMenu(group, menu)
            sub.setToolTipsVisible(True)
            menu.addMenu(sub)
            self._effect_submenus.append(sub)
            for spec in specs:
                action = sub.addAction(spec.label)
                action.setToolTip(spec.description)
                action.triggered.connect(
                    lambda _checked=False, kind=spec.kind: self.addRequested.emit(kind)
                )
        self.add_button.setMenu(menu)
        layout.addWidget(self.add_button)

        combo_title = QLabel("EFFETS COMBINÉS")
        combo_title.setObjectName("inspectorSectionTitle")
        layout.addWidget(combo_title)
        combo_hint = QLabel(
            "Un clic = image, mouvement et son. Effets ponctuels : à la tête de "
            "lecture, dans le clip sélectionné. Ambiances (VHS, Cinéma…) : sur "
            "tout le clip sélectionné. Un seul Ctrl+Z annule l'ensemble."
        )
        combo_hint.setWordWrap(True)
        combo_hint.setObjectName("inspectorHint")
        layout.addWidget(combo_hint)
        # Réglages communs (V0.10.1) : une grille de boutons par famille au
        # lieu d'une carte par effet, pour garder le panneau compact.
        settings_row = QHBoxLayout()
        self.recipe_intensity = QComboBox()
        for key, label in INTENSITY_LABELS.items():
            self.recipe_intensity.addItem(label, key)
        self.recipe_intensity.setCurrentIndex(1)
        self.recipe_intensity.setToolTip("Force du zoom et des effets")
        self.recipe_duration = QDoubleSpinBox()
        self.recipe_duration.setRange(0.0, 10.0)
        self.recipe_duration.setSingleStep(0.5)
        self.recipe_duration.setDecimals(1)
        self.recipe_duration.setSuffix(" s")
        self.recipe_duration.setSpecialValueText("Durée auto")
        self.recipe_duration.setValue(0.0)
        self.recipe_duration.setToolTip(
            "Durée de l'effet. « Durée auto » : la durée conseillée de chaque effet."
        )
        self.recipe_sound = QCheckBox("Son")
        self.recipe_sound.setChecked(True)
        self.recipe_sound.setToolTip("Ajouter le bruitage (pour les effets qui en ont un)")
        # V0.11.4 : l'effet (zooms surtout) couvre tout le clip, demandé par Clément.
        self.recipe_whole_clip = QCheckBox("Tout le clip")
        self.recipe_whole_clip.setToolTip(
            "L'effet s'étend sur toute la durée du clip sélectionné (ou du clip "
            "sous la tête de lecture) au lieu de la durée choisie. Ex. : Zoom "
            "progressif du début à la fin du clip."
        )
        self.recipe_whole_clip.toggled.connect(
            lambda checked: self.recipe_duration.setEnabled(not checked)
        )
        settings_row.addWidget(self.recipe_intensity)
        settings_row.addWidget(self.recipe_duration)
        settings_row.addWidget(self.recipe_sound)
        layout.addLayout(settings_row)
        layout.addWidget(self.recipe_whole_clip)
        self.recipe_motion_blur = QCheckBox("Flou de mouvement sur les zooms rapides")
        self.recipe_motion_blur.setToolTip(
            "Ajoute une traînée de mouvement pendant les zooms éclairs (Punch-in, "
            "Zoom brutal, Impact, Battement…), comme dans les montages pros."
        )
        layout.addWidget(self.recipe_motion_blur)
        self.recipe_buttons: dict[str, QPushButton] = {}
        for family, recipes in recipes_by_family().items():
            if not recipes:
                continue
            family_title = QLabel(FAMILIES.get(family, family).upper())
            family_title.setObjectName("inspectorHint")
            family_title.setStyleSheet("font-weight:700;letter-spacing:1px;")
            layout.addWidget(family_title)
            grid = QGridLayout()
            grid.setHorizontalSpacing(4)
            grid.setVerticalSpacing(4)
            for index, recipe in enumerate(recipes):
                button = QPushButton(recipe.label + ("  ♪" if recipe.sound else ""))
                seconds = recipe.default_duration_us / 1_000_000
                button.setToolTip(
                    f"<b>{recipe.label}</b><br>{recipe.description}"
                    f"<br><i>Durée auto : {seconds:.1f} s"
                    + (" · avec bruitage" if recipe.sound else "")
                    + "</i>"
                )
                button.clicked.connect(
                    lambda _checked=False, key=recipe.key: self._emit_recipe(key)
                )
                # Largeur souple : le panneau tient dans un inspecteur étroit.
                button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
                button.setMinimumWidth(40)
                grid.addWidget(button, index // 2, index % 2)
                self.recipe_buttons[recipe.key] = button
            layout.addLayout(grid)

        # V0.10.2 : actions sur plusieurs clips d'un coup.
        quick_title = QLabel("GAIN DE TEMPS")
        quick_title.setObjectName("inspectorHint")
        quick_title.setStyleSheet("font-weight:700;letter-spacing:1px;")
        layout.addWidget(quick_title)
        quick = QGridLayout()
        quick.setHorizontalSpacing(4)
        self.alternate_zoom_button = QPushButton("Zoom alterné")
        self.alternate_zoom_button.setToolTip(
            "<b>Zoom alterné sur les coupes</b><br>Un plan sur deux est resserré "
            "(115 % en intensité normale) : les coupes d'un face-caméra deviennent "
            "dynamiques.<br><i>Clips sélectionnés, sinon toute la piste sous la "
            "tête de lecture. Les clips déjà animés ne sont pas touchés.</i>"
        )
        self.alternate_zoom_button.clicked.connect(
            lambda: self.alternateZoomRequested.emit(
                str(self.recipe_intensity.currentData()),
                float(self.alternate_zoom_percent.currentData()),
            )
        )
        # V0.10.6 : force du plan serré, au choix.
        self.alternate_zoom_percent = QComboBox()
        for value in (108, 112, 115, 120, 125, 135, 150):
            self.alternate_zoom_percent.addItem(f"Plan serré : {value} %", value)
        self.alternate_zoom_percent.setCurrentIndex(2)
        self.alternate_zoom_percent.setToolTip(
            "Grossissement du plan serré pour « Zoom alterné » et « Alterné sur "
            "les temps ». 108 % : discret ; 135–150 % : très marqué."
        )
        self.copy_effects_button = QPushButton("Recopier les effets")
        self.copy_effects_button.setToolTip(
            "<b>Recopier ces effets partout</b><br>Les effets du clip sélectionné "
            "remplacent ceux des autres clips : les autres clips sélectionnés, "
            "sinon toute la piste. Un seul Ctrl+Z annule."
        )
        self.copy_effects_button.clicked.connect(self.copyEffectsRequested.emit)
        for button in (self.alternate_zoom_button, self.copy_effects_button):
            button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            button.setMinimumWidth(40)
        self.background_blur_button = QPushButton("Fond flou partout")
        self.background_blur_button.setToolTip(
            "<b>Fond flou partout</b><br>Chaque clip qui laisse des bandes noires "
            "(vidéo verticale dans un projet horizontal, ou l'inverse) reçoit un "
            "fond flou. Clips sélectionnés, sinon tout le montage."
        )
        self.background_blur_button.clicked.connect(self.backgroundBlurRequested.emit)
        self.ken_burns_button = QPushButton("Ken Burns photos")
        self.ken_burns_button.setToolTip(
            "<b>Ken Burns sur les photos</b><br>Toutes les photos du montage "
            "reçoivent un lent zoom avec déplacement, dans un sens différent "
            "d'une photo à l'autre."
        )
        self.ken_burns_button.clicked.connect(
            lambda: self.kenBurnsPhotosRequested.emit(str(self.recipe_intensity.currentData()))
        )
        for button in (self.alternate_zoom_button, self.copy_effects_button,
                       self.background_blur_button, self.ken_burns_button):
            button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            button.setMinimumWidth(40)
        quick.addWidget(self.alternate_zoom_button, 0, 0)
        quick.addWidget(self.copy_effects_button, 0, 1)
        quick.addWidget(self.background_blur_button, 1, 0)
        quick.addWidget(self.ken_burns_button, 1, 1)
        layout.addLayout(quick)
        layout.addWidget(self.alternate_zoom_percent)

    def _emit_recipe(self, key: str) -> None:
        self.recipeRequested.emit(
            key,
            str(self.recipe_intensity.currentData()),
            0 if self.recipe_whole_clip.isChecked()
            else int(round(self.recipe_duration.value() * 1_000_000)),
            bool(self.recipe_sound.isChecked()),
            # V0.10.5 : selon le clip sélectionné ; V0.11.4 : « Tout le clip ».
            "clips" if self.recipe_whole_clip.isChecked() else "auto",
            bool(self.recipe_motion_blur.isChecked()),
            float(self.alternate_zoom_percent.currentData()),
        )

    def _refresh_motion(self, clip: TimelineClip | None) -> list[str]:
        from cuvio.core.clip_effects import MOTION_GROUPS

        animated: list[tuple[str, str, int]] = []
        if clip is not None:
            for key, label, names in MOTION_GROUPS:
                moving = [n for n in names if clip.property_changes_over_time(n)]
                if moving:
                    points = max(len(clip.keyframes_for(n)) for n in moving)
                    animated.append((key, label, points))
        signature = tuple(animated)
        if signature != self._motion_signature:
            self._motion_signature = signature
            for row in self._motion_rows.values():
                self.motion_layout.removeWidget(row)
                row.hide()
                row.setParent(None)
                row.deleteLater()
            self._motion_rows = {}
            for key, label, points in animated:
                row = QWidget()
                line = QHBoxLayout(row)
                line.setContentsMargins(4, 0, 0, 0)
                text = QLabel(f"{label} · {points} points")
                text.setToolTip("Animation posée par un effet combiné ou à la main "
                                "(points visibles sur le clip dans la timeline).")
                remove = QToolButton()
                remove.setText("Retirer")
                remove.setToolTip("Supprimer cette animation (un seul Ctrl+Z).")
                remove.clicked.connect(
                    lambda _checked=False, k=key: self.animationRemoveRequested.emit(k))
                line.addWidget(text, 1)
                line.addWidget(remove)
                self.motion_layout.addWidget(row)
                self._motion_rows[key] = row
        recipes = list(clip.applied_recipes) if clip is not None else []
        has_any = bool(animated) or bool(clip is not None and clip.effects)
        self.recipes_label.setVisible(bool(recipes) and has_any)
        self.recipes_label.setText("Effets combinés posés : " + ", ".join(recipes))
        return [key for key, _l, _p in animated]

    def set_clip(self, clip: TimelineClip | None, playhead_us: int) -> None:
        self._updating = True
        try:
            effects = list(clip.effects) if clip is not None else []
            animated = self._refresh_motion(clip)
            self.hint.setVisible(clip is None or not (effects or animated))
            self.hint.setText(
                "Sélectionnez un clip pour lui ajouter des effets."
                if clip is None
                else "Aucun effet : utilisez « + Ajouter un effet »."
            )
            self.add_button.setEnabled(clip is not None)
            self.copy_effects_button.setEnabled(bool(effects))
            signature = tuple((item.id, item.kind) for item in effects)
            if signature != self._row_signature:
                self._row_signature = signature
                for row in self._rows.values():
                    self.rows_layout.removeWidget(row)
                    # Masquée tout de suite : la suppression différée n'a lieu
                    # qu'au retour dans la boucle d'évènements.
                    row.hide()
                    row.setParent(None)
                    row.deleteLater()
                self._rows = {}
                for item in effects:
                    row = _EffectRow(self, item.id, item.label)
                    spec = EFFECT_CATALOG.get(item.kind)
                    if spec is not None and not spec.animatable:
                        row.keyframe.hide()
                    if spec is not None:
                        row.setToolTip(spec.description)
                        row.enabled.setToolTip(
                            spec.description + "\nCase : activer / désactiver sans le perdre"
                        )
                    self.rows_layout.addWidget(row)
                    self._rows[item.id] = row
            if clip is None:
                return
            relative = int(playhead_us) - clip.timeline_start_us
            for index, item in enumerate(effects):
                row = self._rows[item.id]
                row.enabled.setChecked(bool(item.enabled))
                # Les flèches n'existent que s'il y a un ordre à changer.
                row.up.setVisible(len(effects) > 1)
                row.down.setVisible(len(effects) > 1)
                row.up.setEnabled(index > 0)
                row.down.setEnabled(index < len(effects) - 1)
                animated = clip.has_property_animation(item.property_name)
                inside = 0 <= relative <= clip.duration_us
                value = (
                    clip.property_value_at(item.property_name, int(playhead_us))
                    if animated and inside
                    else item.amount
                )
                if not row.slider.isSliderDown():
                    row.slider.setValue(int(round(value)))
                    row.value.setText(f"{int(round(value))} %")
                on_keyframe = any(
                    abs(point.time_us - relative) <= 1
                    for point in clip.keyframes_for(item.property_name)
                )
                row.keyframe.setChecked(on_keyframe)
                row.keyframe.setStyleSheet("color:#ffc24b;" if animated else "")
        finally:
            self._updating = False

    def amount_at(self, clip: TimelineClip, effect_id: str, playhead_us: int) -> float:
        effect = clip.effect(effect_id)
        if effect is None:
            return 0.0
        if clip.has_property_animation(effect.property_name):
            return clip.property_value_at(effect.property_name, int(playhead_us))
        return float(effect.amount)


__all__ = ["ClipEffectsPanel"]
