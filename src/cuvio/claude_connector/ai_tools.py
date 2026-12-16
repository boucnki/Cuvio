"""Outils de l'onglet IA pour Claude (V0.18.3).

Retour de Clément sur la V0.18.2, avec les mots de Claude lui-même : « Onglet
IA : je ne l'ai jamais vu. Ses outils n'apparaissent pas dans les commandes que
je peux lancer. » Ici, chaque outil de l'onglet IA devient un outil de Claude :
autozoom, stabilisation, détourage, flou des visages, recadrage sur un sujet,
découpe aux changements de plan, silences.

Ces calculs sont longs (plusieurs secondes par clip) : l'outil renvoie un
job_id que Claude suit avec get_job. Les contrôleurs de la fenêtre font le
travail exactement comme quand Clément clique dans l'onglet IA ; les clips sont
traités l'un après l'autre.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from PySide6.QtCore import QTimer

from cuvio.claude_connector.tools import Reply, micro


@dataclass
class Step:
    """Un calcul d'un contrôleur de l'onglet IA, sur un clip."""

    label: str
    controller: object
    done: str                     # nom du signal « fini »
    failed: str
    cancelled: str
    start: Callable[[], bool]     # True : fini tout de suite (rien à calculer)
    on_done: Callable[..., str]   # applique le résultat, renvoie un message
    clip_id: str = ""             # autozoom : les signaux portent le clip


class ClaudeAI:
    def __init__(self, editor) -> None:
        self.editor = editor
        self.window = editor.window
        editor.handlers.update({
            "auto_zoom": self.auto_zoom,
            "stabilize": self.stabilize,
            "cutout_subject": self.cutout_subject,
            "blur_faces": self.blur_faces,
            "reframe_subject": self.reframe_subject,
            "detect_scenes": self.detect_scenes,
            "remove_silences": self.remove_silences,
        })

    # -- utilitaires --------------------------------------------------------------------

    @property
    def controller(self):
        return self.window.controller

    @property
    def project(self):
        return self.window.controller.project

    def _error(self, message: str):
        from cuvio.claude_connector.editing import ToolError

        return ToolError(message)

    def _video_clips(self, params: dict, *, single: bool = False) -> list:
        ids = params.get("clip_ids") or ([params["clip_id"]] if params.get("clip_id") else [])
        clips = []
        if ids:
            for clip_id in ids:
                clips.append(self.editor._clip(clip_id))  # noqa: SLF001
        else:
            timeline = self.project.timeline
            clips = [c for c in timeline.clips if c.track == timeline.video_track_ids[0]]
        usable = []
        for clip in clips:
            media = self.project.media.get(clip.media_id)
            if media is None or not media.has_video or media.is_image or clip.is_freeze_frame:
                continue
            usable.append(clip)
        if not usable:
            raise self._error("Aucun clip vidéo utilisable (clip_ids de get_timeline).")
        if single and len(usable) != 1:
            raise self._error("Donne un seul clip (clip_id).")
        return usable

    def _run(self, kind: str, label: str, steps: list[Step], reply: Reply,
             finished: Callable[[list[str]], dict] | None = None) -> None:
        """Lance les étapes l'une après l'autre ; Claude suit avec get_job."""

        for step in steps:
            if getattr(step.controller, "is_running", False):
                raise self._error("Ce calcul tourne déjà dans Cuvio : attends sa fin.")
        jobs = self.editor.jobs
        job = jobs.external(kind, label)
        messages: list[str] = []
        errors: list[str] = []
        state = {"index": -1, "connections": []}

        def disconnect() -> None:
            for signal, slot in state["connections"]:
                try:
                    signal.disconnect(slot)
                except (RuntimeError, TypeError):
                    pass
            state["connections"] = []

        def cancel() -> None:
            step = steps[state["index"]] if 0 <= state["index"] < len(steps) else None
            if step is not None:
                try:
                    step.controller.cancel()
                except Exception:  # noqa: BLE001
                    pass

        job.on_cancel = cancel

        def finish() -> None:
            disconnect()
            result = {"fait": messages}
            if errors:
                result["erreurs"] = errors
            if finished is not None:
                try:
                    result.update(finished(messages) or {})
                except Exception as exc:  # noqa: BLE001
                    errors.append(str(exc))
            missing = self.editor.polish_checklist()
            if missing:
                result["pas_encore_fait"] = missing
            if job.cancel.is_set():
                jobs.finish(job, "annule", "Annulé.", result)
            elif errors and not messages:
                jobs.finish(job, "echec", " ; ".join(errors), result)
            else:
                jobs.finish(job, "fini", "", result)

        def next_step() -> None:
            disconnect()
            state["index"] += 1
            index = state["index"]
            if index >= len(steps) or job.cancel.is_set():
                finish()
                return
            step = steps[index]
            job.message = f"{step.label} ({index + 1}/{len(steps)})"
            job.progress = round(100 * index / len(steps))

            def mine(args) -> bool:
                return not step.clip_id or (args and str(args[0]) == step.clip_id)

            def ok(*args) -> None:
                if not mine(args):
                    return
                disconnect()
                try:
                    message = step.on_done(*args)
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{step.label} : {exc}")
                else:
                    if message:
                        messages.append(f"{step.label} : {message}")
                QTimer.singleShot(0, next_step)

            def ko(*args) -> None:
                if not mine(args):
                    return
                disconnect()
                text = str(args[-1]) if args else "échec"
                errors.append(f"{step.label} : {text}")
                QTimer.singleShot(0, next_step)

            def stopped(*args) -> None:
                if not mine(args):
                    return
                disconnect()
                job.cancel.set()
                QTimer.singleShot(0, next_step)

            controller = step.controller
            for name, slot in ((step.done, ok), (step.failed, ko), (step.cancelled, stopped)):
                signal = getattr(controller, name)
                signal.connect(slot)
                state["connections"].append((signal, slot))
            try:
                with self.editor.quiet_errors():
                    immediate = step.start()
            except Exception as exc:  # noqa: BLE001
                disconnect()
                errors.append(f"{step.label} : {exc}")
                QTimer.singleShot(0, next_step)
                return
            if immediate:
                disconnect()
                messages.append(f"{step.label} : {immediate if isinstance(immediate, str) else 'fait'}")
                QTimer.singleShot(0, next_step)

        QTimer.singleShot(0, next_step)
        data = job.to_dict()
        data["message"] = (f"{len(steps)} clip(s) en calcul : suis avec get_job (wait=45). "
                           "Rien ne bouge tant que ce n'est pas fini.")
        reply({"ok": True, "data": data})

    def _name(self, clip) -> str:
        media = self.project.media.get(clip.media_id)
        name = media.filename if media is not None else clip.id
        return f"{name} @ {clip.timeline_start_us / 1e6:.1f} s"

    # -- autozoom -----------------------------------------------------------------------

    def auto_zoom(self, params: dict, reply: Reply) -> None:
        window = self.window
        clips = self._video_clips(params)
        parameters = {
            "intensity_percent": float(params.get("intensity", 12.0)),
            "minimum_speech_ms": int(float(params.get("min_speech", 0.7)) * 1000),
            "transition_ms": int(float(params.get("transition", 0.65)) * 1000),
            "face_tracking_enabled": bool(params.get("follow_face", True)),
            "replace_existing": bool(params.get("replace", True)),
        }
        controller = window.autozoom_controller

        def step(clip) -> Step:
            def start() -> bool:
                window._start_autozoom(clip.id, parameters)  # noqa: SLF001
                return False

            def done(_clip_id, keyframes, _analysis, _replace) -> str:
                count = len(list(keyframes or ()))
                return f"{count} mouvement(s) de caméra posés" if count else "rien à zoomer"

            return Step(self._name(clip), controller, "completed", "failed", "cancelled",
                        start, done, clip.id)

        self._run("autozoom", "Autozoom", [step(c) for c in clips], reply)

    # -- stabilisation ------------------------------------------------------------------

    def stabilize(self, params: dict, reply: Reply) -> None:
        window = self.window
        mode = str(params.get("mode") or "douce")
        if mode not in ("douce", "forte", "maximale"):
            raise self._error("mode : douce, forte ou maximale.")
        clips = self._video_clips(params)
        controller = window.stabilization_controller

        def step(clip) -> Step:
            def start() -> bool:
                window._start_stabilization(clip.id, mode)  # noqa: SLF001
                return False

            def done(result) -> str:
                found = self.project.timeline.clip_index(clip.id)
                if found < 0:
                    return "clip disparu"
                now = self.project.timeline.clips[found]
                shake = float(result.get("shake_percent", 0.0))
                if shake < 0.15:
                    return "le plan bouge très peu : inutile"
                return f"stabilisé ({mode}, zoom {now.stabilize_zoom * 100:.0f} %)"

            return Step(self._name(clip), controller, "analysisCompleted", "analysisFailed",
                        "analysisCancelled", start, done)

        self._run("stabilisation", "Stabilisation", [step(c) for c in clips], reply)

    # -- détourage ----------------------------------------------------------------------

    def cutout_subject(self, params: dict, reply: Reply) -> None:
        window = self.window
        clip = self._video_clips(params, single=True)[0]
        background = str(params.get("background") or "flou")
        if background not in ("flou", "couleur", "transparent", "original"):
            raise self._error("background : flou, couleur, transparent ou original.")
        values = {"subject_mode": background,
                  "subject_blur": float(params.get("blur", 50)),
                  "subject_softness": float(params.get("softness", 25)),
                  "subject_color": str(params.get("color") or "#101418")}
        fast = str(params.get("quality") or "haute") == "rapide"
        rect = params.get("rect")
        controller = window.cutout_controller

        def start():
            if rect:
                from cuvio.engines.ai.subject_tracking import source_time

                left, top, width, height = (float(v) for v in rect)
                at = micro(params.get("time"))
                if at is None or not clip.timeline_start_us <= at < clip.timeline_end_us:
                    at = clip.timeline_start_us
                target = {"rect": (max(0.0, left), max(0.0, top), min(1.0, width),
                                   min(1.0, height)),
                          "ref_us": int(source_time(clip, at))}
                window._cutout_requests[str(clip.id)] = dict(values)  # noqa: SLF001
                controller.start(self.project, clip.id, fast=fast, target=target)
                return False
            window._start_cutout(clip.id, {**values, "fast": fast,  # noqa: SLF001
                                           "target": "personne"})
            if not controller.is_running:
                now = self.editor._clip(clip.id)  # noqa: SLF001
                if now.subject_mode == background:
                    return "masques déjà prêts : détourage appliqué"
            return False

        def done(result) -> str:
            percent = float(result.get("subject_percent", 0.0))
            if percent < (0.05 if rect else 0.5):
                return ("presque rien de détouré : sujet introuvable (donne rect autour de "
                        "lui, ou choisis un plan où la personne est nette)")
            return f"sujet détouré (fond {background}) ; add_title behind_subject=true pour un texte derrière"

        self._run("detourage", "Détourage", [Step(
            self._name(clip), controller, "analysisCompleted", "analysisFailed",
            "analysisCancelled", start, done)], reply)

    # -- visages ------------------------------------------------------------------------

    def blur_faces(self, params: dict, reply: Reply) -> None:
        window = self.window
        clip = self._video_clips(params, single=True)[0]
        who = params.get("who") or "autres"
        style = "flou_fort" if str(params.get("style")) == "flou_fort" else "flou"
        controller = window.face_blur_controller

        def start() -> bool:
            window._start_face_analysis(clip.id)  # noqa: SLF001
            return False

        def done(result) -> str:
            from cuvio.services.face_blur_service import shared_service

            key = str(result.get("key", ""))
            analysis = shared_service().load_analysis(key) if key else None
            if analysis is None:
                return "aucun visage trouvé"
            persons = [p for p in analysis.persons() if p.confident]
            if who == "tous":
                tracks = [t for p in persons for t in p.track_ids]
            elif isinstance(who, list):
                numbers = {int(n) for n in who}
                tracks = [t for i, p in enumerate(persons, 1) if i in numbers
                          for t in p.track_ids]
            else:
                tracks = list(analysis.default_selection())
            if not tracks:
                return (f"{len(persons)} personne(s) trouvée(s), aucune à flouter "
                        "(la principale est gardée ; who='tous' pour toutes)")
            self.controller.set_face_blur(clip.id, tracks, key, style)
            return f"{len(persons)} personne(s) trouvée(s), visages floutés"

        self._run("visages", "Flou des visages", [Step(
            self._name(clip), controller, "analysisCompleted", "analysisFailed",
            "analysisCancelled", start, done)], reply)

    # -- recadrage sur un sujet -----------------------------------------------------------

    def reframe_subject(self, params: dict, reply: Reply) -> None:
        """Suit un sujet (rectangle dans l'image source) et cadre la vidéo dessus :
        un rush paysage dans un montage vertical garde la personne au centre."""

        window = self.window
        clip = self._video_clips(params, single=True)[0]
        rect = params.get("rect")
        if not rect or len(rect) != 4:
            raise self._error("rect = [x, y, largeur, hauteur] du sujet, en fractions de "
                              "l'image source (0-1), vu sur get_media_frames.")
        left, top, width, height = (float(v) for v in rect)
        if width <= 0.01 or height <= 0.01:
            raise self._error("rect trop petit.")
        zoom = float(params.get("zoom", 1.0))
        at = micro(params.get("time"))
        if at is None or not clip.timeline_start_us <= at < clip.timeline_end_us:
            at = clip.timeline_start_us + min(200_000, clip.duration_us // 2)
        kind = str(params.get("kind") or "auto")
        if kind not in ("auto", "person", "object"):
            kind = "auto"
        follow = list(params.get("follow_title_ids") or [])
        controller = window.subject_controller

        def start() -> bool:
            from cuvio.engines.ai.subject_tracking import source_time

            window._subject = {"clip_id": clip.id,  # noqa: SLF001
                               "rect": (max(0.0, left), max(0.0, top), min(1.0, width),
                                        min(1.0, height)),
                               "ref_us": int(at), "track": None, "running": True}
            controller.start(self.project, clip.id, int(source_time(clip, at)),
                             window._subject["rect"], object_mode=kind)  # noqa: SLF001
            return False

        def done(track) -> str:
            # La fenêtre a rangé la trace (son slot passe avant celui-ci).
            if window._subject.get("track") is None:  # noqa: SLF001
                window._subject["track"] = track  # noqa: SLF001
            from cuvio.engines.ai.subject_tracking import (
                follow_offset,
                follow_points,
                frame_on_subject,
            )

            found = self.editor._clip(clip.id)  # noqa: SLF001
            media = self.project.media.get(found.media_id)
            settings = self.project.settings
            scale, points = frame_on_subject(track, found, media, settings.width,
                                             settings.height, max(1.0, zoom))
            applied = self.controller.apply_subject_framing(found.id, scale, points)
            followed = 0
            for title_id in follow:
                target = self.controller.follow_target("title", str(title_id))
                if target is None:
                    continue
                item, start_us, duration_us = target
                found = self.editor._clip(clip.id)  # noqa: SLF001  (recadré)
                here = (item.property_value_at("position_x", int(start_us)),
                        item.property_value_at("position_y", int(start_us)))
                offset = follow_offset(track, found, media, settings.width, settings.height,
                                       int(start_us), here)
                pts = follow_points(track, found, media, settings.width, settings.height,
                                    int(start_us), None, start_us, duration_us, offset=offset)
                if self.controller.apply_subject_follow("title", str(title_id), pts):
                    followed += 1
            text = (f"vidéo cadrée sur le sujet (échelle {scale:.0f} %)" if applied
                    else "cadrage inchangé (déjà centré)")
            if followed:
                text += f", {followed} titre(s) le suivent"
            return text

        self._run("recadrage", "Recadrage sur le sujet", [Step(
            self._name(clip), controller, "trackingCompleted", "trackingFailed",
            "trackingCancelled", start, done)], reply)

    # -- changements de plan ------------------------------------------------------------

    def detect_scenes(self, params: dict, reply: Reply) -> None:
        window = self.window
        clips = self._video_clips(params)
        parameters = {"sensitivity_percent": int(params.get("sensitivity", 55)),
                      "minimum_interval_ms": int(float(params.get("min_interval", 0.5)) * 1000)}
        apply = params.get("apply", True) is not False
        controller = window.scene_detection_controller
        found_cuts: list[float] = []

        def step(clip) -> Step:
            def start() -> bool:
                window._start_scene_detection(clip.id, parameters)  # noqa: SLF001
                return False

            def done(result) -> str:
                cuts = list(result.cuts)
                base = result.timeline_start_us
                found_cuts.extend(round((base + c.time_us) / 1e6, 2) for c in cuts)
                if not cuts:
                    return "un seul plan"
                if apply:
                    ids = self.controller.apply_scene_cuts(result, cuts)
                    return f"{len(cuts)} changement(s) de plan, coupé en {len(ids)} clips"
                return f"{len(cuts)} changement(s) de plan (non coupés)"

            return Step(self._name(clip), controller, "analysisCompleted", "analysisFailed",
                        "analysisCancelled", start, done)

        self._run("plans", "Changements de plan", [step(c) for c in clips], reply,
                  lambda _m: {"coupes_timeline": found_cuts})

    # -- silences -----------------------------------------------------------------------

    def remove_silences(self, params: dict, reply: Reply) -> None:
        window = self.window
        clips = self._video_clips(params) if params.get("clip_ids") or params.get("clip_id") \
            else [c for c in self.project.timeline.clips
                  if self.project.media.get(c.media_id) is not None
                  and self.project.media[c.media_id].has_audio
                  and c.track == self.project.timeline.video_track_ids[0]]
        if not clips:
            raise self._error("Aucun clip avec du son.")
        action = str(params.get("action") or "remove")
        speed = float(params.get("speed", 4.0))
        parameters = {
            "threshold_db": float(params.get("threshold_db", -38.0)),
            "min_silence_ms": int(float(params.get("min_silence", 0.5)) * 1000),
            "margin_before_ms": int(float(params.get("margin_before", 0.1)) * 1000),
            "margin_after_ms": int(float(params.get("margin_after", 0.15)) * 1000),
            "adaptive_threshold": bool(params.get("adaptive", True)),
        }
        controller = window.silence_controller
        totals = {"secondes": 0.0}

        def step(clip) -> Step:
            def start() -> bool:
                window._start_silence_analysis(clip.id, parameters)  # noqa: SLF001
                return False

            def done(result) -> str:
                proposals = list(result.proposals)
                if not proposals:
                    return "aucun silence"
                seconds = sum(p.duration_us for p in proposals) / 1e6
                totals["secondes"] += seconds
                if action == "speed_up":
                    self.controller.apply_silence_speedup_proposals(
                        result, proposals, speed_factor=speed)
                    return f"{len(proposals)} silence(s) accéléré(s) ×{speed:g} ({seconds:.1f} s)"
                self.controller.apply_silence_proposals(result, proposals, close_gaps=True)
                return f"{len(proposals)} silence(s) retiré(s) ({seconds:.1f} s)"

            return Step(self._name(clip), controller, "analysisCompleted", "analysisFailed",
                        "analysisCancelled", start, done)

        self._run("silences", "Silences", [step(c) for c in clips], reply,
                  lambda _m: {"secondes_traitees": round(totals["secondes"], 1)})


__all__ = ["ClaudeAI", "Step"]
