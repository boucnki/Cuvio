"""« Son de la voix » (V0.13.5) : voix propre, musique sous la voix, volume.

Réglage simple en façade (intensité, un bouton par action) ; chaque étape de
la voix propre est dans « Avancé ». Les actions s'appliquent aux clips
sélectionnés, ou à tout le montage si rien n'est sélectionné.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QHBoxLayout, QLabel, QProgressBar,
    QPushButton, QToolButton, QVBoxLayout, QWidget,
)

from cuvio.core.audio_enhancement import (
    DEFAULT_VOICE_SETTINGS,
    VOICE_INTENSITIES,
    VOICE_INTENSITY_LABELS,
    VOICE_STEPS,
    normalized_voice_settings,
)


def _heading(text: str) -> QLabel:
    label = QLabel(text)
    label.setStyleSheet("font-weight:650; color:#e8f0ff; margin-top:4px;")
    return label


class VoicePanel(QWidget):
    analyzeRequested = Signal(object, object)         # ids des clips ([] = tout), réglages
    compareToggled = Signal(bool)                     # True : écouter sans voix propre
    cleanApplyRequested = Signal(object, object)      # ids, réglages
    cleanRemoveRequested = Signal(object)
    duckRequested = Signal(object, float, int)        # ids, dB, fondu (µs)
    duckRemoveRequested = Signal(object)
    loudnessRequested = Signal(object)
    cancelRequested = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._clip_ids: list[str] = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(7)
        self.target_label = QLabel("Tout le montage (aucun clip sélectionné).")
        self.target_label.setWordWrap(True)
        self.target_label.setStyleSheet("color:#9fb3d1;")
        layout.addWidget(self.target_label)

        # --- Voix propre
        layout.addWidget(_heading("Voix propre"))
        self.intensity_combo = QComboBox()
        for key in VOICE_INTENSITIES:
            self.intensity_combo.addItem(VOICE_INTENSITY_LABELS[key], key)
        self.intensity_combo.setCurrentIndex(VOICE_INTENSITIES.index("normal"))
        self.analyze_button = QPushButton("Analyser")
        self.analyze_button.setToolTip(
            "Écoute la voix (1 min par clip) : ronflement électrique, réglage conseillé.")
        row = QHBoxLayout()
        row.addWidget(QLabel("Intensité"))
        row.addWidget(self.intensity_combo, 1)
        row.addWidget(self.analyze_button)
        layout.addLayout(row)
        self.clean_button = QPushButton("Appliquer la voix propre")
        self.clean_button.setToolTip(
            "Débruitage, égaliseur, expandeur, compresseur, de-esser (et anti-ronflement "
            "si besoin). Même son au lecteur et à l’export. Un seul Ctrl+Z.")
        self.clean_remove_button = QPushButton("Retirer")
        row = QHBoxLayout()
        row.addWidget(self.clean_button, 1)
        row.addWidget(self.clean_remove_button)
        layout.addLayout(row)
        # V0.13.6 : entendre la différence (lecteur seulement).
        self.compare_button = QPushButton("Écouter sans la voix propre")
        self.compare_button.setCheckable(True)
        self.compare_button.setToolTip(
            "Enfoncé : le lecteur joue la voix d’origine ; relâché : la voix propre. "
            "Lance la lecture et alterne pour comparer. L’export n’est pas touché.")
        layout.addWidget(self.compare_button)
        self.effect_label = QLabel("")
        self.effect_label.setWordWrap(True)
        self.effect_label.setStyleSheet(
            "color:#d8f5e6; background:#16241d; padding:6px; border-radius:5px;")
        self.effect_label.setVisible(False)
        layout.addWidget(self.effect_label)
        self.advanced_button = QToolButton()
        self.advanced_button.setText("▸ Avancé")
        self.advanced_button.setCheckable(True)
        self.advanced_button.setStyleSheet("QToolButton { border:none; color:#9fb3d1; }")
        layout.addWidget(self.advanced_button)
        self.advanced = QWidget()
        advanced = QVBoxLayout(self.advanced)
        advanced.setContentsMargins(12, 0, 0, 0)
        advanced.setSpacing(4)
        self.step_checks: dict[str, QCheckBox] = {}
        for key, label, tip in VOICE_STEPS:
            check = QCheckBox(label)
            check.setToolTip(tip)
            check.setChecked(bool(DEFAULT_VOICE_SETTINGS[key]))
            self.step_checks[key] = check
            if key == "hum":
                self.hum_combo = QComboBox()
                self.hum_combo.addItem("50 Hz (Europe)", 50)
                self.hum_combo.addItem("60 Hz (Amérique)", 60)
                line = QHBoxLayout()
                line.addWidget(check)
                line.addWidget(self.hum_combo)
                line.addStretch(1)
                advanced.addLayout(line)
            else:
                advanced.addWidget(check)
        self.advanced.setVisible(False)
        layout.addWidget(self.advanced)
        self.advanced_button.toggled.connect(self._toggle_advanced)

        # --- Musique sous la voix
        layout.addWidget(_heading("Musique sous la voix"))
        self.depth_input = QDoubleSpinBox()
        self.depth_input.setRange(-40.0, -3.0)
        self.depth_input.setDecimals(0)
        self.depth_input.setSingleStep(1.0)
        self.depth_input.setValue(-15.0)
        self.depth_input.setSuffix(" dB")
        self.depth_input.setToolTip("De combien la musique baisse pendant que quelqu’un parle.")
        self.fade_input = QDoubleSpinBox()
        self.fade_input.setRange(0.1, 3.0)
        self.fade_input.setDecimals(1)
        self.fade_input.setSingleStep(0.1)
        self.fade_input.setValue(0.8)
        self.fade_input.setSuffix(" s")
        self.fade_input.setToolTip("Durée de la descente et de la remontée.")
        row = QHBoxLayout()
        row.addWidget(QLabel("Baisse"))
        row.addWidget(self.depth_input)
        row.addWidget(QLabel("Fondu"))
        row.addWidget(self.fade_input)
        layout.addLayout(row)
        self.duck_button = QPushButton("Baisser la musique sous la voix")
        self.duck_button.setToolTip(
            "Pose des images-clés de volume sur la musique et les sons de fond, visibles "
            "sur la timeline et modifiables. Passages parlés pris dans les sous-titres, "
            "sinon détectés dans les clips de voix. Un seul Ctrl+Z.")
        self.duck_remove_button = QPushButton("Retirer")
        row = QHBoxLayout()
        row.addWidget(self.duck_button, 1)
        row.addWidget(self.duck_remove_button)
        layout.addLayout(row)

        # --- Volume perçu
        layout.addWidget(_heading("Volume perçu"))
        self.loudness_button = QPushButton("Égaliser le volume")
        self.loudness_button.setToolTip(
            "Mesure le volume perçu de chaque clip (LUFS) et règle son gain : voix à "
            "−16 LUFS, musique à −24 LUFS. Un seul Ctrl+Z.")
        layout.addWidget(self.loudness_button)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setVisible(False)
        self.cancel_button = QPushButton("Annuler")
        self.cancel_button.setVisible(False)
        row = QHBoxLayout()
        row.addWidget(self.progress, 1)
        row.addWidget(self.cancel_button)
        layout.addLayout(row)
        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet("color:#b8c4d8;")
        layout.addWidget(self.status_label)

        self.analyze_button.clicked.connect(
            lambda: self.analyzeRequested.emit(list(self._clip_ids), self.settings()))
        self.compare_button.toggled.connect(self._compare_toggled)
        self.clean_button.clicked.connect(
            lambda: self.cleanApplyRequested.emit(list(self._clip_ids), self.settings()))
        self.clean_remove_button.clicked.connect(
            lambda: self.cleanRemoveRequested.emit(list(self._clip_ids)))
        self.duck_button.clicked.connect(lambda: self.duckRequested.emit(
            list(self._clip_ids), float(self.depth_input.value()),
            int(round(self.fade_input.value() * 1_000_000))))
        self.duck_remove_button.clicked.connect(
            lambda: self.duckRemoveRequested.emit(list(self._clip_ids)))
        self.loudness_button.clicked.connect(
            lambda: self.loudnessRequested.emit(list(self._clip_ids)))
        self.cancel_button.clicked.connect(self.cancelRequested.emit)

    # -- état ------------------------------------------------------------
    def settings(self) -> dict:
        values = {"intensity": self.intensity_combo.currentData() or "normal",
                  "hum_hz": int(self.hum_combo.currentData() or 50)}
        values.update({key: check.isChecked() for key, check in self.step_checks.items()})
        return normalized_voice_settings(values)

    def set_settings(self, settings: dict | None) -> None:
        values = normalized_voice_settings(settings)
        self.intensity_combo.setCurrentIndex(VOICE_INTENSITIES.index(values["intensity"]))
        self.hum_combo.setCurrentIndex(max(0, self.hum_combo.findData(values["hum_hz"])))
        for key, check in self.step_checks.items():
            check.setChecked(bool(values[key]))

    def set_selection(self, project, clip_ids) -> None:
        self._clip_ids = list(clip_ids or [])
        if not self._clip_ids:
            self.target_label.setText("Tout le montage (aucun clip sélectionné).")
            return
        self.target_label.setText(f"{len(self._clip_ids)} clip(s) sélectionné(s).")
        # Les réglages du premier clip déjà traité s'affichent.
        if project is not None:
            for clip in project.timeline.clips:
                if clip.id in self._clip_ids and clip.voice_settings:
                    self.set_settings(clip.voice_settings)
                    break

    def _compare_toggled(self, on: bool) -> None:
        self.compare_button.setText(
            "Écoute : voix d’origine (cliquer pour la voix propre)" if on
            else "Écouter sans la voix propre")
        self.compareToggled.emit(bool(on))

    def show_effect(self, effect: dict | None) -> None:
        """Bruit de fond et voix avant / après, mesurés sur le clip."""

        before = (effect or {}).get("before") or {}
        after = (effect or {}).get("after") or {}
        if before.get("noise_db") is None or after.get("noise_db") is None:
            self.effect_label.setVisible(False)
            return
        lines = [
            "Mesuré sur la première minute :",
            f"• bruit de fond {before['noise_db']:.0f} → {after['noise_db']:.0f} dB",
            f"• voix {before['voice_db']:.0f} → {after['voice_db']:.0f} dB",
            f"• écart voix / bruit {before['gap_db']:.0f} → {after['gap_db']:.0f} dB "
            + ("(plus c’est grand, plus la voix ressort)"),
        ]
        self.effect_label.setText("\n".join(lines))
        self.effect_label.setVisible(True)

    def suggest(self, result: dict) -> None:
        """Après « Analyser » : anti-ronflement coché s'il y en a un."""

        self.show_effect(result.get("effect"))
        frequency = result.get("hum_hz")
        self.step_checks["hum"].setChecked(bool(frequency))
        if frequency:
            self.hum_combo.setCurrentIndex(max(0, self.hum_combo.findData(int(frequency))))
            self.advanced_button.setChecked(True)
            self.set_status(
                f"Ronflement à {frequency} Hz trouvé ({result.get('hum_clips', 0)} clip(s)) : "
                "anti-ronflement coché. Cliquez sur « Appliquer la voix propre ».")
        else:
            self.set_status("Pas de ronflement électrique. Réglage conseillé : "
                            "Normal. Cliquez sur « Appliquer la voix propre ».")

    def set_running(self, running: bool, message: str = "") -> None:
        for button in (self.analyze_button, self.clean_button, self.clean_remove_button,
                       self.duck_button, self.duck_remove_button, self.loudness_button):
            button.setEnabled(not running)
        self.progress.setVisible(running)
        self.cancel_button.setVisible(running)
        if running:
            self.progress.setValue(0)
        if message:
            self.set_status(message)

    def set_progress(self, value: int, message: str = "") -> None:
        self.progress.setValue(max(0, min(100, int(value))))
        if message:
            self.set_status(message)

    def set_status(self, message: str) -> None:
        self.status_label.setText(str(message))

    def _toggle_advanced(self, shown: bool) -> None:
        self.advanced.setVisible(bool(shown))
        self.advanced_button.setText(("▾ " if shown else "▸ ") + "Avancé")


__all__ = ["VoicePanel"]
