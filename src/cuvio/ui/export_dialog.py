from __future__ import annotations

import json
import re
import threading
from copy import deepcopy
from pathlib import Path

from PySide6.QtCore import QSettings, QThread, QTimer, Qt, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QSlider,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from cuvio.core.exceptions import ExportError
from cuvio.core.models import Project
from cuvio.core.timecode import format_time
from cuvio.engines.export_engine import ExportEngine, ExportSettings
from cuvio.engines.export_presets import (
    CODEC_LABELS,
    CONTAINERS,
    CONTAINER_LABELS,
    FIT_LABELS,
    FIT_MODES,
    FPS_CHOICES,
    PRESETS,
    PRESET_KEYS,
    PRESET_SHORT_NAMES,
    QUALITY_LABELS,
    QUALITY_LEVELS,
    RESOLUTION_CHOICES,
    ExportChoice,
    build_export_settings,
    codec_available,
    estimate_size_bytes,
    extra_output_path,
    format_size,
    is_hardware_encoder,
    preset_for,
    probe_encoders,
)

_SETTINGS_CHOICE = "export/choice_v060"
_SETTINGS_DIR = "export/last_dir"
_SETTINGS_EXTRAS = "export/extras_v061"
_CODEC_SHORT = {"h264": "H.264", "hevc": "H.265", "prores": "ProRes", "dnxhr": "DNxHR",
                "gif": "GIF", "none": "Audio"}


class ExportThread(QThread):
    progress = Signal(int, str)
    succeeded = Signal(str)
    failed = Signal(str)

    def __init__(
        self,
        engine: ExportEngine,
        project: Project,
        output: Path,
        settings: ExportSettings,
    ) -> None:
        super().__init__()
        self.engine = engine
        self.project = project
        self.output = output
        self.settings = settings
        self.cancel_event = threading.Event()

    def run(self) -> None:
        try:
            result = self.engine.export(
                self.project,
                self.output,
                progress_callback=lambda value, message: self.progress.emit(
                    value, message
                ),
                cancel_event=self.cancel_event,
                settings=self.settings,
            )
            self.succeeded.emit(str(result.output_path))
        except ExportError as exc:
            self.failed.emit(str(exc))
        except Exception as exc:  # noqa: BLE001 - final safety net for the worker thread
            self.failed.emit(f"Erreur inattendue pendant l’export : {exc}")

    def request_cancel(self) -> None:
        self.cancel_event.set()
        self.engine.cancel()


def parse_timecode(text: str) -> int | None:
    """« 83 », « 1:23 », « 01:02:03.5 » → microseconds (None if invalid)."""

    text = text.strip().replace(",", ".")
    if not text or not re.fullmatch(r"[0-9:.]+", text):
        return None
    parts = text.split(":")
    if len(parts) > 3:
        return None
    try:
        seconds = float(parts[-1] or 0)
        minutes = int(parts[-2]) if len(parts) >= 2 and parts[-2] else 0
        hours = int(parts[-3]) if len(parts) == 3 and parts[-3] else 0
    except ValueError:
        return None
    return max(0, round((hours * 3600 + minutes * 60 + seconds) * 1_000_000))


def short_time(value_us: int) -> str:
    text = format_time(value_us, show_milliseconds=True)[:-1]  # 00:01:02.35
    return text[3:] if text.startswith("00:") else text


class ExportDialog(QDialog):
    exportSucceeded = Signal(str)
    exportFailed = Signal(str)
    # V0.6.1: the dialog only prepares jobs; the queue exports them.
    jobsQueued = Signal(list)

    def __init__(
        self,
        engine: ExportEngine,
        project: Project,
        output: Path | None = None,
        parent: QWidget | None = None,
        *,
        selection_range: tuple[int, int] | None = None,
        work_area: tuple[int, int] | None = None,
        queue=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Export Cuvio")
        self.setModal(True)
        self.setMinimumWidth(540)
        # V0.12.4 : le choix actif est surligné en couleur (plus de petit point).
        self.setStyleSheet(
            "QRadioButton { padding: 5px 12px; border: 1px solid rgba(140,150,170,0.45);"
            " border-radius: 7px; }"
            "QRadioButton::indicator { width: 0px; height: 0px; }"
            "QRadioButton:checked { background: #752fed;"
            " color: #ffffff; border-color: #752fed;"
            " font-weight: 600; }"
            "QRadioButton:hover:!checked { background: rgba(140,150,170,0.18); }"
            "QRadioButton:disabled { color: rgba(140,150,170,0.6); }"
        )
        self.engine = engine
        self.project = project
        self.selection_range = selection_range
        self.work_area = work_area
        self.queue = queue
        self._encoders: dict | None = None
        self._export_settings: ExportSettings | None = None
        self._probe_thread = threading.Thread(target=self._probe, daemon=True)
        self._probe_thread.start()
        self._loading = True
        saved = self._saved_choice()

        # --- file
        file_label = QLabel("Fichier")
        file_label.setStyleSheet("font-weight: 600;")
        self.path_edit = QLineEdit(str(output or self._default_output(saved)))
        browse = QPushButton("Parcourir…")
        browse.clicked.connect(self._browse)
        file_row = QHBoxLayout()
        file_row.addWidget(self.path_edit, 1)
        file_row.addWidget(browse)

        # --- preset
        preset_label = QLabel("Préréglage")
        preset_label.setStyleSheet("font-weight: 600;")
        self.preset_combo = QComboBox()
        for preset in PRESETS:
            self.preset_combo.addItem(preset.label, preset.key)
        self.preset_hint = QLabel()
        self.preset_hint.setWordWrap(True)
        self.preset_hint.setStyleSheet("color: #9aa5b7;")

        # --- quality
        self.quality_label = QLabel("Qualité")
        self.quality_slider = QSlider(Qt.Orientation.Horizontal)
        self.quality_slider.setRange(0, len(QUALITY_LEVELS) - 1)
        self.quality_slider.setPageStep(1)
        self.quality_slider.setTickPosition(QSlider.TickPosition.TicksBelow)
        self.quality_value = QLabel()
        self.quality_value.setMinimumWidth(80)
        quality_row = QHBoxLayout()
        quality_row.addWidget(self.quality_label)
        quality_row.addWidget(self.quality_slider, 1)
        quality_row.addWidget(self.quality_value)

        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setStyleSheet("color: #cfd6e2;")

        # --- several formats at once (V0.6.1)
        self.extras_button = QToolButton()
        self.extras_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.extras_menu = QMenu(self.extras_button)
        self.extra_actions = {}
        for preset in PRESETS:
            action = self.extras_menu.addAction(preset.label)
            action.setCheckable(True)
            action.setData(preset.key)
            action.toggled.connect(lambda _checked: self._refresh_extras())
            self.extra_actions[preset.key] = action
        self.extras_button.setMenu(self.extras_menu)
        self.extras_hint = QLabel()
        self.extras_hint.setWordWrap(True)
        self.extras_hint.setStyleSheet("color: #9aa5b7;")
        extras_row = QHBoxLayout()
        extras_row.addWidget(self.extras_button)
        extras_row.addWidget(self.extras_hint, 1)

        # --- part of the montage
        part_label = QLabel("Partie à exporter")
        part_label.setStyleSheet("font-weight: 600;")
        self.part_all = QRadioButton("Tout le montage")
        self.part_selection = QRadioButton("Clips sélectionnés")
        self.part_custom = QRadioButton("De")
        self.part_work = QRadioButton("Espace de travail")
        self.part_group = QButtonGroup(self)
        for button in (self.part_all, self.part_work, self.part_selection, self.part_custom):
            self.part_group.addButton(button)
        self.part_all.setChecked(True)
        self.part_work.setVisible(work_area is not None)
        if work_area is not None:
            self.part_work.setText(
                f"Espace de travail ({short_time(work_area[0])} → {short_time(work_area[1])})"
            )
            self.part_work.setChecked(True)
        self.part_selection.setVisible(selection_range is not None)
        if selection_range is not None:
            self.part_selection.setText(
                f"Clips sélectionnés ({short_time(selection_range[0])} → "
                f"{short_time(selection_range[1])})"
            )
        total = project.timeline.duration_us
        self.range_start = QLineEdit(short_time(0))
        self.range_end = QLineEdit(short_time(total))
        for edit in (self.range_start, self.range_end):
            edit.setMaximumWidth(110)
            edit.setPlaceholderText("mm:ss")
            edit.textEdited.connect(lambda _text: self.part_custom.setChecked(True))
            edit.editingFinished.connect(self._refresh)
        part_row = QHBoxLayout()
        part_row.addWidget(self.part_all)
        part_row.addWidget(self.part_work)
        part_row.addWidget(self.part_selection)
        part_row.addStretch(1)
        custom_row = QHBoxLayout()
        custom_row.addWidget(self.part_custom)
        custom_row.addWidget(self.range_start)
        custom_row.addWidget(QLabel("à"))
        custom_row.addWidget(self.range_end)
        custom_row.addStretch(1)
        self.part_group.buttonToggled.connect(lambda *_args: self._refresh())

        # --- advanced
        self.advanced_button = QToolButton()
        self.advanced_button.setText("Réglages avancés")
        self.advanced_button.setCheckable(True)
        self.advanced_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.advanced_button.setArrowType(Qt.ArrowType.RightArrow)
        self.advanced = QFrame()
        form = QFormLayout(self.advanced)
        form.setContentsMargins(12, 0, 0, 0)
        self.codec_combo = QComboBox()
        self.container_combo = QComboBox()
        self.encoder_combo = QComboBox()
        self.encoder_combo.addItem("Carte graphique si possible (rapide)", True)
        self.encoder_combo.addItem("Processeur", False)
        self.resolution_combo = QComboBox()
        for key, label, _side in RESOLUTION_CHOICES:
            self.resolution_combo.addItem(label, key)
        self.fps_combo = QComboBox()
        for key, label in FPS_CHOICES:
            self.fps_combo.addItem(label if key == "project" else f"{label} i/s", key)
        self.fit_combo = QComboBox()
        for key in FIT_MODES:
            self.fit_combo.addItem(FIT_LABELS[key], key)
        form.addRow("Codec", self.codec_combo)
        form.addRow("Format", self.container_combo)
        form.addRow("Encodage", self.encoder_combo)
        form.addRow("Résolution", self.resolution_combo)
        form.addRow("Images/s", self.fps_combo)
        form.addRow("Si la forme change", self.fit_combo)
        self.advanced.setVisible(False)
        self.advanced_button.toggled.connect(self._toggle_advanced)

        # --- subtitles (V0.4.9.1)
        has_subtitles = bool(project.subtitles)
        self.subtitle_label = QLabel("Sous-titres")
        self.subtitle_label.setStyleSheet("font-weight: 600;")
        self.burn_checkbox = QCheckBox("Incruster les sous-titres dans la vidéo")
        self.burn_checkbox.setChecked(bool(project.subtitle_track.burn_in and project.subtitle_track.visible))
        reasons = []
        if not project.subtitle_track.visible:
            reasons.append("piste masquée")
        if not project.subtitle_track.burn_in:
            reasons.append("affichage désactivé")
        self.subtitle_hint = QLabel(
            "Décochée car " + " et ".join(reasons) + " dans le projet : cochez pour les incruster."
            if reasons else ""
        )
        self.subtitle_hint.setWordWrap(True)
        self.subtitle_hint.setStyleSheet("color: #f5c76b;")
        self.subtitle_hint.setVisible(has_subtitles and bool(reasons))
        self.sidecar_checkbox = QCheckBox("Créer aussi le fichier de sous-titres à côté de la vidéo")
        self.sidecar_format = QComboBox()
        self.sidecar_format.addItem("SRT (.srt)", ".srt")
        self.sidecar_format.addItem("WebVTT (.vtt)", ".vtt")
        self.sidecar_format.setEnabled(False)
        self.sidecar_checkbox.toggled.connect(self.sidecar_format.setEnabled)
        for widget in (self.subtitle_label, self.burn_checkbox, self.sidecar_checkbox, self.sidecar_format):
            widget.setVisible(has_subtitles)
        # V0.13.0 : plusieurs langues de sous-titres.
        from cuvio.core.subtitle_languages import find_track, project_languages, track_label

        self._languages = project_languages(project) if has_subtitles else []
        self.language_combo = QComboBox()
        for code in self._languages:
            track = find_track(project, code)
            origin = project.subtitle_translated_from if code == project.subtitle_language \
                else (track.translated_from if track else "")
            self.language_combo.addItem(track_label(code, origin), code)
        self.language_combo.setToolTip("Langue des sous-titres incrustés dans la vidéo.")
        self.per_language_checkbox = QCheckBox(
            "Une vidéo par langue (nom_FR.mp4, nom_EN.mp4…)")
        self.per_language_checkbox.setToolTip(
            "Ajoute à la file une vidéo par piste de sous-titres, chacune avec "
            "ses sous-titres incrustés.")
        self.per_language_checkbox.toggled.connect(
            lambda on: self.language_combo.setEnabled(not on))
        multi = len(self._languages) > 1
        self.language_label = QLabel("Langue")
        for widget in (self.language_label, self.language_combo, self.per_language_checkbox):
            widget.setVisible(multi)
        if multi:
            self.sidecar_checkbox.setText(
                "Créer aussi les fichiers de sous-titres (un par langue)")


        self.start_button = QPushButton("Exporter")
        self.start_button.setProperty("accent", True)
        self.start_button.clicked.connect(self._start_export)
        self.cancel_button = QPushButton("Annuler")
        self.cancel_button.clicked.connect(self._cancel)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.start_button)

        layout = QVBoxLayout(self)
        layout.setSpacing(8)
        layout.addWidget(file_label)
        layout.addLayout(file_row)
        layout.addSpacing(4)
        layout.addWidget(preset_label)
        layout.addWidget(self.preset_combo)
        layout.addWidget(self.preset_hint)
        layout.addLayout(quality_row)
        layout.addWidget(self.summary)
        layout.addLayout(extras_row)
        layout.addSpacing(4)
        layout.addWidget(part_label)
        layout.addLayout(part_row)
        layout.addLayout(custom_row)
        layout.addSpacing(4)
        layout.addWidget(self.advanced_button)
        layout.addWidget(self.advanced)
        layout.addSpacing(4)
        layout.addWidget(self.subtitle_label)
        layout.addWidget(self.burn_checkbox)
        language_row = QHBoxLayout()
        language_row.addWidget(self.language_label)
        language_row.addWidget(self.language_combo, 1)
        language_row.addWidget(self.per_language_checkbox)
        layout.addLayout(language_row)
        layout.addWidget(self.subtitle_hint)
        sidecar_row = QHBoxLayout()
        sidecar_row.addWidget(self.sidecar_checkbox, 1)
        sidecar_row.addWidget(self.sidecar_format)
        layout.addLayout(sidecar_row)
        layout.addLayout(buttons)

        self._apply_saved(saved)
        self._apply_saved_extras()
        self.preset_combo.currentIndexChanged.connect(self._preset_changed)
        self.quality_slider.valueChanged.connect(self._refresh)
        for combo in (self.container_combo, self.encoder_combo,
                      self.resolution_combo, self.fps_combo, self.fit_combo):
            combo.currentIndexChanged.connect(self._refresh)
        self.codec_combo.currentIndexChanged.connect(self._codec_changed)
        self._loading = False
        self._refresh()
        self._probe_timer = QTimer(self)
        self._probe_timer.setInterval(250)
        self._probe_timer.timeout.connect(self._probe_poll)
        self._probe_timer.start()

    # ------------------------------------------------------------------ probe
    def _probe(self) -> None:
        try:
            self._encoders = probe_encoders(self.engine.tools.ffmpeg)
        except Exception:  # noqa: BLE001 - no probe: software encoders only
            self._encoders = {}

    def _probe_poll(self) -> None:
        if self._probe_thread.is_alive():
            return
        self._probe_timer.stop()
        self._fill_codecs(keep=self.codec_combo.currentData())
        self._refresh()

    def _wait_for_probe(self) -> None:
        self._probe_thread.join(timeout=30)

    # ------------------------------------------------------------- settings
    @staticmethod
    def _settings() -> QSettings:
        return QSettings()

    def _saved_choice(self) -> dict:
        try:
            data = json.loads(str(self._settings().value(_SETTINGS_CHOICE, "") or "{}"))
        except (ValueError, TypeError):
            data = {}
        return data if isinstance(data, dict) else {}

    def _default_output(self, saved: dict) -> Path:
        folder = str(self._settings().value(_SETTINGS_DIR, "") or "")
        base = Path(folder) if folder and Path(folder).is_dir() else Path.home() / "Videos"
        if not base.is_dir():
            base = Path.home()
        preset = preset_for(str(saved.get("preset", "project")))
        container = saved.get("container") or preset.container
        name = re.sub(r'[<>:"/\\|?*]+', "_", self.project.name or "Export").strip() or "Export"
        return base / f"{name}.{container}"

    def _apply_saved(self, saved: dict) -> None:
        key = saved.get("preset", "project")
        index = self.preset_combo.findData(key if key in PRESET_KEYS else "project")
        self.preset_combo.setCurrentIndex(max(0, index))
        self._reset_from_preset()
        if saved.get("custom"):
            quality = saved.get("quality")
            if quality in QUALITY_LEVELS:
                self.quality_slider.setValue(QUALITY_LEVELS.index(quality))
            if saved.get("codec"):
                self._select(self.codec_combo, saved.get("codec"))
                self._fill_containers()
            if saved.get("container"):
                self._select(self.container_combo, saved.get("container"))
            if saved.get("hardware") is not None:
                self._select(self.encoder_combo, saved.get("hardware"))
            self._select(self.resolution_combo, saved.get("resolution"))
            self._select(self.fps_combo, saved.get("fps"))
            if saved.get("fit"):
                self._select(self.fit_combo, saved.get("fit"))

    def _save_choice(self) -> None:
        choice = self.current_choice()
        plain = ExportChoice(preset=choice.preset, range_start_us=choice.range_start_us,
                             range_end_us=choice.range_end_us)
        data = {
            "preset": choice.preset,
            "custom": choice != plain,
            "quality": choice.quality, "codec": choice.codec,
            "container": choice.container, "hardware": choice.hardware,
            "resolution": choice.resolution, "fps": choice.fps, "fit": choice.fit,
        }
        settings = self._settings()
        settings.setValue(_SETTINGS_CHOICE, json.dumps(data))
        settings.setValue(_SETTINGS_DIR, str(self.output.parent))

    @staticmethod
    def _select(combo: QComboBox, value) -> None:
        index = combo.findData(value)
        if index >= 0:
            combo.setCurrentIndex(index)

    # --------------------------------------------------------------- widgets
    def _toggle_advanced(self, shown: bool) -> None:
        self.advanced.setVisible(shown)
        self.advanced_button.setArrowType(
            Qt.ArrowType.DownArrow if shown else Qt.ArrowType.RightArrow
        )
        self.adjustSize()

    def _fill_codecs(self, keep: str | None = None) -> None:
        blocked = self.codec_combo.blockSignals(True)
        self.codec_combo.clear()
        for codec, label in CODEC_LABELS.items():
            if codec_available(codec, self._encoders):
                self.codec_combo.addItem(label, codec)
        self._select(self.codec_combo, keep)
        self.codec_combo.blockSignals(blocked)
        self._fill_containers()

    def _fill_containers(self) -> None:
        codec = self.codec_combo.currentData() or "h264"
        keep = self.container_combo.currentData()
        blocked = self.container_combo.blockSignals(True)
        self.container_combo.clear()
        for container in CONTAINERS[codec]:
            self.container_combo.addItem(CONTAINER_LABELS[container], container)
        self._select(self.container_combo, keep)
        self.container_combo.blockSignals(blocked)

    def _codec_changed(self) -> None:
        self._fill_containers()
        self._refresh()

    def _preset_changed(self) -> None:
        self._reset_from_preset()
        self._refresh()
        self._refresh_extras()

    # ----------------------------------------------------- several formats
    def _apply_saved_extras(self) -> None:
        try:
            keys = json.loads(str(self._settings().value(_SETTINGS_EXTRAS, "") or "[]"))
        except (ValueError, TypeError):
            keys = []
        for key in keys if isinstance(keys, list) else []:
            action = self.extra_actions.get(key)
            if action is not None:
                action.blockSignals(True)
                action.setChecked(True)
                action.blockSignals(False)
        self._refresh_extras()

    def extra_presets(self) -> list[str]:
        main = self.preset_combo.currentData()
        return [key for key, action in self.extra_actions.items()
                if action.isChecked() and key != main]

    def _refresh_extras(self) -> None:
        main = self.preset_combo.currentData()
        for key, action in self.extra_actions.items():
            action.setEnabled(key != main)
        extras = self.extra_presets()
        if extras:
            self.extras_button.setText(f"Autres formats en même temps ({len(extras)})")
            names = ", ".join(PRESET_SHORT_NAMES.get(key, key) for key in extras)
            self.extras_hint.setText(f"+ {names} (même partie, fichiers à côté)")
        else:
            self.extras_button.setText("Autres formats en même temps")
            self.extras_hint.setText("")

    def _reset_from_preset(self) -> None:
        preset = preset_for(self.preset_combo.currentData())
        widgets = (self.quality_slider, self.codec_combo, self.container_combo,
                   self.encoder_combo, self.resolution_combo, self.fps_combo, self.fit_combo)
        states = [widget.blockSignals(True) for widget in widgets]
        self.quality_slider.setValue(QUALITY_LEVELS.index(preset.quality))
        self._fill_codecs(keep=preset.codec)
        self._select(self.container_combo, preset.container)
        self._select(self.encoder_combo, preset.hardware)
        self.resolution_combo.setCurrentIndex(0)
        self.fps_combo.setCurrentIndex(0)
        self._select(self.fit_combo, preset.fit)
        for widget, state in zip(widgets, states):
            widget.blockSignals(state)
        self.preset_hint.setText(preset.hint)

    def current_choice(self) -> ExportChoice:
        preset = preset_for(self.preset_combo.currentData())
        start, end = self._range()
        quality = QUALITY_LEVELS[self.quality_slider.value()]
        codec = self.codec_combo.currentData() or preset.codec
        container = self.container_combo.currentData() or preset.container
        hardware = self.encoder_combo.currentData()
        fit = self.fit_combo.currentData() or preset.fit
        return ExportChoice(
            preset=preset.key,
            quality=None if quality == preset.quality else quality,
            codec=None if codec == preset.codec else codec,
            container=None if container == preset.container else container,
            resolution=self.resolution_combo.currentData() or "preset",
            fps=self.fps_combo.currentData() or "project",
            fit=None if fit == preset.fit else fit,
            hardware=None if hardware is None or hardware == preset.hardware else bool(hardware),
            range_start_us=start,
            range_end_us=end,
        )

    def _range(self) -> tuple[int, int]:
        if self.part_work.isChecked() and self.work_area is not None:
            return self.work_area
        if self.part_selection.isChecked() and self.selection_range is not None:
            return self.selection_range
        if self.part_custom.isChecked():
            start = parse_timecode(self.range_start.text())
            end = parse_timecode(self.range_end.text())
            if start is not None and end is not None and end > start:
                return start, end
        return 0, 0

    def current_settings(self) -> ExportSettings:
        return build_export_settings(self.project, self.current_choice(), self._encoders)

    def _refresh(self) -> None:
        if self._loading:
            return
        settings = self.current_settings()
        codec = settings.video_codec
        quality_shown = not settings.target_bitrate_kbps and not (
            codec == "none" and settings.audio_codec == "pcm_s16le"
        )
        for widget in (self.quality_label, self.quality_slider, self.quality_value):
            widget.setVisible(quality_shown)
        self.quality_value.setText(QUALITY_LABELS[settings.quality])
        video = codec != "none"
        self.resolution_combo.setEnabled(video)
        self.fps_combo.setEnabled(video)
        self.encoder_combo.setEnabled(codec in ("h264", "hevc"))
        self.fit_combo.setEnabled(
            video and (settings.final_width, settings.final_height)
            != (settings.width, settings.height)
        )
        self.burn_checkbox.setEnabled(video)
        self._fix_extension(settings.container)
        text = self._summary(settings)
        if self.part_custom.isChecked() and self._range() == (0, 0):
            text += "\nZone invalide : la fin doit être après le début."
        self.summary.setText(text)

    def _summary(self, settings: ExportSettings) -> str:
        duration = settings.duration_us(self.project)
        parts: list[str] = []
        if settings.video_codec != "none":
            fps = settings.fps_numerator / max(1, settings.fps_denominator)
            parts.append(f"{settings.final_width} × {settings.final_height}")
            parts.append(f"{fps:.2f}".rstrip("0").rstrip(".") + " i/s")
            codec = _CODEC_SHORT[settings.video_codec]
            if settings.video_codec in ("h264", "hevc"):
                if self._encoders is None and self.encoder_combo.currentData():
                    codec += " (recherche de la carte graphique…)"
                elif is_hardware_encoder(settings.video_encoder):
                    codec += " par la carte graphique"
                else:
                    codec += " par le processeur"
            parts.append(codec)
        elif settings.audio_codec == "pcm_s16le":
            parts.append("WAV 16 bits sans compression")
        else:
            parts.append(
                f"{settings.container.upper()} {settings.audio_bitrate.rstrip('k')} kb/s"
            )
        parts.append("durée " + short_time(duration).split(".")[0])
        estimate = estimate_size_bytes(settings, duration)
        if estimate is not None:
            size, exact = estimate
            if settings.target_size_mb:
                parts.append(f"{format_size(size)} au plus")
            else:
                parts.append(("" if exact else "≈ ") + format_size(size))
        if settings.target_bitrate_kbps and settings.target_bitrate_kbps <= 400:
            parts.append("vidéo longue : qualité très réduite pour tenir")
        return " • ".join(parts)

    def _fix_extension(self, container: str) -> None:
        text = self.path_edit.text().strip()
        if not text:
            return
        path = Path(text)
        if path.suffix.lower() != f".{container}":
            self.path_edit.setText(str(path.with_suffix(f".{container}")))

    def _browse(self) -> None:
        container = self.current_settings().container
        filename, _ = QFileDialog.getSaveFileName(
            self,
            "Exporter sous",
            self.path_edit.text(),
            f"{CONTAINER_LABELS[container]} (*.{container})",
        )
        if filename:
            self.path_edit.setText(filename)
            self._fix_extension(container)

    # ---------------------------------------------------------------- export
    @property
    def output(self) -> Path:
        return Path(self.path_edit.text().strip()).expanduser()

    def build_jobs(self) -> list:
        """Main export + the extra formats, ready for the queue."""

        from cuvio.services.export_queue import ExportJob

        settings = self.current_settings()
        self._export_settings = settings
        wanted = self.burn_checkbox.isChecked()
        output = self.output
        label = preset_for(self.preset_combo.currentData()).label
        multi = len(self._languages) > 1
        chosen = str(self.language_combo.currentData() or "") if multi else ""
        per_language = multi and self.per_language_checkbox.isChecked()
        codes = self._languages if per_language else [chosen]
        jobs = []
        taken = {str(output).lower()}
        project = self.project
        for index, code in enumerate(codes):
            project = self._language_project(code, wanted)
            path = output
            if per_language:
                path = output.with_name(f"{output.stem}_{code.upper()}{output.suffix}")
                taken.add(str(path).lower())
            sidecar = self.sidecar_path(path) if settings.video_codec != "none" else None
            extra = []
            if sidecar is not None and multi and not per_language:
                # Tous les fichiers de sous-titres à côté de la vidéo.
                extra = [
                    (path.with_name(f"{path.stem}.{other}{sidecar.suffix}"),
                     self.sidecar_cues(self._language_cues(other)))
                    for other in self._languages if other != code
                ]
            jobs.append(ExportJob(
                label=label + (f" ({code.upper()})" if per_language else ""),
                output=path, settings=settings, project=project,
                sidecar_path=sidecar,
                sidecar_cues=self.sidecar_cues(project.subtitles) if sidecar else [],
                extra_sidecars=extra,
            ))
        if per_language:
            project = self._language_project(chosen or self._languages[0], wanted)
        if self.queue is not None:
            taken |= self.queue.pending_outputs()
        start, end = self._range()
        for key in self.extra_presets():
            extra = build_export_settings(
                self.project, ExportChoice(preset=key, range_start_us=start, range_end_us=end),
                self._encoders,
            )
            path = extra_output_path(output, key, extra.container, taken)
            taken.add(str(path).lower())
            jobs.append(ExportJob(label=preset_for(key).label, output=path,
                                  settings=extra, project=project))
        return jobs

    def _start_export(self) -> None:
        if self.part_custom.isChecked() and self._range() == (0, 0):
            QMessageBox.warning(self, "Export", "La zone à exporter n’est pas valide.")
            return
        output = self.output
        if not self.path_edit.text().strip() or not output.parent.is_dir():
            QMessageBox.warning(self, "Export", "Choisissez un dossier existant pour le fichier.")
            return
        if self.queue is not None and str(output).lower() in self.queue.pending_outputs():
            QMessageBox.warning(self, "Export", "Ce fichier est déjà dans la file d’exports.")
            return
        if self._encoders is None:
            self.summary.setText("Recherche de la carte graphique…")
            self._wait_for_probe()
        jobs = self.build_jobs()
        existing = [job.output.name for job in jobs if Path(job.output).exists()]
        if existing:
            answer = QMessageBox.question(
                self, "Export",
                "Ces fichiers existent déjà :\n" + "\n".join(existing) + "\n\nLes remplacer ?",
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        self._save_choice()
        self._settings().setValue(_SETTINGS_EXTRAS, json.dumps(self.extra_presets()))
        if self.queue is not None:
            for job in jobs:
                self.queue.add(job)
        self.jobsQueued.emit(jobs)
        self.accept()

    def _cancel(self) -> None:
        super().reject()

    def sidecar_path(self, output: str | Path) -> Path | None:
        if not (self.project.subtitles and self.sidecar_checkbox.isChecked()):
            return None
        return Path(output).with_suffix(str(self.sidecar_format.currentData()))

    def _language_project(self, code: str, burn: bool):
        """Projet exporté : langue ``code`` active, incrustation choisie
        (le projet ouvert n'est jamais modifié)."""

        from cuvio.core.subtitle_languages import project_with_language

        project = self.project
        if code and code != project.subtitle_language:
            project = project_with_language(project, code)
        if project.subtitles and burn != bool(
            project.subtitle_track.burn_in and project.subtitle_track.visible
        ):
            project = deepcopy(project)
            project.subtitle_track.burn_in = burn
            project.subtitle_track.visible = True if burn else project.subtitle_track.visible
        return project

    def _language_cues(self, code: str):
        from cuvio.core.subtitle_languages import find_track

        if code == self.project.subtitle_language:
            return self.project.subtitles
        track = find_track(self.project, code)
        return track.cues if track else []

    def sidecar_cues(self, cues=None):
        """Captions of the exported part, moved to start at 0."""

        settings = self._export_settings
        cues = self.project.subtitles if cues is None else cues
        if settings is None or not settings.has_range:
            return cues
        start, end = settings.range_start_us, settings.range_end_us
        shifted = []
        for cue in cues:
            if cue.end_us <= start or cue.start_us >= end:
                continue
            item = deepcopy(cue)
            item.start_us = max(0, cue.start_us - start)
            item.end_us = min(end, cue.end_us) - start
            for word in item.words:
                word.start_us = max(0, word.start_us - start)
                word.end_us = max(word.start_us, word.end_us - start)
            shifted.append(item)
        return shifted


__all__ = ["ExportDialog", "ExportThread", "parse_timecode", "short_time"]
