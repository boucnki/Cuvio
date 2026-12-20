"""V1.12.0 : fenêtres de la carte d'ennui et de « Copier le style d'une vidéo ».

Les calculs (son du montage, rires, mouvement, vidéo de référence) tournent
dans un fil à part avec une barre de progression annulable (voir
``pro_tools._run``) ; la timeline ne change qu'à la fin, en une étape
d'annulation.
"""

from __future__ import annotations

import tempfile
import threading
from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QLabel, QListWidget,
    QListWidgetItem, QPushButton, QVBoxLayout, QWidget,
)

from cuvio.ui.pro_tools import _run

VIDEO_FILTER = ("Vidéos (*.mp4 *.mov *.mkv *.webm *.m4v *.avi *.mts *.wmv *.3gp);;"
                "Tous les fichiers (*)")


def _render_levels(snapshot, worker, start: int, span: int, text: str):
    """Son du montage (16 kHz) → niveaux 10/s et chemin du WAV."""

    from cuvio.engines.export_engine import ExportEngine

    folder = Path(tempfile.mkdtemp(prefix="cuvio-ennui-"))
    wav = folder / "montage.wav"
    stop_render = threading.Event()

    def rendering(percent: int, _text: str = "") -> None:
        if worker.stop:
            stop_render.set()
        worker.progressed.emit(start + int(span * max(0, min(100, int(percent))) / 100), text)

    ExportEngine().render_audio_mix(snapshot, wav, rendering, stop_render, normalize=False)
    return wav, folder


def _cleanup(wav: Path, folder: Path) -> None:
    try:
        wav.unlink()
        folder.rmdir()
    except OSError:
        pass


# == carte d'ennui ===========================================================================


def attention_job(project, ffmpeg: str, *, use_laughs: bool = True):
    """Analyse (dans le fil) ; rend un ``AttentionReport``."""

    from cuvio.core.models.project import Project
    from cuvio.services import attention_map, highlights

    snapshot = Project.from_dict(project.to_dict())
    context = attention_map.collect_context(snapshot)

    def job(worker):
        worker.progressed.emit(2, "J'écoute le montage…")
        wav, folder = _render_levels(snapshot, worker, 2, 33, "J'écoute le montage…")
        if worker.stop:
            return None

        def analysing(fraction: float, text: str) -> None:
            worker.progressed.emit(35 + int(58 * fraction), text)

        try:
            signals = highlights.collect_signals(snapshot, wav, ffmpeg=ffmpeg or None,
                                                 cancel=lambda: worker.stop,
                                                 use_laughs=use_laughs, progress=analysing)
        finally:
            _cleanup(wav, folder)
        if worker.stop:
            return None
        worker.progressed.emit(95, "Je cherche où l'attention baisse…")
        return attention_map.analyze(signals, **context)

    return job


class RiskCurve(QWidget):
    """Le montage de gauche à droite : vert = ça tient, orange / rouge = on décroche."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.risk = []
        self.setMinimumHeight(42)

    def set_risk(self, risk) -> None:
        self.risk = [float(v) for v in risk]
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#141021"))
        if not self.risk:
            return
        width = self.width() / len(self.risk)
        height = self.height() - 4
        for index, value in enumerate(self.risk):
            colour = QColor("#ef4444") if value >= 0.72 else (
                QColor("#f59e0b") if value >= 0.5 else QColor("#22c55e"))
            bar = max(3.0, height * max(0.08, value))
            painter.fillRect(QRectF(index * width, self.height() - 2 - bar, max(1.0, width - 0.5),
                                    bar), colour)
        painter.end()


def _clock(us: int) -> str:
    seconds = max(0, us) / 1e6
    return f"{int(seconds // 60)}:{seconds % 60:04.1f}"


class AttentionDialog(QDialog):
    def __init__(self, window, report) -> None:
        super().__init__(window)
        self.window = window
        self.report = report
        self.setWindowTitle("Carte d'ennui")
        self.setMinimumWidth(560)
        layout = QVBoxLayout(self)
        self.headline = QLabel()
        self.headline.setWordWrap(True)
        layout.addWidget(self.headline)
        self.curve = RiskCurve()
        layout.addWidget(self.curve)
        hint = QLabel("Orange : l'attention baisse. Rouge : on décroche. Double-clic pour y aller ; "
                      "les corrections sont annulables (Ctrl+Z).")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #9aa5b7;")
        layout.addWidget(hint)
        self.zone_list = QListWidget()
        self.zone_list.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        self.zone_list.itemDoubleClicked.connect(self._go)
        layout.addWidget(self.zone_list, 1)
        row = QHBoxLayout()
        self.fix_selected = QPushButton("Corriger la sélection")
        self.fix_red = QPushButton("Corriger tout le rouge")
        self.fix_all = QPushButton("Tout corriger")
        self.again = QPushButton("Réanalyser")
        for button in (self.fix_selected, self.fix_red, self.fix_all, self.again):
            row.addWidget(button)
        layout.addLayout(row)
        self.fix_selected.clicked.connect(lambda: self._fix(self._selected()))
        self.fix_red.clicked.connect(lambda: self._fix([z for z in self._open() if z.level == "rouge"]))
        self.fix_all.clicked.connect(lambda: self._fix(self._open()))
        self.again.clicked.connect(self._again)
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.button(QDialogButtonBox.StandardButton.Close).setText("Fermer")
        close.rejected.connect(self.close)
        layout.addWidget(close)
        self.refresh()

    # -- affichage ------------------------------------------------------------------------

    def _open(self):
        return [z for z in self.report.zones if not z.fixed and z.fix]

    def refresh(self) -> None:
        report = self.report
        red = sum(1 for z in report.zones if z.level == "rouge" and not z.fixed)
        orange = sum(1 for z in report.zones if z.level != "rouge" and not z.fixed)
        self.headline.setText(
            f"<b>Attention estimée : {report.score}/100</b> — {report.verdict}<br>"
            f"{red} passage(s) rouge(s), {orange} orange(s).")
        self.curve.set_risk(report.risk)
        self.zone_list.clear()
        for index, zone in enumerate(report.zones):
            mark = "✔" if zone.fixed else ("●")
            fix = "corrigé" if zone.fixed else (zone.fix_label or "à revoir à la main")
            item = QListWidgetItem(
                f"{mark}  {_clock(zone.start_us)} → {_clock(zone.end_us)}   {zone.label} — "
                f"{', '.join(zone.reasons)}   [{fix}]")
            item.setData(Qt.ItemDataRole.UserRole, index)
            if zone.fixed:
                item.setForeground(QColor("#6b7280"))
            else:
                item.setForeground(QColor("#f87171") if zone.level == "rouge" else QColor("#fbbf24"))
            self.zone_list.addItem(item)
        has_open = bool(self._open())
        self.fix_all.setEnabled(has_open)
        self.fix_red.setEnabled(any(z.level == "rouge" for z in self._open()))
        show_zones(self.window, report)

    def _selected(self):
        zones = []
        for item in self.zone_list.selectedItems():
            zone = self.report.zones[int(item.data(Qt.ItemDataRole.UserRole))]
            if not zone.fixed and zone.fix:
                zones.append(zone)
        return zones

    def _go(self, item) -> None:
        zone = self.report.zones[int(item.data(Qt.ItemDataRole.UserRole))]
        self.window.playback.seek_timeline(int(zone.start_us))

    def _fix(self, zones) -> None:
        if not zones:
            return
        window = self.window
        window._attention_applying = True
        try:
            window.controller.apply_attention_fixes(zones, self.report.zones)
        finally:
            window._attention_applying = False
        self.refresh()

    def _again(self) -> None:
        self.close()
        start_attention_map(self.window)


def show_zones(window, report) -> None:
    view = getattr(getattr(window, "timeline_panel", None), "view", None)
    if view is None or not hasattr(view, "set_attention_zones"):
        return
    zones = [] if report is None else [(z.start_us, z.end_us, z.level)
                                       for z in report.zones if not z.fixed]
    view.set_attention_zones(zones)


def _watch_edits(window) -> None:
    """Le montage change à la main : la carte n'est plus juste, on l'efface."""

    if getattr(window, "_attention_watching", False):
        return
    window._attention_watching = True

    def changed(*_args) -> None:
        if getattr(window, "_attention_applying", False):
            return
        if getattr(window, "_attention_report", None) is None:
            return
        window._attention_report = None
        show_zones(window, None)
        dialog = getattr(window, "_attention_dialog", None)
        if dialog is not None and dialog.isVisible():
            dialog.headline.setText("<b>Le montage a changé</b> — clique sur Réanalyser.")
            for button in (dialog.fix_selected, dialog.fix_red, dialog.fix_all):
                button.setEnabled(False)

    window.controller.timelineChanged.connect(changed)


def start_attention_map(window, *, on_done=None, quiet: bool = False) -> None:
    controller = window.controller
    project = controller.project
    if project.timeline.duration_us < 3_000_000:
        window.statusBar().showMessage("Carte d'ennui : le montage est trop court.", 6000)
        return
    job = attention_job(project, window._ffmpeg_path())

    def finished(report, error: str) -> None:
        if error or report is None:
            window.statusBar().showMessage(
                "Carte d'ennui annulée." if error == "annulé"
                else f"Carte d'ennui impossible : {error}", 8000)
            return
        window._attention_report = report
        _watch_edits(window)
        show_zones(window, report)
        window.statusBar().showMessage(
            f"Carte d'ennui : attention estimée {report.score}/100 — {len(report.zones)} "
            "passage(s) à surveiller (bande orange / rouge sous la règle).", 12000)
        if on_done is not None:
            on_done(report)
        if quiet or getattr(window, "_quiet_dialogs", False):
            return
        old = getattr(window, "_attention_dialog", None)
        if old is not None:
            old.close()
        dialog = AttentionDialog(window, report)
        window._attention_dialog = dialog
        dialog.show()

    _run(window, "Carte d'ennui", "J'écoute le montage…", job, finished)


# == copier le style d'une vidéo ==============================================================


def reference_job(path: str, ffmpeg: str):
    from cuvio.services import style_copy

    def job(worker):
        def progress(fraction: float, text: str) -> None:
            worker.progressed.emit(int(100 * fraction), text)

        try:
            return style_copy.analyze_reference(path, ffmpeg=ffmpeg, cancel=lambda: worker.stop,
                                                progress=progress)
        except style_copy.StyleError as exc:
            if worker.stop:
                return None
            raise RuntimeError(str(exc)) from exc

    return job


def _media_matches(snapshot, profile, clips, ffmpeg: str, cancel) -> dict:
    """Réglages de couleur par média pour s'approcher de la référence."""

    from copy import deepcopy

    from cuvio.core.color import COLOR_PROPERTY_DEFAULTS as COLOR_DEFAULTS
    from cuvio.engines.visual_effects import color_filters
    from cuvio.services import color_match as cm

    if not profile.look or not ffmpeg:
        return {}
    target = cm.ColorStats(profile.look["luma"], profile.look["saturation"],
                           profile.look["warmth"])
    by_media: dict[str, object] = {}
    for clip in clips:
        by_media.setdefault(clip.media_id, clip)
    out = {}
    for media_id, clip in list(by_media.items())[:10]:
        if cancel():
            break
        media = snapshot.media.get(media_id)
        if media is None or not media.has_video or not media.is_online:
            continue
        span = clip.source_duration_us / 1e6
        times = [clip.source_in_us / 1e6 + span * f for f in (0.3, 0.7)]

        def stats(values=None, clip=clip, media=media, times=times):
            filters = ""
            if values is not None:
                probe = deepcopy(clip)
                probe.property_keyframes = {}
                for name in COLOR_DEFAULTS:
                    setattr(probe, name, COLOR_DEFAULTS[name])
                probe.exposure_ev = values.exposure_ev
                probe.saturation_percent = values.saturation_percent
                probe.temperature_percent = values.temperature_percent
                probe.color_correction_enabled = True
                filters = ",".join(color_filters(probe))
            return cm.measure(ffmpeg, media.source_path, times, filters, is_image=media.is_image)

        current = stats()
        if current is None:
            continue
        match = cm.solve(target, current, stats)
        # on s'approche du look sans l'imposer (une référence très sombre ou très
        # chaude ne doit pas abîmer des rushs bien exposés)
        match = cm.ColorMatch(
            max(-LOOK_EXPOSURE, min(LOOK_EXPOSURE, match.exposure_ev * LOOK_STRENGTH)),
            max(70.0, min(135.0, 100.0 + (match.saturation_percent - 100.0) * LOOK_STRENGTH)),
            max(-LOOK_TEMPERATURE, min(LOOK_TEMPERATURE,
                                       match.temperature_percent * LOOK_STRENGTH))).clamped()
        if not match.is_neutral:
            out[media_id] = match
    return out


LOOK_STRENGTH = 0.7
LOOK_EXPOSURE = 0.6
LOOK_TEMPERATURE = 25.0

STYLE_OPTIONS = (("tighten", "Pauses entre les phrases comme la référence"),
                 ("rhythm", "Longueur des plans (coupes + zoom alterné)"),
                 ("transitions", "Transitions dans la même proportion"),
                 ("colors", "Couleurs (luminosité, saturation, chaleur)"),
                 ("captions", "Style des sous-titres (position, taille, couleur, mots)"),
                 ("format", "Format de la référence"))


def style_job(project, ffmpeg: str, profile, options: dict):
    from cuvio.core.models.project import Project
    from cuvio.services import attention_map, highlights, style_copy

    snapshot = Project.from_dict(project.to_dict())
    timeline = snapshot.timeline
    base = timeline.video_track_ids[0] if timeline.video_track_ids else 0
    clips = sorted((c for c in timeline.clips if c.track == base),
                   key=lambda c: c.timeline_start_us)
    base_clips = [(int(c.timeline_start_us), int(c.timeline_end_us), c.media_id) for c in clips]
    words = attention_map.words_of(snapshot)
    current = _format_of(snapshot.settings.width, snapshot.settings.height)

    def job(worker):
        import numpy as np

        levels = np.zeros(0, np.float32)
        if options.get("tighten") or options.get("rhythm"):
            worker.progressed.emit(3, "J'écoute ton montage…")
            wav, folder = _render_levels(snapshot, worker, 3, 47, "J'écoute ton montage…")
            try:
                if not worker.stop:
                    samples, rate = highlights.read_wav_mono(wav)
                    levels = highlights.levels_db(samples, rate)
            finally:
                _cleanup(wav, folder)
        if worker.stop:
            return None
        worker.progressed.emit(55, "Je prépare les coupes et les transitions…")
        plan = style_copy.plan_style(
            profile, total_us=int(timeline.duration_us), base_clips=base_clips, levels=levels,
            words=words, tighten=bool(options.get("tighten")),
            rhythm=bool(options.get("rhythm")), transitions=bool(options.get("transitions")),
            captions=bool(options.get("captions")), fmt=bool(options.get("format")),
            current_format=current)
        if options.get("colors"):
            worker.progressed.emit(65, "J'accorde les couleurs à la référence…")
            plan.colors = _media_matches(snapshot, profile, clips, ffmpeg, lambda: worker.stop)
            if plan.colors:
                plan.notes.append(f"Couleurs accordées sur {len(plan.colors)} rush(s).")
        if plan.captions and not snapshot.subtitles:
            plan.notes.append("Sous-titres : le style est réglé ; lance Sous-titres pour les "
                              "créer.")
        return plan

    return job


def _format_of(width: int, height: int) -> str:
    ratio = width / max(1, height)
    if ratio < 0.7:
        return "9:16"
    if ratio < 0.9:
        return "4:5"
    if ratio < 1.15:
        return "1:1"
    return "16:9"


class StyleDialog(QDialog):
    """Ce que Cuvio a vu dans la référence, et ce qu'il va copier."""

    def __init__(self, profile, current_format: str, parent=None) -> None:
        super().__init__(parent)
        self.profile = profile
        self.setWindowTitle(f"Style de « {profile.name} »")
        self.setMinimumWidth(520)
        layout = QVBoxLayout(self)
        seen = QLabel("<b>Ce que Cuvio a vu :</b><br>• " + "<br>• ".join(profile.summary()))
        seen.setWordWrap(True)
        seen.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(seen)
        layout.addWidget(QLabel("<b>À copier sur ton montage</b> (dans une nouvelle séquence, "
                                "l'original reste intact) :"))
        self.boxes: dict[str, QCheckBox] = {}
        for key, label in STYLE_OPTIONS:
            box = QCheckBox(label)
            box.setChecked(True)
            self.boxes[key] = box
            layout.addWidget(box)
        if profile.pause_target is None:
            self._off("tighten", "la référence ne parle pas assez pour le dire")
        if not profile.shots or len(profile.shots) < 2:
            self._off("rhythm", "un seul plan dans la référence")
        if not any(k != "coupe" for _t, k in profile.boundaries):
            self._off("transitions", "que des coupes franches dans la référence")
        if not profile.look:
            self._off("colors", "couleurs non mesurées")
        if profile.captions is None:
            self._off("captions", "pas de sous-titres incrustés repérés")
        if profile.format_key == current_format:
            self._off("format", f"déjà en {current_format}")
        else:
            # pas coché d'office : changer de format recadre tout le montage
            self.boxes["format"].setChecked(False)
            self.boxes["format"].setText(f"Format {profile.format_key} de la référence "
                                         f"(ton montage est en {current_format})")
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Monter dans ce style")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _off(self, key: str, why: str) -> None:
        box = self.boxes[key]
        box.setChecked(False)
        box.setEnabled(False)
        box.setText(f"{box.text()} — {why}")

    @property
    def options(self) -> dict:
        return {k: b.isChecked() and b.isEnabled() for k, b in self.boxes.items()}


class StyleSourceDialog(QDialog):
    """Une nouvelle vidéo de référence, ou un style déjà copié."""

    def __init__(self, profiles, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Copier le style d'une vidéo")
        self.profile = None
        self.path = None
        layout = QVBoxLayout(self)
        hint = QLabel("Choisis une vidéo dont tu aimes le montage (un Short, un vlog, une pub…). "
                      "Cuvio en copie le rythme, les transitions, les pauses, les couleurs et "
                      "les sous-titres sur ton montage.")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        pick = QPushButton("Choisir une vidéo de référence…")
        pick.clicked.connect(self._pick)
        layout.addWidget(pick)
        if profiles:
            layout.addWidget(QLabel("Ou reprendre un style déjà copié :"))
            self.list = QListWidget()
            for profile in profiles:
                item = QListWidgetItem(f"{profile.name} — plans de {profile.median_shot:.1f} s, "
                                       f"{profile.cuts_per_minute:.0f} coupes/min")
                item.setData(Qt.ItemDataRole.UserRole, profile)
                self.list.addItem(item)
            self.list.itemDoubleClicked.connect(self._reuse)
            layout.addWidget(self.list)
            again = QPushButton("Reprendre ce style")
            again.clicked.connect(lambda: self._reuse(self.list.currentItem()))
            layout.addWidget(again)
        cancel = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        cancel.rejected.connect(self.reject)
        layout.addWidget(cancel)

    def _pick(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Vidéo de référence", "", VIDEO_FILTER)
        if path:
            self.path = path
            self.accept()

    def _reuse(self, item) -> None:
        if item is None:
            return
        self.profile = item.data(Qt.ItemDataRole.UserRole)
        self.accept()


def apply_style(window, profile, options: dict, *, on_done=None) -> None:
    controller = window.controller
    project = controller.project
    if not project.timeline.clips:
        window.statusBar().showMessage("Copier un style : le montage est vide.", 6000)
        return
    slot = project.sequence(project.active_sequence_id)
    base_name = slot.name if slot is not None else "Montage"
    job = style_job(project, window._ffmpeg_path(), profile, options)

    def finished(plan, error: str) -> None:
        if error or plan is None:
            window.statusBar().showMessage(
                "Style annulé." if error == "annulé" else f"Style impossible : {error}", 8000)
            if on_done is not None:
                on_done(None, error or "annulé")
            return
        report = controller.make_styled_sequence(plan, f"{base_name} — style {profile.name}"[:80])
        if report is None:
            if on_done is not None:
                on_done(None, "séquence non créée")
            return
        lines = list(plan.notes)
        if report.get("captions"):
            lines.append("Sous-titres réglés comme la référence.")
        message = f"Style de « {profile.name} » copié dans une nouvelle séquence. " + " ".join(lines)
        window.statusBar().showMessage(message, 15000)
        if on_done is not None:
            on_done({"plan": plan, "report": report, "message": message}, "")

    _run(window, "Copier le style", "J'écoute ton montage…", job, finished)


def start_copy_style(window, path: str | None = None, *, options: dict | None = None,
                     on_done=None) -> None:
    from cuvio.services import style_copy

    profile = None
    if path is None:
        dialog = StyleSourceDialog(style_copy.load_library(), window)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        path, profile = dialog.path, dialog.profile
    current = _format_of(window.controller.project.settings.width,
                         window.controller.project.settings.height)

    def chosen(profile) -> None:
        nonlocal options
        if options is None:
            dialog = StyleDialog(profile, current, window)
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            options = dialog.options
        apply_style(window, profile, options, on_done=on_done)

    if profile is not None:
        chosen(profile)
        return

    def analysed(result, error: str) -> None:
        if error or result is None:
            window.statusBar().showMessage(
                "Analyse annulée." if error == "annulé"
                else f"Vidéo de référence illisible : {error}", 8000)
            if on_done is not None:
                on_done(None, error or "annulé")
            return
        style_copy.remember(result)
        chosen(result)

    _run(window, "Copier le style", "Je regarde la vidéo de référence…",
         reference_job(path, window._ffmpeg_path()), analysed)


__all__ = ["start_attention_map", "attention_job", "AttentionDialog", "show_zones",
           "start_copy_style", "apply_style", "style_job", "reference_job", "StyleDialog",
           "StyleSourceDialog", "STYLE_OPTIONS"]
