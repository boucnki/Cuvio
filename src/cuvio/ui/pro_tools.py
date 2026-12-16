"""V0.23 : fenêtres de la version « monteur » — best of automatique, recadrage
automatique de tout le montage, échange avec Premiere Pro / DaVinci Resolve.

Les calculs (son du montage, visages, mouvement) tournent dans un fil à part
avec une barre de progression annulable ; la timeline ne change qu'à la fin,
en une étape d'annulation.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QLabel,
    QMessageBox, QProgressDialog, QSpinBox, QVBoxLayout,
)

FORMATS = (("9:16", "9:16 — TikTok, Reels, Shorts"), ("1:1", "1:1 — carré"),
           ("4:5", "4:5 — Instagram"), ("16:9", "16:9 — YouTube"))


class _Worker(QThread):
    progressed = Signal(int, str)
    done = Signal(object, str)

    def __init__(self, parent, job) -> None:
        super().__init__(parent)
        self.stop = False
        self._job = job

    def run(self) -> None:
        try:
            result = self._job(self)
            self.done.emit(result, "annulé" if self.stop else "")
        except Exception as exc:  # noqa: BLE001 - affiché dans la fenêtre
            self.done.emit(None, "annulé" if self.stop else (str(exc) or exc.__class__.__name__))


def _run(window, title: str, label: str, job, finished) -> None:
    if getattr(window, "_pro_worker", None) is not None:
        window.statusBar().showMessage("Un calcul est déjà en cours.", 4000)
        return
    progress = QProgressDialog(label, "Annuler", 0, 100, window)
    progress.setWindowTitle(title)
    progress.setMinimumDuration(0)
    progress.setAutoClose(False)
    progress.setAutoReset(False)
    worker = _Worker(window, job)
    window._pro_worker = worker
    progress.canceled.connect(lambda: setattr(worker, "stop", True))

    def progressed(value: int, text: str) -> None:
        progress.setValue(max(0, min(100, value)))
        if text:
            progress.setLabelText(text)

    def done(result, error: str) -> None:
        progress.close()
        window._pro_worker = None
        finished(result, error)

    worker.progressed.connect(progressed)
    worker.done.connect(done)
    progress.show()
    worker.start()


# -- recadrage automatique ---------------------------------------------------------------------


REFRAME_MODES = (("scene", "Scène entière — tout le monde reste dans le cadre (fond flou si besoin)"),
                 ("sujet", "Suivre un sujet — gros plan sur la personne principale"))


def _reframe_job(project, ffmpeg: str, analyzer=None, mode: str = "scene"):
    """Analyse (dans le fil) de chaque plan qui n'a pas la forme du cadre."""

    from cuvio.services import auto_reframe

    settings = project.settings
    timeline = project.timeline
    clips = [c for c in timeline.clips
             if timeline.is_video_track(c.track)
             and auto_reframe.needs_reframe(project.media.get(c.media_id), settings.width,
                                            settings.height)
             and not project.media[c.media_id].is_image]

    def job(worker):
        framings = []
        methods: dict[str, int] = {}
        for index, clip in enumerate(clips):
            if worker.stop:
                break
            media = project.media[clip.media_id]
            text = f"Je cherche le sujet de chaque plan… ({index + 1}/{len(clips)})"
            worker.progressed.emit(int(100 * index / max(1, len(clips))), text)

            def inside(fraction: float, index=index, text=text) -> None:
                # V0.23.1 : la barre avance aussi pendant l'analyse d'un plan long
                worker.progressed.emit(int(100 * (index + fraction) / max(1, len(clips))), text)

            if analyzer is not None:
                track, method = analyzer(clip, media)
                framing = auto_reframe.frame_clip(clip, media, track, settings.width,
                                                  settings.height, method)
            elif mode == "scene":
                # V0.23.2 : toute la scène dans le cadre, zoom minimal
                framing = auto_reframe.analyze_scene(
                    clip, media, ffmpeg, settings.width, settings.height,
                    cancel=lambda: worker.stop, progress=inside)
                method = framing.method
            else:
                track, method = auto_reframe.analyze_clip(
                    clip, media, ffmpeg, cancel=lambda: worker.stop, progress=inside)
                framing = auto_reframe.frame_clip(clip, media, track, settings.width,
                                                  settings.height, method)
            methods[method] = methods.get(method, 0) + 1
            if framing is not None:
                framings.append(framing)
        return {"framings": framings, "methods": methods, "total": len(clips)}

    return job, len(clips)


def apply_reframe(window, *, after=None, analyzer=None, mode: str = "scene") -> None:
    """Recadre la séquence ouverte (déjà au bon format) sur la scène (ou le sujet) de
    chaque plan."""

    controller = window.controller
    job, count = _reframe_job(controller.project, window._ffmpeg_path(), analyzer, mode)
    if count == 0:
        window.statusBar().showMessage(
            "Recadrage automatique : tous les plans ont déjà la forme du cadre.", 6000)
        if after:
            after()
        return

    def finished(result, error: str) -> None:
        if error or result is None:
            window.statusBar().showMessage(
                "Recadrage annulé : les plans restent centrés." if error == "annulé"
                else f"Recadrage automatique impossible : {error}", 8000)
            return
        applied = controller.apply_auto_reframe(result["framings"])
        methods = result["methods"]
        parts = []
        if methods.get("visage"):
            parts.append(f"{methods['visage']} suivi(s) sur un visage")
        if methods.get("mouvement"):
            parts.append(f"{methods['mouvement']} sur le mouvement")
        if methods.get("centre"):
            parts.append(f"{methods['centre']} centré(s)")
        blurred = sum(1 for f in result["framings"] if getattr(f, "blur", False))
        if blurred:
            parts.append(f"{blurred} sur fond flou")
        window.statusBar().showMessage(
            f"Recadrage automatique : {applied}/{result['total']} plan(s) recadré(s) — "
            + ", ".join(parts) + ". Ctrl+Z pour annuler.", 12000)
        if after:
            after()

    _run(window, "Recadrage automatique", "Je cherche le sujet de chaque plan…", job, finished)


class ReframeDialog(QDialog):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Recadrage automatique")
        layout = QVBoxLayout(self)
        hint = QLabel("Cuvio fait une version du montage dans un autre format et garde, "
                      "plan par plan, la scène dans le cadre (les personnes, sinon ce qui "
                      "bouge), avec un mouvement de caméra doux.")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        form = QFormLayout()
        self.format_combo = QComboBox()
        for key, label in FORMATS:
            self.format_combo.addItem(label, key)
        form.addRow("Format", self.format_combo)
        self.mode_combo = QComboBox()
        for key, label in REFRAME_MODES:
            self.mode_combo.addItem(label, key)
        form.addRow("Cadrage", self.mode_combo)
        self.copy_box = QCheckBox("Dans une nouvelle séquence (l'original reste intact)")
        self.copy_box.setChecked(True)
        form.addRow("", self.copy_box)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Recadrer")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    @property
    def format_key(self) -> str:
        return str(self.format_combo.currentData())

    @property
    def mode(self) -> str:
        return str(self.mode_combo.currentData() or "scene")


def start_auto_reframe(window, *, format_key: str | None = None, copy: bool | None = None,
                       analyzer=None, mode: str = "scene") -> None:
    controller = window.controller
    if format_key is None:
        dialog = ReframeDialog(window)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        format_key, copy, mode = dialog.format_key, dialog.copy_box.isChecked(), dialog.mode
    if copy is None:
        copy = True
    if copy:
        if not controller.reframe_sequence_copy(format_key):
            return
    else:
        controller.frame_sequence(format_key, fill=True)
    apply_reframe(window, analyzer=analyzer, mode=mode)


# -- best of automatique -----------------------------------------------------------------------


class HighlightsDialog(QDialog):
    def __init__(self, total_s: float, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Best of automatique")
        layout = QVBoxLayout(self)
        hint = QLabel("Cuvio écoute le montage (énergie, rires, réactions, marqueurs, ce que tu "
                      "as déjà souligné, action à l'image) et garde les meilleurs passages, dans "
                      "l'ordre, dans une nouvelle séquence. L'original reste intact.")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        form = QFormLayout()
        self.duration = QSpinBox()
        self.duration.setRange(5, max(10, int(total_s)))
        self.duration.setSuffix(" s")
        self.duration.setValue(min(30, max(5, int(total_s * 0.5))))
        form.addRow("Durée visée", self.duration)
        self.format_combo = QComboBox()
        self.format_combo.addItem("Garder le format", "")
        for key, label in FORMATS:
            self.format_combo.addItem(label, key)
        self.format_combo.setCurrentIndex(1)
        form.addRow("Format", self.format_combo)
        self.reframe_box = QCheckBox("Recadrer chaque plan sur sa scène")
        self.reframe_box.setChecked(True)
        form.addRow("", self.reframe_box)
        self.format_combo.currentIndexChanged.connect(
            lambda _i: self.reframe_box.setEnabled(bool(self.format_key)))
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Créer le best of")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    @property
    def format_key(self) -> str:
        return str(self.format_combo.currentData() or "")


def _highlights_job(project, ffmpeg: str, target_us: int, *, use_laughs: bool = True):
    from cuvio.core.models.project import Project
    from cuvio.engines.export_engine import ExportEngine
    from cuvio.services import highlights

    snapshot = Project.from_dict(project.to_dict())

    def job(worker):
        import threading

        worker.progressed.emit(2, "J'écoute le montage…")
        folder = Path(tempfile.mkdtemp(prefix="cuvio-bestof-"))
        wav = folder / "montage.wav"
        stop_render = threading.Event()

        def rendering(percent: int, _text: str = "") -> None:
            # V0.23.1 : la barre suit le rendu du son (0 → 30 %) ; Annuler l'arrête
            if worker.stop:
                stop_render.set()
            worker.progressed.emit(2 + int(28 * max(0, min(100, int(percent))) / 100),
                                   "J'écoute le montage…")

        ExportEngine().render_audio_mix(snapshot, wav, rendering, stop_render, normalize=False)
        if worker.stop:
            return None

        def analysing(fraction: float, text: str) -> None:
            worker.progressed.emit(30 + int(60 * fraction), text)

        worker.progressed.emit(30, "Je repère les rires, l'énergie et l'action…")
        signals = highlights.collect_signals(snapshot, wav, ffmpeg=ffmpeg or None,
                                             cancel=lambda: worker.stop, use_laughs=use_laughs,
                                             progress=analysing)
        if worker.stop:
            return None
        worker.progressed.emit(90, "Je choisis les meilleurs passages…")
        chosen, remove = highlights.plan_highlights(signals, target_us)
        try:
            wav.unlink()
            folder.rmdir()
        except OSError:
            pass
        return {"chosen": chosen, "remove": remove}

    return job


def start_highlights(window, *, target_s: float | None = None, format_key: str | None = None,
                     reframe: bool | None = None, use_laughs: bool = True) -> None:
    controller = window.controller
    project = controller.project
    total_s = project.timeline.duration_us / 1e6
    if total_s < 6:
        window.statusBar().showMessage("Best of : le montage est trop court.", 6000)
        return
    if target_s is None:
        dialog = HighlightsDialog(total_s, window)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        target_s = float(dialog.duration.value())
        format_key = dialog.format_key
        reframe = dialog.reframe_box.isChecked() and bool(format_key)
    slot = project.sequence(project.active_sequence_id)
    base_name = slot.name if slot is not None else "Montage"
    job = _highlights_job(project, window._ffmpeg_path(), int(target_s * 1_000_000),
                          use_laughs=use_laughs)

    def finished(result, error: str) -> None:
        if error or result is None:
            window.statusBar().showMessage(
                "Best of annulé." if error == "annulé" else f"Best of impossible : {error}", 8000)
            return
        chosen = result["chosen"]
        if not chosen:
            window.statusBar().showMessage("Best of : aucun passage assez net trouvé.", 8000)
            return
        name = f"{base_name} — best of {int(target_s)} s"
        created = controller.make_highlight_sequence(result["remove"], name,
                                                     format_key=format_key or None)
        if not created:
            return
        reasons: dict[str, int] = {}
        for moment in chosen:
            for reason in moment.reasons:
                reasons[reason] = reasons.get(reason, 0) + 1
        top = ", ".join(r for r, _n in sorted(reasons.items(), key=lambda kv: -kv[1])[:3])
        summary = (f"Best of : {len(chosen)} passage(s) gardé(s)"
                   + (f" ({top})" if top else "") + ".")
        window.statusBar().showMessage(summary, 12000)
        window._last_highlights = chosen
        if reframe and format_key:
            apply_reframe(window, after=lambda: window.statusBar().showMessage(
                summary + " Plans recadrés sur leur sujet.", 12000))

    _run(window, "Best of automatique", "J'écoute le montage…", job, finished)


# -- Premiere Pro / DaVinci Resolve ------------------------------------------------------------


def export_xml(window, path: str | None = None, target: str | None = None) -> None:
    controller = window.controller
    if target is None:
        box = QMessageBox(window)
        box.setWindowTitle("Exporter pour Premiere / DaVinci")
        box.setText("Pour quel logiciel ?")
        box.setInformativeText("Le montage part en XML (plans, sons, vitesses, volumes, "
                               "cadrages, fondus, marqueurs). Les médias restent à leur place.")
        premiere = box.addButton("Premiere Pro", QMessageBox.ButtonRole.AcceptRole)
        resolve = box.addButton("DaVinci Resolve", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Annuler", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked is premiere:
            target = "premiere"
        elif clicked is resolve:
            target = "resolve"
        else:
            return
    if path is None:
        slot = controller.project.sequence(controller.project.active_sequence_id)
        default = (slot.name if slot is not None else "montage").replace("/", "-") + ".xml"
        path, _ = QFileDialog.getSaveFileName(window, "Exporter le montage en XML", default,
                                              "XML Final Cut Pro 7 (*.xml)")
        if not path:
            return
    report = controller.export_interchange(path, target)
    if report is None:
        return
    how = ("Dans Premiere Pro : Fichier > Importer, puis choisis ce fichier XML."
           if target == "premiere" else
           "Dans DaVinci Resolve : Fichier > Importer > Timeline, puis choisis ce fichier XML.")
    if getattr(window, "_quiet_dialogs", False):
        return
    QMessageBox.information(
        window, "Montage exporté",
        f"{report.clips} plan(s), {report.audio} son(s), {report.transitions} fondu(s), "
        f"{report.markers} marqueur(s).\n\n{how}"
        + ("\n\nNon exporté : " + " ; ".join(report.skipped) + "." if report.skipped else ""))


IMPORT_FILTER = ("Montages Premiere / DaVinci (*.prproj *.xml *.fcpxml *.drp);;"
                 "Projet Premiere Pro (*.prproj);;XML Premiere / DaVinci (*.xml *.fcpxml);;"
                 "Tous les fichiers (*)")
INTERCHANGE_SUFFIXES = (".prproj", ".xml", ".fcpxml", ".fcpxmld", ".drp")


def import_xml(window, path: str | None = None, sequence: str | None = None) -> None:
    if path is None:
        path, _ = QFileDialog.getOpenFileName(
            window, "Importer un montage Premiere / DaVinci", "", IMPORT_FILTER)
        if not path:
            return
    candidate = Path(path)
    if candidate.is_dir() or candidate.suffix.lower() == ".fcpxmld":
        inner = candidate / "Info.fcpxml"
        if inner.is_file():
            path = str(inner)
    if candidate.suffix.lower() == ".drp":
        QMessageBox.information(
            window, "Projet DaVinci Resolve",
            "Un projet DaVinci Resolve (.drp) est un format fermé que seul Resolve sait lire.\n\n"
            "Dans Resolve : clic droit sur la timeline > Timelines > Exporter > « FCP 7 XML » "
            "(ou Fichier > Exporter > Timeline), puis importe ce fichier .xml dans Cuvio.")
        return
    if candidate.suffix.lower() == ".prproj" and sequence is None:
        from cuvio.services import interchange

        try:
            found = interchange.prproj_sequences(path)
        except (OSError, interchange.InterchangeError) as exc:
            QMessageBox.warning(window, "Projet Premiere", str(exc))
            return
        if len(found) > 1 and not getattr(window, "_quiet_dialogs", False):
            from PySide6.QtWidgets import QInputDialog

            labels = [f"{name} — {count} plan(s)" for name, count in found]
            best = max(range(len(found)), key=lambda i: found[i][1])
            choice, ok = QInputDialog.getItem(window, "Projet Premiere",
                                              "Quelle séquence importer ?", labels, best, False)
            if not ok:
                return
            sequence = found[labels.index(choice)][0]
    window.controller.import_interchange(path, sequence)


__all__ = ["start_auto_reframe", "apply_reframe", "start_highlights", "export_xml",
           "import_xml", "IMPORT_FILTER", "INTERCHANGE_SUFFIXES", "ReframeDialog", "HighlightsDialog"]
