"""V1.12.0 : carte d'ennui et style copié, pour Claude / ChatGPT.

- ``attention_map`` : où le spectateur risque de décrocher (blancs, plans figés,
  voix plate, hésitations, début lent), note sur 100, et corrections
  (fix=rouge|tout) en une étape d'annulation ;
- ``copy_style`` : « monte ça comme cette vidéo » — analyse une vidéo de
  référence (chemin sur le PC, ou un style déjà copié) et fait une nouvelle
  séquence avec son rythme, ses transitions, ses pauses, ses couleurs et ses
  sous-titres.
"""

from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import QTimer

from cuvio.claude_connector.editing import ToolError
from cuvio.claude_connector.tools import Reply


class _Worker:
    """Le même calcul que la fenêtre, suivi par un ``Job`` du connecteur."""

    def __init__(self, job, start: int = 0, span: int = 95) -> None:
        self.job = job

        class _Progress:
            @staticmethod
            def emit(value: int, text: str = "") -> None:
                job.progress = min(99, start + int(span * max(0, min(100, int(value))) / 100))
                if text:
                    job.message = text

        self.progressed = _Progress()

    @property
    def stop(self) -> bool:
        return self.job.cancel.is_set()


def _on_ui(window, work, timeout: float = 120.0):
    """Exécute ``work()`` sur le fil de l'interface et rend son résultat."""

    done = threading.Event()
    outcome: dict = {}

    def run() -> None:
        try:
            outcome["value"] = work()
        except Exception as exc:  # noqa: BLE001 - rendu à Claude
            outcome["error"] = str(exc) or exc.__class__.__name__
        finally:
            done.set()

    QTimer.singleShot(0, window, run)
    if not done.wait(timeout):
        raise RuntimeError("Cuvio n'a pas répondu à temps.")
    if "error" in outcome:
        raise RuntimeError(outcome["error"])
    return outcome.get("value")


class ClaudeStyle:
    def __init__(self, editor) -> None:
        self.editor = editor
        self.window = editor.window
        editor.handlers.update({"attention_map": self.attention_map,
                                "copy_style": self.copy_style})

    @property
    def controller(self):
        return self.window.controller

    # -- carte d'ennui ------------------------------------------------------------------------

    def attention_map(self, params: dict, reply: Reply) -> None:
        from cuvio.ui import attention_tools

        editor = self.editor
        if params.get("sequence"):
            slot = editor.find_sequence(params["sequence"])
            if slot.id != self.controller.project.active_sequence_id:
                self.controller.activate_sequence(slot.id)
        project = self.controller.project
        if project.timeline.duration_us < 3_000_000:
            raise ToolError("Le montage est trop court (moins de 3 s).")
        fix = str(params.get("fix") or "aucun")
        if fix not in ("aucun", "rouge", "tout"):
            raise ToolError("fix : aucun, rouge ou tout.")
        compute = attention_tools.attention_job(project, self.window._ffmpeg_path(),  # noqa: SLF001
                                                use_laughs=bool(params.get("laughs", True)))
        window = self.window

        def work(job) -> dict:
            report = compute(_Worker(job))
            if report is None:
                raise RuntimeError("annulé")
            before = report.to_dict()
            corrections = None
            if fix != "aucun":
                zones = [z for z in report.zones if z.fix
                         and (fix == "tout" or z.level == "rouge")]

                def apply():
                    window._attention_applying = True  # noqa: SLF001
                    try:
                        with editor.quiet_errors():
                            return window.controller.apply_attention_fixes(zones, report.zones)
                    finally:
                        window._attention_applying = False  # noqa: SLF001

                done = _on_ui(window, apply) or {}
                corrections = {"coupes": done.get("cut", 0),
                               "faux_changements_de_plan": done.get("zoom", 0),
                               "zooms_lents": done.get("slow", 0),
                               "secondes_retirees": round(done.get("removed_us", 0) / 1e6, 2)}

            def show():
                window._attention_report = report  # noqa: SLF001
                attention_tools._watch_edits(window)  # noqa: SLF001
                attention_tools.show_zones(window, report)

            _on_ui(window, show)
            result = {**before,
                      "lecture": "risque 0..1 ; orange ≥ 0,5, rouge ≥ 0,72. correction = ce que "
                                 "fix=… ferait : couper (blanc, hésitations, début lent), zoom "
                                 "(plan figé recoupé avec un zoom alterné), zoom_lent (voix plate)."}
            if corrections is not None:
                result["corrections"] = corrections
                result["suite"] = ("attention_map de nouveau pour la nouvelle note ; "
                                   "preview_range sur les passages corrigés.")
            else:
                result["suite"] = ("attention_map fix=rouge (ou tout) pour corriger, ou corrige "
                                   "toi-même : un son, un titre, un plan d'illustration, une "
                                   "musique réveillent aussi l'attention.")
            return result

        job = editor.jobs.start("ennui", "Carte d'ennui", work)
        editor.get_job({"job_id": job.id, "wait": 45}, reply)

    # -- style copié -----------------------------------------------------------------------

    def copy_style(self, params: dict, reply: Reply) -> None:
        from cuvio.services import style_copy
        from cuvio.ui import attention_tools

        editor = self.editor
        project = self.controller.project
        if not project.timeline.clips:
            raise ToolError("Le montage est vide.")
        library = style_copy.load_library()
        if params.get("list"):
            reply({"ok": True, "data": {"styles": [
                {"nom": p.name, "resume": p.summary()} for p in library]}})
            return
        profile = None
        path = params.get("path")
        if params.get("style"):
            wanted = str(params["style"]).casefold()
            profile = next((p for p in library if p.name.casefold() == wanted), None)
            if profile is None:
                raise ToolError("Style inconnu ; copy_style list=true pour les voir.")
        elif not path:
            raise ToolError("Donne path (vidéo de référence sur le PC) ou style (déjà copié).")
        elif not Path(str(path)).is_file():
            raise ToolError(f"Fichier introuvable : {path}")
        keys = [key for key, _label in attention_tools.STYLE_OPTIONS]
        wanted_keys = params.get("copy")
        if wanted_keys:
            unknown = set(wanted_keys) - set(keys)
            if unknown:
                raise ToolError("copy : " + ", ".join(keys))
            options = {k: k in wanted_keys for k in keys}
        else:
            options = {k: k != "format" for k in keys}
        if params.get("format") is not None:
            options["format"] = bool(params["format"])
        window = self.window
        ffmpeg = window._ffmpeg_path()  # noqa: SLF001
        slot = project.sequence(project.active_sequence_id)
        base_name = slot.name if slot is not None else "Montage"

        def work(job) -> dict:
            nonlocal profile
            if profile is None:
                job.message = "Je regarde la vidéo de référence…"
                profile = attention_tools.reference_job(str(path), ffmpeg)(_Worker(job, 0, 45))
                if profile is None:
                    raise RuntimeError("annulé")
                style_copy.remember(profile)
            compute = _on_ui(window, lambda: attention_tools.style_job(
                window.controller.project, ffmpeg, profile, options))
            plan = compute(_Worker(job, 45, 50))
            if plan is None:
                raise RuntimeError("annulé")

            def apply():
                with editor.quiet_errors():
                    return window.controller.make_styled_sequence(
                        plan, str(params.get("name") or f"{base_name} — style {profile.name}")[:80])

            report = _on_ui(window, apply)
            if report is None:
                raise RuntimeError("La séquence n'a pas pu être créée.")
            return {"reference": profile.name, "vu_dans_la_reference": profile.summary(),
                    "fait": plan.notes, "coupes_ajoutees": report["splits"],
                    "transitions": report["transitions"], "plans_colores": report["colors"],
                    "sous_titres_regles": report["captions"],
                    "sequence_active": window.controller.project.active_sequence.name,
                    "suite": ["l'original est intact (manage_sequence pour y revenir)",
                              "attention_map pour vérifier le rythme",
                              "make_subtitles si la référence a des sous-titres et pas toi",
                              "review_edit puis export_video"]}

        job = editor.jobs.start("style", "Copier le style d'une vidéo", work)
        editor.get_job({"job_id": job.id, "wait": 45}, reply)


__all__ = ["ClaudeStyle"]
