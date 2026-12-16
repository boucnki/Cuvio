"""V0.19.0 : Claude et le multicam.

- ``create_multicam`` : cale des caméras (et micros) par le son puis crée la
  séquence multicam (tâche de fond) ;
- ``switch_angle`` : des changements d'angle à des temps donnés (``cuts``) ou
  des plans entiers (``clip_ids``), une étape d'annulation ;
- V0.19.1 ``auto_multicam`` : montage automatique (rythme posé / normal /
  dynamique, selon la musique ou qui parle), une étape d'annulation.
"""

from __future__ import annotations

import threading

from PySide6.QtCore import QTimer

from cuvio.claude_connector.tools import Reply


class ClaudeMulticam:
    def __init__(self, editor) -> None:
        self.editor = editor
        self.window = editor.window
        editor.handlers.update({"create_multicam": self.create_multicam,
                                "switch_angle": self.switch_angle,
                                "auto_multicam": self.auto_multicam})

    @property
    def controller(self):
        return self.window.controller

    def create_multicam(self, params: dict, reply: Reply) -> None:
        from cuvio.claude_connector.editing import ToolError
        from cuvio.services.multicam import synchronize

        project = self.controller.project
        ids = params.get("media_ids") or []
        if isinstance(ids, str):
            ids = [ids]
        medias = [project.media[i] for i in ids if i in project.media]
        unknown = [i for i in ids if i not in project.media]
        if unknown:
            raise ToolError(f"media_ids inconnus : {unknown} (list_media)")
        if len(medias) == 1 and medias[0].has_video and not medias[0].is_image:
            # V0.19.6 : une seule caméra : faux multicam (cadrages de la même prise)
            self._virtual(medias[0], params, reply)
            return
        if len(medias) < 2 or not any(m.has_video and not m.is_image for m in medias):
            raise ToolError("media_ids : au moins deux médias de la même scène, dont une vidéo "
                            "(caméras et micros à part) — ou une seule vidéo pour un faux "
                            "multicam.")
        audio = params.get("audio_media_id")
        if audio and audio not in ids:
            raise ToolError("audio_media_id doit être l'un des media_ids.")
        ffmpeg = self.controller.export_engine.tools.ffmpeg
        decode = getattr(self, "decode", None)          # tests : pas de FFmpeg

        def work(job) -> dict:
            def progress(percent, text):
                job.progress = min(95, int(percent))
                job.message = text

            result = synchronize(medias, ffmpeg=ffmpeg, reference_id=audio, progress=progress,
                                 cancel=job.cancel.is_set, decode=decode)
            angles = result.normalized()
            from cuvio.services.multicam import best_audio

            main = audio or best_audio(angles) or result.reference_id
            if not project.media[main].has_audio:
                main = next((a.media_id for a in angles if a.has_audio), None)
            audio_ids = [main] if main else []
            if params.get("extra_mics", True):
                audio_ids += [a.media_id for a in angles if a.media_id != main and a.has_audio
                              and not a.has_video]
            videos = [a for a in angles if a.has_video]
            preferred_id = params.get("start_angle_media_id")
            preferred = next((i for i, a in enumerate(videos) if a.media_id == preferred_id), 0)
            done = threading.Event()
            outcome: dict = {}

            def apply() -> None:
                try:
                    errors: list[str] = []
                    self.controller.errorOccurred.connect(errors.append)
                    try:
                        outcome["sequence"] = self.controller.create_multicam_sequence(
                            angles, audio_ids=audio_ids, main_audio_id=main,
                            preferred=preferred, name=str(params.get("name") or "Multicam"))
                    finally:
                        self.controller.errorOccurred.disconnect(errors.append)
                    if not outcome["sequence"]:
                        outcome["error"] = errors[0] if errors else "création impossible"
                except Exception as exc:  # noqa: BLE001
                    outcome["error"] = str(exc)
                finally:
                    done.set()

            QTimer.singleShot(0, self.window, apply)
            done.wait(60)
            if "error" in outcome:
                raise RuntimeError(outcome["error"])
            timeline = self.controller.project.timeline
            rhythm = str(params.get("rhythm") or "un")
            auto = None
            if rhythm not in ("un", "aucun", "none"):
                job.message = "Montage automatique…"
                auto = self._auto(job, rhythm, str(params.get("mode") or "auto"), 0)
            data = {"sequence": self.controller.project.active_sequence.name,
                    "angles": [{"angle": i + 1, "media": a["name"],
                                "debut_sur_la_sequence": round(a["start_us"] / 1e6, 3),
                                "calage": a.get("method"),
                                "confiance": a.get("confidence"),
                                "fiable": a.get("method") in ("reference", "manuel")
                                or a.get("confidence", 0) >= 1.6}
                               for i, a in enumerate(timeline.multicam.get("angles", []))],
                    "son": timeline.multicam.get("audio"),
                    "montage_automatique": auto,
                    "suite": "auto_multicam pour monter automatiquement (ou rhythm à la "
                             "création) ; switch_angle cuts=[{time, angle}] pour retoucher (angle 1 = premier "
                             "de la liste) ; get_frame pour vérifier un angle ; un angle peu "
                             "fiable : préviens l'utilisateur (il corrige le décalage dans "
                             "Séquence › Créer une séquence multicam…)."}
            return data

        job = self.editor.jobs.start("multicam", "Synchronisation multicam", work)
        self.editor.get_job({"job_id": job.id, "wait": 45}, reply)

    def _virtual(self, media, params: dict, reply: Reply) -> None:
        """V0.19.6 : faux multicam d'une seule prise (visages → cadrages), puis
        montage automatique selon qui parle."""

        from cuvio.services import virtual_multicam
        from cuvio.services.multicam import AngleSync

        ffmpeg = self.controller.export_engine.tools.ffmpeg
        analyzer = getattr(self, "people_analyzer", None)          # tests

        def work(job) -> dict:
            def progress(percent, text):
                job.progress = min(60, int(percent * 0.6))
                job.message = text

            if analyzer is not None:
                people = analyzer(media)
            else:
                people = virtual_multicam.analyze_people(media, ffmpeg=ffmpeg,
                                                         progress=progress,
                                                         cancel=job.cancel.is_set)
            if job.cancel.is_set():
                raise RuntimeError("annulé")
            if not people.people:
                raise RuntimeError("Je ne vois aucun visage dans cette vidéo : pas de faux "
                                   "multicam possible.")
            virtual_multicam.remember_people(media.id, people)
            done = threading.Event()
            outcome: dict = {}

            def apply() -> None:
                try:
                    errors: list[str] = []
                    self.controller.errorOccurred.connect(errors.append)
                    try:
                        outcome["sequence"] = self.controller.create_multicam_sequence(
                            [AngleSync(media.id, media.filename)], audio_ids=[],
                            name=str(params.get("name") or "Faux multicam"),
                            virtual_people=people.people)
                    finally:
                        self.controller.errorOccurred.disconnect(errors.append)
                    if not outcome["sequence"]:
                        outcome["error"] = errors[0] if errors else "création impossible"
                except Exception as exc:  # noqa: BLE001
                    outcome["error"] = str(exc)
                finally:
                    done.set()

            QTimer.singleShot(0, self.window, apply)
            done.wait(60)
            if "error" in outcome:
                raise RuntimeError(outcome["error"])
            timeline = self.controller.project.timeline
            rhythm = str(params.get("rhythm") or "normal")
            auto = None
            if rhythm not in ("un", "aucun", "none"):
                job.message = "Montage automatique (qui parle, rires)…"
                auto = self._auto(job, rhythm, str(params.get("mode") or "parole"), 0)
            return {"sequence": self.controller.project.active_sequence.name,
                    "faux_multicam": True,
                    "personnes": len(people.people),
                    "angles": [{"angle": i + 1, "cadrage": a["name"],
                                "agrandissement": a.get("scale_percent")}
                               for i, a in enumerate(timeline.multicam.get("angles", []))],
                    "montage_automatique": auto,
                    "suite": "switch_angle pour retoucher ; get_frame pour vérifier un "
                             "cadrage ; auto_multicam variant=1 pour une autre version."}

        job = self.editor.jobs.start("multicam", "Faux multicam", work)
        self.editor.get_job({"job_id": job.id, "wait": 45}, reply)

    def _auto(self, job, rhythm: str, mode: str, variant: int, main: int | None = None,
              trim: bool = True) -> dict:
        """Analyse (dans le fil de la tâche) puis montage sur le fil Qt."""

        from cuvio.services import multicam_auto

        holder: dict = {}
        ready = threading.Event()

        def read_inputs() -> None:
            try:
                holder["inputs"] = multicam_auto.auto_inputs(self.controller.project)
            finally:
                ready.set()

        QTimer.singleShot(0, self.window, read_inputs)
        ready.wait(30)
        inputs = holder.get("inputs")
        if inputs is None:
            raise RuntimeError("La séquence ouverte n'est pas multicam (create_multicam).")

        def progress(percent, text):
            job.progress = min(95, int(percent))
            job.message = text

        analysis = multicam_auto.run_analysis(
            inputs, ffmpeg=self.controller.export_engine.tools.ffmpeg, progress=progress,
            cancel=job.cancel.is_set, decode=getattr(self, "decode", None),
            rush_analyzer=getattr(self, "rush_analyzer", None))
        if job.cancel.is_set():
            raise RuntimeError("annulé")
        done = threading.Event()
        outcome: dict = {}

        def apply() -> None:
            try:
                current = multicam_auto.auto_inputs(self.controller.project)
                if current is None or current["key"] != inputs["key"]:
                    outcome["error"] = "La séquence a changé pendant l'analyse."
                    return
                result = multicam_auto.plan(analysis, rhythm=rhythm, mode=mode,
                                            preferred=inputs["preferred"], variant=variant,
                                            main=main, trim=trim)
                errors: list[str] = []
                self.controller.errorOccurred.connect(errors.append)
                try:
                    message = "Montage automatique : " + result.summary() + "."
                    placed = self.controller.multicam_apply_plan(result.segments, message=message,
                                                                 window=result.window)
                finally:
                    self.controller.errorOccurred.disconnect(errors.append)
                if not placed:
                    outcome["error"] = errors[0] if errors else "aucun plan posé"
                    return
                timeline = self.controller.project.timeline
                outcome["data"] = {
                    "rythme": multicam_auto.RHYTHM_LABELS[result.rhythm],
                    "selon": multicam_auto.MODE_LABELS[result.mode],
                    "resume": result.summary(),
                    "notes": result.notes,
                    "roles": result.roles,
                    "voix_reconnues": analysis.voice_count,
                    "rires": [{"debut": round(x, 2), "fin": round(y, 2)}
                              for x, y in analysis.laughs[:30]],
                    "tempo_bpm": round(analysis.bpm, 1) if analysis.bpm else None,
                    "angles_utilises": result.usage(analysis.angles),
                    "plans": [{"clip_id": c.id, "debut": round(c.timeline_start_us / 1e6, 3),
                               "fin": round(c.timeline_end_us / 1e6, 3),
                               "angle": c.multicam_angle + 1}
                              for c in sorted(timeline.clips, key=lambda c: c.timeline_start_us)
                              if c.track == 0 and c.multicam_angle >= 0][:80],
                }
            except Exception as exc:  # noqa: BLE001
                outcome["error"] = str(exc)
            finally:
                done.set()

        QTimer.singleShot(0, self.window, apply)
        done.wait(60)
        if "error" in outcome:
            raise RuntimeError(outcome["error"])
        return outcome.get("data", {})

    def auto_multicam(self, params: dict, reply: Reply) -> None:
        from cuvio.claude_connector.editing import ToolError
        from cuvio.services import multicam_auto, multicam_edit

        self.editor.use_sequence(params)
        if not multicam_edit.is_multicam(self.controller.project.timeline):
            raise ToolError("La séquence ouverte n'est pas multicam (create_multicam).")
        rhythm = multicam_auto.normalize_rhythm(params.get("rhythm"))
        if rhythm == "un":
            rhythm = "normal"
        mode = multicam_auto.normalize_mode(params.get("mode"))
        variant = int(params.get("variant") or 0)
        count = len(multicam_edit.angles(self.controller.project.timeline))
        audio = params.get("audio_media_id")
        if audio:
            ids = {s.get("media_id") for s in
                   multicam_edit.sound_sources(self.controller.project.timeline)}
            if audio not in ids:
                raise ToolError("audio_media_id : un des sons calés de la séquence multicam "
                                f"({len(ids)} son(s) ; list_media).")
            errors: list[str] = []
            self.controller.errorOccurred.connect(errors.append)
            try:
                changed = self.controller.multicam_set_main_audio(str(audio))
            finally:
                self.controller.errorOccurred.disconnect(errors.append)
            if not changed and errors:
                raise ToolError(errors[0])
        main = params.get("main_angle")
        if main is not None:
            main = int(main) - 1
            if not 0 <= main < count:
                raise ToolError(f"main_angle : 1 à {count}.")

        def work(job) -> dict:
            return self._auto(job, rhythm, mode, variant, main,
                              params.get("trim_silence") is not False)

        job = self.editor.jobs.start("multicam", "Montage multicam automatique", work)
        self.editor.get_job({"job_id": job.id, "wait": 45}, reply)

    def switch_angle(self, params: dict, reply: Reply) -> None:
        from cuvio.claude_connector.editing import ToolError
        from cuvio.services import multicam_edit

        self.editor.use_sequence(params)
        timeline = self.controller.project.timeline
        if not multicam_edit.is_multicam(timeline):
            raise ToolError("La séquence ouverte n'est pas multicam (create_multicam).")
        count = len(multicam_edit.angles(timeline))
        errors: list[str] = []
        self.controller.errorOccurred.connect(errors.append)
        try:
            if params.get("cuts"):
                cuts = []
                for item in params["cuts"]:
                    angle = int(item.get("angle", 0)) - 1
                    if not 0 <= angle < count:
                        raise ToolError(f"angle {angle + 1} : cette séquence a {count} angle(s).")
                    cuts.append((int(round(float(item["time"]) * 1_000_000)), angle))
                done = self.controller.multicam_apply_cuts(cuts)
            elif params.get("clip_ids"):
                angle = int(params.get("angle", 0)) - 1
                if not 0 <= angle < count:
                    raise ToolError(f"angle : 1 à {count}.")
                done = self.controller.multicam_switch(list(params["clip_ids"]), angle)
            else:
                raise ToolError("cuts=[{time, angle}] ou clip_ids + angle.")
        finally:
            self.controller.errorOccurred.disconnect(errors.append)
        if not done:
            raise ToolError(errors[0] if errors else "Aucun changement (déjà sur cet angle ?).")
        plans = [{"clip_id": c.id, "debut": round(c.timeline_start_us / 1e6, 3),
                  "fin": round(c.timeline_end_us / 1e6, 3), "angle": c.multicam_angle + 1}
                 for c in sorted(timeline.clips, key=lambda c: c.timeline_start_us)
                 if c.track == 0 and c.multicam_angle >= 0]
        self.editor._done(reply, f"{done} changement(s) d'angle.", plans=plans[:80])


__all__ = ["ClaudeMulticam"]
