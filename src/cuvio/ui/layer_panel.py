"""Onglet « Calque » (V0.10.7) : mode de fusion, incrustation, bordure, coins."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDoubleSpinBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from cuvio.core.layers import BLEND_MODES, blend_mode, layer_preset
from cuvio.core.models import TimelineClip


class LayerPanel(QWidget):
    layerChangeRequested = Signal(object)  # {"blend_mode": …, …}
    presetRequested = Signal(str)
    # V0.10.8 : masques
    maskDrawRequested = Signal(str)            # forme
    maskRedrawRequested = Signal(str, str)     # id, forme
    maskChangeRequested = Signal(str, object)  # id, valeurs
    maskRemoveRequested = Signal(str)
    # V0.10.9 : fond vert
    chromaToggleRequested = Signal(bool)
    chromaPickRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._clip: TimelineClip | None = None
        self._loading = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        title = QLabel("MODE DE FUSION")
        title.setObjectName("inspectorSectionTitle")
        layout.addWidget(title)
        self.blend_combo = QComboBox()
        for mode in BLEND_MODES:
            self.blend_combo.addItem(mode.label, mode.key)
        self.blend_combo.setToolTip(
            "Comment le clip se mélange avec les pistes du dessous.\n"
            "Produit : le blanc disparaît (ombres, textures).\n"
            "Écran / Ajout : le noir disparaît (flammes, fumée, lumières).\n"
            "Incrustation : contraste, garde les détails des deux images."
        )
        self.blend_combo.currentIndexChanged.connect(self._blend_changed)
        layout.addWidget(self.blend_combo)
        self.blend_hint = QLabel("")
        self.blend_hint.setObjectName("inspectorHint")
        self.blend_hint.setWordWrap(True)
        layout.addWidget(self.blend_hint)

        place = QLabel("INCRUSTATION EN UN CLIC")
        place.setObjectName("inspectorSectionTitle")
        layout.addWidget(place)
        hint = QLabel(
            "Image dans l’image : pose le clip sur une piste au-dessus (V2, V3…). "
            "Écran partagé : sélectionne 2 clips sur 2 pistes."
        )
        hint.setObjectName("inspectorHint")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        grid = QGridLayout()
        grid.setSpacing(4)
        self.preset_buttons: dict[str, QPushButton] = {}
        positions = [
            ("pip_haut_gauche", 0, 0), ("pip_haut_droite", 0, 1),
            ("pip_bas_gauche", 1, 0), ("pip_bas_droite", 1, 1),
            ("moitie_gauche", 2, 0), ("moitie_droite", 2, 1),
            ("moitie_haut", 3, 0), ("moitie_bas", 3, 1),
        ]
        for key, row, column in positions:
            preset = layer_preset(key)
            button = QPushButton(preset.label if preset else key)
            button.clicked.connect(lambda _=False, k=key: self.presetRequested.emit(k))
            grid.addWidget(button, row, column)
            self.preset_buttons[key] = button
        duo_side = QPushButton("◫ Côte à côte (2 clips)")
        duo_side.setToolTip("2 clips sélectionnés : piste du dessous à gauche, l’autre à droite")
        duo_side.clicked.connect(lambda: self.presetRequested.emit("duo_cote"))
        duo_stack = QPushButton("⊟ Haut / bas (2 clips)")
        duo_stack.setToolTip("2 clips sélectionnés : piste du dessous en haut, l’autre en bas")
        duo_stack.clicked.connect(lambda: self.presetRequested.emit("duo_haut_bas"))
        grid.addWidget(duo_side, 4, 0)
        grid.addWidget(duo_stack, 4, 1)
        full = QPushButton(layer_preset("plein_cadre").label)
        full.setToolTip("Remet le clip en plein cadre (position, taille, recadrage, bordure)")
        full.clicked.connect(lambda: self.presetRequested.emit("plein_cadre"))
        grid.addWidget(full, 5, 0, 1, 2)
        self.preset_buttons.update({"duo_cote": duo_side, "duo_haut_bas": duo_stack,
                                    "plein_cadre": full})
        layout.addLayout(grid)

        # V0.10.9 : fond vert.
        key_title = QLabel("FOND VERT")
        key_title.setObjectName("inspectorSectionTitle")
        layout.addWidget(key_title)
        self.chroma_check = QCheckBox("Retirer le fond vert (ou bleu)")
        self.chroma_check.setToolTip(
            "La couleur du fond est trouvée toute seule ; corrige-la avec la pipette "
            "si besoin. Pose le clip sur une piste au-dessus de ton décor."
        )
        self.chroma_check.clicked.connect(lambda value: self.chromaToggleRequested.emit(bool(value)))
        layout.addWidget(self.chroma_check)
        key_row = QHBoxLayout()
        key_row.setSpacing(4)
        self.chroma_swatch = QPushButton("")
        self.chroma_swatch.setFixedWidth(40)
        self.chroma_swatch.setToolTip("Couleur du fond retirée (clic : choisir)")
        self.chroma_swatch.clicked.connect(self._pick_chroma_dialog)
        key_row.addWidget(self.chroma_swatch)
        self.chroma_pick = QPushButton("💧 Pipette")
        self.chroma_pick.setToolTip("Clique ensuite sur le fond, dans le lecteur")
        self.chroma_pick.clicked.connect(self.chromaPickRequested)
        key_row.addWidget(self.chroma_pick)
        for label, value in (("Vert", "#00b140"), ("Bleu", "#0047bb")):
            button = QPushButton(label)
            button.setToolTip(f"Fond {label.lower()} standard")
            button.clicked.connect(lambda _=False, v=value: self._emit(
                {"chroma_color": v, "chroma_enabled": True}))
            key_row.addWidget(button)
            setattr(self, f"chroma_{label.lower()}", button)
        layout.addLayout(key_row)
        key_form = QGridLayout()
        key_form.setSpacing(4)
        self.chroma_inputs: dict[str, QDoubleSpinBox] = {}
        for row, (name, label, tip) in enumerate((
            ("chroma_tolerance", "Tolérance",
             "Plus haut : retire plus de nuances du fond (trop haut : mange le sujet)"),
            ("chroma_softness", "Bords doux", "Adoucit le contour du sujet"),
            ("chroma_spill", "Reflet vert", "Retire le reflet vert sur le sujet (cheveux, bords)"),
        )):
            key_form.addWidget(QLabel(label), row, 0)
            box = QDoubleSpinBox()
            box.setRange(0.0, 100.0)
            box.setDecimals(0)
            box.setSingleStep(5.0)
            box.setSuffix(" %")
            box.setToolTip(tip)
            box.valueChanged.connect(self._chroma_changed)
            box.editingFinished.connect(self._commit_chroma_now)
            key_form.addWidget(box, row, 1)
            self.chroma_inputs[name] = box
        layout.addLayout(key_form)
        self._chroma_timer = QTimer(self)
        self._chroma_timer.setSingleShot(True)
        self._chroma_timer.setInterval(400)
        self._chroma_timer.timeout.connect(self._commit_chroma)

        # V0.10.7.1 : son quand deux clips se superposent (gaming + caméra).
        sound_title = QLabel("SON")
        sound_title.setObjectName("inspectorSectionTitle")
        layout.addWidget(sound_title)
        self.sound_combo = QComboBox()
        self.sound_combo.addItem("Les deux sons", "both")
        self.sound_combo.addItem("Seulement ce clip", "this")
        self.sound_combo.addItem("Seulement le clip du dessous", "lower")
        self.sound_combo.setToolTip(
            "Quand ce clip est au-dessus d’un autre (V2 sur V1) :\n"
            "Les deux sons : jeu + caméra, les deux s’entendent.\n"
            "Seulement ce clip : le son du dessous est coupé pendant ce clip.\n"
            "Seulement le clip du dessous : ce clip est muet."
        )
        self.sound_combo.currentIndexChanged.connect(self._sound_changed)
        layout.addWidget(self.sound_combo)

        frame_title = QLabel("BORDURE ET COINS")
        frame_title.setObjectName("inspectorSectionTitle")
        layout.addWidget(frame_title)
        form = QGridLayout()
        form.setSpacing(4)
        form.addWidget(QLabel("Coins arrondis"), 0, 0)
        self.radius_input = QDoubleSpinBox()
        self.radius_input.setRange(0.0, 100.0)
        self.radius_input.setSingleStep(5.0)
        self.radius_input.setDecimals(0)
        self.radius_input.setSuffix(" %")
        self.radius_input.setToolTip("0 % : coins droits ; 100 % : bords en demi-cercle")
        form.addWidget(self.radius_input, 0, 1)
        form.addWidget(QLabel("Bordure"), 1, 0)
        self.border_input = QDoubleSpinBox()
        self.border_input.setRange(0.0, 20.0)
        self.border_input.setSingleStep(0.5)
        self.border_input.setDecimals(1)
        self.border_input.setSuffix(" %")
        self.border_input.setToolTip("Épaisseur, en % du plus petit côté du clip")
        form.addWidget(self.border_input, 1, 1)
        form.addWidget(QLabel("Couleur"), 2, 0)
        colour_row = QHBoxLayout()
        self.color_button = QPushButton("")
        self.color_button.setFixedWidth(46)
        self.color_button.setToolTip("Couleur de la bordure")
        self.color_button.clicked.connect(self._pick_color)
        colour_row.addWidget(self.color_button)
        # V0.10.7.1 : pas de bordure du tout, en un clic.
        self.no_border_button = QPushButton("Aucune")
        self.no_border_button.setToolTip("Retirer la bordure (épaisseur 0)")
        self.no_border_button.clicked.connect(self._no_border)
        colour_row.addWidget(self.no_border_button)
        for value in ("#ffffff", "#000000", "#ff8a3d", "#ffd23f"):
            swatch = QPushButton("")
            swatch.setFixedSize(22, 22)
            swatch.setStyleSheet(
                f"background:{value};border:1px solid #556;border-radius:3px;"
            )
            swatch.setToolTip(value)
            swatch.clicked.connect(lambda _=False, v=value: self._emit({"border_color": v}))
            colour_row.addWidget(swatch)
        colour_row.addStretch(1)
        form.addLayout(colour_row, 2, 1)
        layout.addLayout(form)

        # V0.10.8 : masques.
        mask_title = QLabel("MASQUES")
        mask_title.setObjectName("inspectorSectionTitle")
        layout.addWidget(mask_title)
        mask_hint = QLabel(
            "Garde (ou retire) une zone du clip. Choisis une forme puis dessine-la "
            "dans le lecteur. Contour orange : zone gardée ; rouge : zone retirée."
        )
        mask_hint.setObjectName("inspectorHint")
        mask_hint.setWordWrap(True)
        layout.addWidget(mask_hint)
        shapes = QHBoxLayout()
        shapes.setSpacing(4)
        self.mask_buttons: list[QPushButton] = []
        for shape, label in (("rect", "▭ Rectangle"), ("ellipse", "◯ Ellipse"),
                             ("rounded", "▢ Arrondi")):
            button = QPushButton(label)
            button.setToolTip("Dessiner ce masque dans le lecteur")
            button.clicked.connect(lambda _=False, sh=shape: self.maskDrawRequested.emit(sh))
            shapes.addWidget(button)
            self.mask_buttons.append(button)
        layout.addLayout(shapes)
        self.mask_rows = QVBoxLayout()
        self.mask_rows.setSpacing(4)
        layout.addLayout(self.mask_rows)
        self._mask_signature: tuple = ()
        self._border_color = "#ffffff"
        self._paint_color()

        # Une seule modification (et un seul Ctrl+Z) par réglage : la valeur
        # part 0,4 s après la dernière flèche ou frappe.
        self._frame_timer = QTimer(self)
        self._frame_timer.setSingleShot(True)
        self._frame_timer.setInterval(400)
        self._frame_timer.timeout.connect(self._commit_frame)
        self.radius_input.valueChanged.connect(self._frame_changed)
        self.border_input.valueChanged.connect(self._frame_changed)
        self.radius_input.editingFinished.connect(self._commit_now)
        self.border_input.editingFinished.connect(self._commit_now)
        layout.addStretch(1)
        self.set_clip(None)

    # -- état ---------------------------------------------------------------

    def set_clip(self, clip: TimelineClip | None, selected_count: int = 1) -> None:
        typing = self._frame_timer.isActive()
        if typing and (clip is None or self._clip is None or clip.id != self._clip.id):
            # Autre clip pendant une frappe : la valeur visait l'ancien clip.
            self._frame_timer.stop()
            typing = False
        self._clip = clip
        self._loading = True
        try:
            enabled = clip is not None
            for widget in (self.blend_combo, self.radius_input, self.border_input,
                           self.color_button, self.no_border_button, self.sound_combo,
                           *self.mask_buttons, self.chroma_check):
                widget.setEnabled(enabled)
            self._show_chroma(clip)
            self._show_masks(clip)
            for key, button in self.preset_buttons.items():
                button.setEnabled(enabled or (selected_count >= 2 and key.startswith("duo")))
            if clip is None:
                self.blend_combo.setCurrentIndex(0)
                self.radius_input.setValue(0.0)
                self.border_input.setValue(0.0)
                self.blend_hint.setText("Sélectionne un clip vidéo.")
                return
            index = self.blend_combo.findData(clip.blend_mode)
            self.blend_combo.setCurrentIndex(max(0, index))
            sound = "lower" if clip.muted else ("both" if clip.keep_lower_audio else "this")
            self.sound_combo.setCurrentIndex(max(0, self.sound_combo.findData(sound)))
            if not typing:  # ne pas écraser une valeur en cours de frappe
                self.radius_input.setValue(float(clip.corner_radius_percent))
                self.border_input.setValue(float(clip.border_percent))
            self._border_color = clip.border_color
            self._paint_color()
            self._update_hint()
        finally:
            self._loading = False

    # -- fond vert ------------------------------------------------------------

    def _show_chroma(self, clip: TimelineClip | None) -> None:
        on = bool(clip is not None and clip.chroma_enabled)
        self.chroma_check.setChecked(on)
        for widget in (self.chroma_swatch, self.chroma_pick, self.chroma_vert,
                       self.chroma_bleu, *self.chroma_inputs.values()):
            widget.setEnabled(clip is not None)
        colour = clip.chroma_color if clip is not None else "#00b140"
        self.chroma_swatch.setStyleSheet(
            f"background:{colour};border:1px solid #556;border-radius:3px;min-height:20px;"
        )
        if clip is not None and not self._chroma_timer.isActive():
            for name, box in self.chroma_inputs.items():
                box.setValue(float(getattr(clip, name)))

    def _chroma_changed(self) -> None:
        if not self._loading:
            self._chroma_timer.start()

    def _commit_chroma_now(self) -> None:
        if self._chroma_timer.isActive():
            self._chroma_timer.stop()
            self._commit_chroma()

    def _commit_chroma(self) -> None:
        if self._clip is None:
            return
        values = {name: float(box.value()) for name, box in self.chroma_inputs.items()}
        if all(abs(v - getattr(self._clip, n)) < 1e-6 for n, v in values.items()):
            return
        values["chroma_enabled"] = True  # régler, c'est vouloir l'incrustation
        self._emit(values)

    def _pick_chroma_dialog(self) -> None:
        if self._clip is None:
            return
        colour = QColorDialog.getColor(QColor(self._clip.chroma_color), self, "Couleur du fond")
        if colour.isValid():
            self._emit({"chroma_color": colour.name(), "chroma_enabled": True})

    # -- masques --------------------------------------------------------------

    def _show_masks(self, clip: TimelineClip | None) -> None:
        masks = list(clip.masks) if clip is not None else []
        signature = (clip.id if clip else None,
                     tuple((m.id, m.shape, m.mode, m.invert, round(m.feather_percent, 2))
                           for m in masks))
        if signature == self._mask_signature:
            return
        self._mask_signature = signature
        while self.mask_rows.count():
            item = self.mask_rows.takeAt(0)
            if item.widget() is not None:
                item.widget().hide()
                item.widget().deleteLater()
        from cuvio.core.layers import MASK_MODES, MASK_SHAPES

        for index, mask in enumerate(masks, start=1):
            row = QWidget()
            row.setObjectName("maskRow")
            row.setStyleSheet(
                "#maskRow{background:#151b25;border:1px solid #2a3547;border-radius:6px;}"
                "#maskRow QLabel, #maskRow QCheckBox{background:transparent;}"
            )
            grid = QGridLayout(row)
            grid.setContentsMargins(6, 4, 6, 4)
            grid.setSpacing(4)
            grid.addWidget(QLabel(f"{index}. {MASK_SHAPES.get(mask.shape, mask.shape)}"), 0, 0, 1, 2)
            redraw = QPushButton("Redessiner")
            redraw.setToolTip("Redessiner la zone de ce masque dans le lecteur")
            redraw.clicked.connect(
                lambda _=False, mid=mask.id, sh=mask.shape: self.maskRedrawRequested.emit(mid, sh)
            )
            grid.addWidget(redraw, 0, 2)
            remove = QPushButton("✕")
            remove.setFixedWidth(28)
            remove.setToolTip("Supprimer ce masque")
            remove.clicked.connect(lambda _=False, mid=mask.id: self.maskRemoveRequested.emit(mid))
            grid.addWidget(remove, 0, 3)
            mode = QComboBox()
            for key, label in MASK_MODES.items():
                mode.addItem(label, key)
            mode.setCurrentIndex(max(0, mode.findData(mask.mode)))
            mode.setToolTip("Ajouter : la zone est gardée. Retirer : elle est enlevée.")
            mode.currentIndexChanged.connect(
                lambda _=0, mid=mask.id, box=mode: self.maskChangeRequested.emit(
                    mid, {"mode": box.currentData()})
            )
            grid.addWidget(mode, 1, 0)
            invert = QCheckBox("Inverser")
            invert.setChecked(mask.invert)
            invert.setToolTip("Garder l’extérieur de la forme au lieu de l’intérieur")
            invert.clicked.connect(
                lambda value, mid=mask.id: self.maskChangeRequested.emit(mid, {"invert": bool(value)})
            )
            grid.addWidget(invert, 1, 1)
            feather = QDoubleSpinBox()
            feather.setRange(0.0, 50.0)
            feather.setDecimals(0)
            feather.setSingleStep(2.0)
            feather.setSuffix(" % doux")
            feather.setValue(mask.feather_percent)
            feather.setToolTip("Bord adouci (0 % : net)")
            feather.editingFinished.connect(
                lambda mid=mask.id, box=feather: self._feather_done(mid, box)
            )
            grid.addWidget(feather, 1, 2, 1, 2)
            self.mask_rows.addWidget(row)

    def _feather_done(self, mask_id: str, box: QDoubleSpinBox) -> None:
        if self._clip is None:
            return
        mask = next((m for m in self._clip.masks if m.id == mask_id), None)
        if mask is not None and abs(mask.feather_percent - box.value()) > 1e-6:
            self.maskChangeRequested.emit(mask_id, {"feather_percent": float(box.value())})

    def _update_hint(self) -> None:
        mode = blend_mode(self.blend_combo.currentData())
        self.blend_hint.setText(
            mode.hint.capitalize() + "." if mode.hint
            else "Le clip recouvre les pistes du dessous."
        )

    # -- modifications ------------------------------------------------------

    def _emit(self, values: dict) -> None:
        if self._loading or self._clip is None:
            return
        if "border_color" in values:
            self._border_color = values["border_color"]
            self._paint_color()
            if self.border_input.value() <= 0:
                # Choisir une couleur sans épaisseur ne montrerait rien.
                values = {**values, "border_percent": 1.5}
                self._loading = True
                self.border_input.setValue(1.5)
                self._loading = False
        self.layerChangeRequested.emit(values)

    def _sound_changed(self) -> None:
        choice = self.sound_combo.currentData()
        self._emit({
            "keep_lower_audio": choice == "both",
            "muted": choice == "lower",
        })

    def _no_border(self) -> None:
        self._loading = True
        self.border_input.setValue(0.0)
        self._loading = False
        self._emit({"border_percent": 0.0})

    def _blend_changed(self) -> None:
        self._update_hint()
        self._emit({"blend_mode": self.blend_combo.currentData()})

    def _frame_changed(self) -> None:
        if not self._loading:
            self._frame_timer.start()

    def _commit_now(self) -> None:
        if self._frame_timer.isActive():
            self._frame_timer.stop()
            self._commit_frame()

    def _commit_frame(self) -> None:
        if self._clip is None:
            return
        values = {
            "corner_radius_percent": float(self.radius_input.value()),
            "border_percent": float(self.border_input.value()),
        }
        if (abs(values["corner_radius_percent"] - self._clip.corner_radius_percent) < 1e-6
                and abs(values["border_percent"] - self._clip.border_percent) < 1e-6):
            return
        self._emit(values)

    def _pick_color(self) -> None:
        colour = QColorDialog.getColor(QColor(self._border_color), self, "Couleur de la bordure")
        if colour.isValid():
            self._emit({"border_color": colour.name()})

    def _paint_color(self) -> None:
        self.color_button.setStyleSheet(
            f"background:{self._border_color};border:1px solid #556;border-radius:3px;"
            "min-height:20px;"
        )


__all__ = ["LayerPanel"]
