"""Ce que Claude peut faire dans Cuvio (V0.18.1).

Chaque outil d'écriture est **une seule étape d'annulation** « Claude : … »,
même s'il fait beaucoup de choses (``assemble`` pose 40 plans : un Ctrl+Z). Si
une partie échoue, tout l'outil est annulé et l'erreur est rendue à Claude.

Les exports et l'écrasement d'un fichier passent par une confirmation dans
Cuvio (choix de Clément, 2026-11-21) : l'outil ouvre la fenêtre, l'utilisateur
valide.
"""

from __future__ import annotations

import base64
import re
from contextlib import contextmanager
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QMessageBox

from cuvio.claude_connector import analysis


def threading_event():
    import threading

    return threading.Event()
from cuvio.claude_connector.tools import Reply, micro, seconds


class ToolError(Exception):
    """Erreur expliquée à Claude (paramètre faux, clip introuvable…)."""


def _require(params: dict, key: str):
    if params.get(key) in (None, "", []):
        raise ToolError(f"Paramètre manquant : {key}")
    return params[key]


class ClaudeEditor:
    def __init__(self, window) -> None:
        self.window = window
        self.jobs = analysis.JobManager()
        self._reports: dict[str, analysis.RushReport] = {}
        self.viewed: set[str] = set()       # V0.18.3 : rushs regardés par Claude
        self.reviewed = False
        self.listened = False           # V0.18.6 : listen_audio lancé
        self.ignored: dict[str, set[str]] = {}     # V0.18.8 : remarques ignorées par séquence
        self.review_rounds: dict[str, int] = {}
        self.handlers = {
            # montage
            "import_media": self.import_media,
            "new_sequence": self.new_sequence,
            "open_sequence": self.open_sequence,
            "manage_sequence": self.manage_sequence,
            "assemble": self.assemble,
            "edit_clips": self.edit_clips,
            "split": self.split,
            "delete_clips": self.delete_clips,
            "cut_ranges": self.cut_ranges,
            "apply_effect": self.apply_effect,
            "add_title": self.add_title,
            "edit_title": self.edit_title,
            "delete_title": self.delete_title,
            "add_transition": self.add_transition,
            "add_sound": self.add_sound,
            "add_music": self.add_music,
            "add_marker": self.add_marker,
            "make_subtitles": self.make_subtitles,
            "select": self.select,
            "seek": self.seek,
            "run_command": self.run_command,
            "undo": self.undo,
            "redo": self.redo,
            "save_project": self.save_project,
            "export_video": self.export_video,
            "exchange_xml": self.exchange_xml,
            "list_effects": self.list_effects,
            # V0.18.2 : ce qui rend un montage vivant
            "color_grade": self.color_grade,
            "speed_effect": self.speed_effect,
            "clean_audio": self.clean_audio,
            "get_editing_guide": self.get_editing_guide,
            # V0.18.3 : manuel de Cuvio et relecture du montage
            "get_manual": self.get_manual,
            "review_edit": self.review_edit,
            # analyse des rushs
            "analyze_rushes": self.analyze_rushes,
            "get_job": self.get_job,
            "get_rush_analysis": self.get_rush_analysis,
            "get_media_frames": self.get_media_frames,
        }

    # -- utilitaires ---------------------------------------------------------------

    @property
    def controller(self):
        return self.window.controller

    @property
    def project(self):
        return self.window.controller.project

    @property
    def timeline(self):
        return self.window.controller.project.timeline

    def __call__(self, method: str, params: dict, reply: Reply) -> bool:
        handler = self.handlers.get(method)
        if handler is None:
            return False
        try:
            with self.quiet_errors():
                handler(params, reply)
        except ToolError as exc:
            reply({"ok": False, "error": str(exc)})
        except Exception as exc:  # noqa: BLE001
            reply({"ok": False, "error": f"Erreur dans Cuvio : {exc}"})
        return True

    def _media(self, media_id: str):
        media = self.project.media.get(str(media_id))
        if media is None:
            by_name = [m for m in self.project.media.values() if m.filename == str(media_id)]
            if len(by_name) == 1:
                return by_name[0]
            raise ToolError(f"Média introuvable : {media_id} (voir list_media).")
        return media

    def _clip(self, clip_id: str):
        timeline = self.timeline
        index = timeline.clip_index(str(clip_id))
        if index < 0:
            raise ToolError(f"Clip introuvable : {clip_id} (voir get_timeline).")
        return timeline.clips[index]

    @contextmanager
    def quiet_errors(self):
        """Les erreurs de Cuvio vont à Claude, pas dans une fenêtre qui bloque."""

        controller, window = self.controller, self.window
        slot = getattr(window, "_show_error", None)
        connected = False
        if slot is not None:
            try:
                controller.errorOccurred.disconnect(slot)
                connected = True
            except (RuntimeError, TypeError):
                connected = False
        try:
            yield
        finally:
            if connected:
                controller.errorOccurred.connect(slot)

    def track(self, label, *, video: bool = True, create: bool = False) -> int:
        """« V1 », « V3 », « A2 » → identifiant de piste ; crée la piste au besoin."""

        timeline = self.timeline
        if label in (None, ""):
            return timeline.video_track_ids[0] if video else timeline.audio_track_ids[0]
        text = str(label).strip().upper()
        match = re.fullmatch(r"([VA])\s*(\d+)", text)
        if not match:
            raise ToolError(f"Piste inconnue : {label} (ex. V1, V2, A1).")
        kind, number = match.group(1), int(match.group(2))
        from cuvio.core.models.timeline import (
            AUDIO_TRACK_FIRST,
            MAX_AUDIO_TRACKS,
            MAX_VIDEO_TRACKS,
            video_track_id,
        )

        if kind == "V":
            if number > MAX_VIDEO_TRACKS:
                raise ToolError(f"{MAX_VIDEO_TRACKS} pistes vidéo au plus.")
            while create and timeline.video_track_count < number:
                self.controller.timeline_engine.add_video_track()
            track = video_track_id(number)
        else:
            if number > MAX_AUDIO_TRACKS:
                raise ToolError(f"{MAX_AUDIO_TRACKS} pistes audio au plus.")
            while create and timeline.audio_track_count < number:
                self.controller.timeline_engine.add_audio_track()
            track = AUDIO_TRACK_FIRST + number - 1
        if not timeline.has_track(track):
            raise ToolError(f"La piste {text} n'existe pas encore.")
        return track

    def _refresh(self) -> None:
        controller = self.controller
        controller.timelineChanged.emit(controller.project.timeline)
        controller.projectChanged.emit(controller.project)
        controller.playback.refresh_timeline()
        refresh_audio = getattr(controller.playback, "refresh_audio_settings", None)
        if refresh_audio is not None:
            refresh_audio()

    @contextmanager
    def transaction(self, label: str):
        """Tout ce qui se passe dedans = une étape d'annulation « Claude : label ».
        Une erreur (exception ou message d'erreur de Cuvio) annule tout."""

        controller = self.controller
        before = controller._snapshot()  # noqa: SLF001
        errors: list[str] = []
        controller.errorOccurred.connect(errors.append)
        controller._record_history = lambda *_a, **_k: None  # noqa: SLF001
        # V0.18.5 : pas de rafraîchissement complet (timeline, lecteur, inspecteur,
        # photo du projet dans le diagnostic) après CHAQUE petite opération : un
        # seul à la fin. Chez Clément, chaque réglage de clip gelait l'interface
        # 400-500 ms.
        nested = "_timeline_mutated" in vars(controller)
        if not nested:
            def quiet(_message, history_label, before, seek_position=None) -> None:
                controller._follow_edit_with_subtitles(before, history_label)  # noqa: SLF001

            controller._timeline_mutated = quiet  # noqa: SLF001
            controller._audio_mutated = lambda *_a, **_k: None  # noqa: SLF001
        failed: Exception | None = None
        try:
            yield errors
        except Exception as exc:  # noqa: BLE001
            failed = exc
        finally:
            del controller._record_history  # noqa: SLF001
            if not nested:
                del controller._timeline_mutated  # noqa: SLF001
                del controller._audio_mutated  # noqa: SLF001
            try:
                controller.errorOccurred.disconnect(errors.append)
            except (RuntimeError, TypeError):
                pass
        if failed is None and errors:
            failed = ToolError(" ; ".join(dict.fromkeys(errors)))
        if failed is not None:
            if not controller._same_project_state(before, controller._snapshot()):  # noqa: SLF001
                controller._restore_snapshot(before)  # noqa: SLF001
            if isinstance(failed, ToolError):
                raise ToolError(f"{failed} — rien n'a été modifié.")
            raise ToolError(f"Erreur : {failed} — rien n'a été modifié.") from failed
        if controller._same_project_state(before, controller._snapshot()):  # noqa: SLF001
            return
        controller.project.touch()
        controller._record_history(f"Claude : {label}", before)  # noqa: SLF001
        controller._mark_dirty()  # noqa: SLF001
        self._refresh()
        from cuvio.services.diagnostic_service import diagnostic_project_snapshot

        diagnostic_project_snapshot(controller.project, f"Claude : {label}")

    def _done(self, reply: Reply, message: str, **data) -> None:
        payload = {"message": message, **{k: v for k, v in data.items() if v is not None}}
        payload["annuler"] = self.controller.history.undo_label or None
        # V0.18.8 : toujours dire sur quelle séquence on travaille (make_version avait
        # copié l'ancien réel au lieu du vlog).
        active = self.project.active_sequence
        payload.setdefault("sequence_active", active.name if active else None)
        missing = self.polish_checklist()
        if missing:
            payload["pas_encore_fait"] = missing
        reply({"ok": True, "data": payload})

    def polish_checklist(self) -> list[str]:
        """Ce qui manque pour un montage vivant (rappelé à Claude après chaque
        action) : couleur, zooms et effets, sons, titres, musique, sous-titres."""

        timeline = self.timeline
        video = [c for c in timeline.clips if timeline.is_video_track(c.track)
                 and c.media_id in self.project.media
                 and not self.project.media[c.media_id].is_image]
        if len(video) < 2:
            return []
        minutes = max(0.25, timeline.duration_us / 60e6)
        todo = []
        colored = sum(1 for c in video if any(abs(getattr(c, k)) > 0.01 for k in (
            "exposure_ev", "contrast_percent", "vibrance_percent", "temperature_percent",
            "highlights_percent", "shadows_percent")) or c.saturation_percent != 100 or c.lut_path)
        if colored < len(video) * 0.6:
            todo.append(f"couleur : {colored}/{len(video)} plans corrigés → color_grade")
        lively = sum(1 for c in video if c.property_keyframes or c.applied_recipes or c.effects)
        if lively < max(2, round(minutes * 6)):
            todo.append(f"zooms et effets : {lively} plan(s) animé(s), vise ~6 par minute "
                        "→ apply_effect (punch_in, zoom_rebond, secousse…) sur les phrases fortes")
        sounds = [c for c in timeline.clips if not timeline.is_video_track(c.track)
                  and self.project.media.get(c.media_id) is not None
                  and c.duration_us < 15_000_000]
        memes = [c for c in timeline.clips if timeline.is_video_track(c.track) and c.track != 0]
        if len(sounds) + len(memes) < max(2, round(minutes * 3)):
            todo.append(f"sons et mèmes : {len(sounds) + len(memes)}, vise ~3 par minute "
                        "→ search_sounds puis add_sound (whoosh sur les coupes, mèmes sur les réactions)")
        if not timeline.title_clips:
            todo.append("titres : aucun → add_title (accroche du début, chapitres, mots-clés)")
        music = [c for c in timeline.clips if not timeline.is_video_track(c.track)
                 and c.duration_us >= 15_000_000]
        if not music:
            todo.append("musique : aucune → add_music (fichier de l'utilisateur ou Ma bibliothèque)")
        if not self.project.subtitles:
            todo.append("sous-titres : aucun → make_subtitles (style : hormozi, karaoke…)")
        # V0.18.3 : ce que Claude oubliait (rushs pas regardés, photos, bandes noires).
        media = self.project.media
        used = {c.media_id for c in timeline.clips}
        rushes = [m for m in media.values() if m.has_video and not m.is_image
                  and m.duration_us > 3_000_000 and m.id not in used]
        unseen = [m for m in rushes if m.id not in self.viewed]
        if unseen:
            todo.append(f"rushs : {len(unseen)} écarté(s) sans être regardés → "
                        "get_media_frames sur chacun (inserts, réactions, beaux plans)")
        photos = [m for m in media.values() if m.is_image and m.id not in used]
        if photos:
            todo.append(f"photos : {len(photos)} pas utilisée(s) → inserts sur V2 "
                        "(assemble track=V2 + animate_clip ou layout_clips pip_*)")
        from cuvio.claude_connector.review import letterboxed

        settings = self.project.settings
        bars = [c for c in video if c.track == timeline.video_track_ids[0]
                and letterboxed(c, media.get(c.media_id), settings.width, settings.height)]
        if bars:
            todo.append(f"bandes noires : {len(bars)} plan(s) d'un autre format → "
                        "reframe_subject, ou apply_effect fond_flou")
        # V0.18.6 : illustrer ce qui est dit, écouter le son.
        overlays = [c for c in timeline.clips if timeline.is_video_track(c.track)
                    and c.track != timeline.video_track_ids[0]]
        if timeline.duration_us > 40_000_000 and len(overlays) < max(1, round(minutes)):
            todo.append(f"illustrations : {len(overlays)} plan(s) au-dessus de V1 → "
                        "search_visuals (lieux, objets, personnes citées) + add_visual, "
                        "rushs écartés en inserts, add_card pour structurer")
        if not self.listened and any(not timeline.is_video_track(c.track) for c in timeline.clips):
            todo.append("son : listen_audio (niveaux voix / musique / sons), puis fix_edit "
                        "actions=[volumes]")
        if not self.reviewed:
            todo.append("à la fin : review_edit (relecture), puis fix_edit et corrige le reste")
        # V0.18.8 : ce que Claude a décidé d'ignorer ne revient plus ; après 3 relectures,
        # plus de rappel du tout.
        if self.review_rounds.get(self.project.active_sequence_id, 0) >= 3:
            return []
        ignored = self.ignored_kinds()
        prefixes = {"couleur": "couleur", "zooms": "effets", "sons et": "sons",
                    "titres": "titres", "musique": "musique", "sous-titres": "sous_titres",
                    "rushs": "rushs", "photos": "photos", "bandes": "bandes_noires",
                    "illustrations": "illustrations", "son :": "son"}
        return [item for item in todo if not any(
            item.startswith(prefix) and kind in ignored for prefix, kind in prefixes.items())]

    # -- médias et séquences -------------------------------------------------------

    def import_media(self, params: dict, reply: Reply) -> None:
        paths = [str(Path(p).expanduser()) for p in _require(params, "paths")]
        missing = [p for p in paths if not Path(p).exists()]
        if missing:
            raise ToolError("Fichiers introuvables : " + ", ".join(missing[:5]))
        files: list[str] = []
        for path in paths:
            folder = Path(path)
            if folder.is_dir():
                files += sorted(str(f) for f in folder.iterdir()
                                if f.is_file() and f.suffix.lower() in MEDIA_SUFFIXES)
            else:
                files.append(path)
        if not files:
            raise ToolError("Aucun fichier vidéo, audio ou image dans ces dossiers.")
        before = set(self.project.media)
        self.controller.import_media(files)
        new = [m for key, m in self.project.media.items() if key not in before]
        self._done(reply, f"{len(new)} média(s) importé(s).", medias=[
            {"id": m.id, "nom": m.filename, "duree": seconds(m.duration_us),
             "type": m.media_kind} for m in new])

    def new_sequence(self, params: dict, reply: Reply) -> None:
        sequence_id = self.controller.new_sequence(str(params.get("name") or "Montage de Claude"))
        self._done(reply, "Nouvelle séquence ouverte (vide).", sequence_id=sequence_id,
                   nom=self.project.active_sequence.name)

    def find_sequence(self, wanted):
        wanted = str(wanted or "").strip()
        slot = self.project.sequence(wanted) or next(
            (s for s in self.project.sequences if s.name == wanted), None) or next(
            (s for s in self.project.sequences if s.name.casefold() == wanted.casefold()), None)
        if slot is None:
            names = ", ".join(f"« {s.name} »" for s in self.project.sequences)
            raise ToolError(f"Séquence introuvable : {wanted}. Séquences : {names}.")
        return slot

    def use_sequence(self, params: dict):
        """V0.18.8 : ``sequence`` (id ou nom) dans un outil → cette séquence est
        ouverte avant d'agir. Renvoie la séquence active."""

        if params.get("sequence"):
            slot = self.find_sequence(params["sequence"])
            if slot.id != self.project.active_sequence_id:
                self.controller.activate_sequence(slot.id)
        return self.project.active_sequence

    def open_sequence(self, params: dict, reply: Reply) -> None:
        slot = self.find_sequence(_require(params, "sequence"))
        if slot.id != self.project.active_sequence_id:
            self.controller.activate_sequence(slot.id)
        self._done(reply, f"Séquence « {slot.name} » ouverte.")

    def manage_sequence(self, params: dict, reply: Reply) -> None:
        """V0.18.8 : lister, renommer, supprimer, dupliquer une séquence."""

        action = str(params.get("action") or "list")
        controller = self.controller
        if action == "list":
            active = self.project.active_sequence_id
            reply({"ok": True, "data": {"sequences": [
                {"id": slot.id, "nom": slot.name, "active": slot.id == active}
                for slot in self.project.sequences]}})
            return
        slot = self.find_sequence(params.get("sequence") or self.project.active_sequence_id)
        if action == "rename":
            name = " ".join(str(params.get("name") or "").split())
            if not name:
                raise ToolError("name : nouveau nom.")
            with self.transaction(f"Séquence renommée « {name[:30]} »"):
                controller.rename_sequence(slot.id, name)
            self._done(reply, f"« {slot.name} » renommée.")
        elif action == "delete":
            if len(self.project.sequences) <= 1:
                raise ToolError("C'est la seule séquence du projet : elle ne peut pas être supprimée.")
            name = slot.name
            with self.transaction(f"Séquence « {name[:30]} » supprimée"):
                controller.delete_sequence(slot.id)
            self._done(reply, f"Séquence « {name} » supprimée (Ctrl+Z la rend).")
        elif action == "duplicate":
            with self.transaction(f"Copie de « {slot.name[:30]} »"):
                new_id = controller.duplicate_sequence(slot.id)
                if params.get("name") and new_id:
                    controller.rename_sequence(new_id, str(params["name"]))
            self._done(reply, "Séquence copiée et ouverte.", sequence_id=new_id)
        else:
            raise ToolError("action : list, rename, delete ou duplicate.")

    # -- montage -------------------------------------------------------------------

    def assemble(self, params: dict, reply: Reply) -> None:
        """Pose des passages de rushs à la suite (montage « bout à bout »)."""

        from cuvio.core.timecode import snap_to_frame

        segments = _require(params, "segments")
        controller = self.controller
        engine = controller.timeline_engine
        placed: list[dict] = []
        wanted_format = str(params.get("format") or "auto").replace("x", ":")
        if wanted_format not in ("auto", "garder", *controller.SEQUENCE_FORMATS):
            raise ToolError("format : auto, garder, " + ", ".join(controller.SEQUENCE_FORMATS))
        empty_before = not any(self.timeline.is_video_track(c.track) for c in self.timeline.clips)
        format_note = None
        with self.transaction(f"Montage ({len(segments)} plan(s))"):
            default_track = self.track(params.get("track") or "V1", create=True)
            # V0.18.8 : le format d'une séquence neuve ne dépend plus du seul premier
            # plan (16:9 devenu un rectangle étroit chez Clément) : format demandé, ou
            # celui de la MAJORITÉ des plans posés.
            if empty_before and wanted_format != "garder":
                format_note = self._choose_format(segments, wanted_format)
            at = params.get("at", "end")
            position = None if at in (None, "end") else micro(at)
            for index, segment in enumerate(segments, 1):
                media = self._media(_require(segment, "media_id"))
                if not media.is_online:
                    raise ToolError(f"Fichier introuvable sur le disque : {media.filename}")
                track = (self.track(segment["track"], create=True) if segment.get("track")
                         else default_track)
                if not media.has_video and self.timeline.is_video_track(track):
                    track = self.track("A1")
                if track not in (default_track,) and position is None:
                    start_us = max((c.timeline_end_us for c in self.timeline.clips
                                    if c.track == track), default=0)
                else:
                    start_us = position
                if start_us is None:
                    start_us = max((c.timeline_end_us for c in self.timeline.clips
                                    if c.track == track), default=0)
                duration = media.duration_us
                if media.is_image:
                    source_in = 0
                    source_out = micro(segment.get("end", 4.0) - float(segment.get("start", 0) or 0)) \
                        if segment.get("end") else 4_000_000
                else:
                    source_in = micro(segment.get("start") or 0) or 0
                    source_out = micro(segment["end"]) if segment.get("end") is not None else duration
                    source_in = snap_to_frame(min(source_in, duration), media.fps_numerator or 25,
                                              media.fps_denominator or 1)
                    source_out = snap_to_frame(min(source_out, duration), media.fps_numerator or 25,
                                               media.fps_denominator or 1)
                if source_out - source_in < 40_000:
                    raise ToolError(f"Plan {index} : passage trop court ou fin avant le début.")
                if media.has_video and self.timeline.is_video_track(track):
                    controller._adopt_first_clip_format(media)  # noqa: SLF001
                clip = engine.insert_media(media, timeline_start_us=start_us,
                                           ripple_on_collision=True, track=track,
                                           clip_duration_us=source_out - source_in)
                if not media.is_image:
                    clip.source_in_us, clip.source_out_us = source_in, source_out
                engine.validate()
                controller._auto_blur_for(clip)  # noqa: SLF001
                self._apply_changes(clip, segment)
                placed.append({"clip_id": clip.id, "piste": self.timeline.track_label(clip.track),
                               "debut": seconds(clip.timeline_start_us),
                               "fin": seconds(clip.timeline_end_us), "media": media.filename})
                if track == default_track:
                    position = clip.timeline_end_us
        settings = self.project.settings
        other = self._other_orientation(placed)
        self._done(reply, f"{len(placed)} plan(s) posé(s).", clips=placed,
                   duree_montage=seconds(self.timeline.duration_us),
                   format=f"{settings.width}x{settings.height}", format_choisi=format_note,
                   attention=(f"{other} plan(s) dans l'autre sens que la séquence : posés en "
                              "entier sur fond flou. Pour remplir l'image : edit_clips "
                              "fill_frame=true ou reframe_subject ; pour un autre format : "
                              "set_format.") if other else None)

    def _choose_format(self, segments: list, wanted: str) -> str | None:
        """Séquence vide : format demandé ou majoritaire (durée des plans vidéo)."""

        controller = self.controller
        weights: dict[str, float] = {}
        by_key: dict[str, object] = {}
        for segment in segments:
            media = self.project.media.get(str(segment.get("media_id")))
            if media is None or not media.has_video or media.is_image or not media.width:
                continue
            key = "9:16" if media.height > media.width * 1.05 else (
                "1:1" if abs(media.height - media.width) <= media.width * 0.05 else "16:9")
            start = float(segment.get("start") or 0)
            end = float(segment.get("end") or media.duration_us / 1e6)
            weights[key] = weights.get(key, 0.0) + max(0.1, end - start)
            by_key.setdefault(key, media)
        if not weights:
            return None
        majority = max(weights, key=weights.get)
        controller._adopt_first_clip_format(by_key[majority])  # noqa: SLF001 - fréquence
        if wanted in controller.SEQUENCE_FORMATS:
            settings = self.project.settings
            current = "9:16" if settings.height > settings.width * 1.05 else (
                "1:1" if abs(settings.height - settings.width) <= settings.width * 0.05 else "16:9")
            if current != wanted or wanted in ("4:5",):
                controller.set_sequence_format(wanted)
            return f"{wanted} (demandé)"
        settings = self.project.settings
        self.project.settings.format_auto = False
        return (f"{majority} : format de la majorité des plans "
                f"({settings.width}x{settings.height}). Autre format : assemble format=… "
                "sur une séquence vide, ou set_format.")

    def _other_orientation(self, placed: list[dict]) -> int:
        settings = self.project.settings
        vertical = settings.height > settings.width
        count = 0
        for item in placed:
            clip = next((c for c in self.timeline.clips if c.id == item["clip_id"]), None)
            media = self.project.media.get(clip.media_id) if clip else None
            if (clip is None or media is None or not media.has_video or media.is_image
                    or not media.width or clip.track != self.timeline.video_track_ids[0]):
                continue
            if (media.height > media.width) != vertical and abs(media.height - media.width) > 8:
                count += 1
        return count

    def _apply_changes(self, clip, change: dict) -> None:
        """Réglages d'un clip (dans une transaction)."""

        controller = self.controller
        clip_id = clip.id
        if change.get("source_in") is not None:
            controller.trim_start(clip_id, micro(change["source_in"]))
        if change.get("source_out") is not None:
            controller.trim_end(clip_id, micro(change["source_out"]))
        if "media_id" not in change and (change.get("start") is not None or change.get("track")):
            track = self.track(change["track"], create=True) if change.get("track") else None
            current = self._clip(clip_id)
            start = micro(change["start"]) if change.get("start") is not None \
                else current.timeline_start_us
            controller.move_clips([clip_id], clip_id, start, track)
        if change.get("speed_percent") is not None:
            controller.set_clip_speed(clip_id, float(change["speed_percent"]),
                                      bool(change.get("preserve_pitch", True)),
                                      ripple_following=bool(change.get("ripple", False)))
        if change.get("volume_db") is not None:
            controller.set_clip_volume(clip_id, float(change["volume_db"]))
        if change.get("muted") is not None:
            controller.set_clip_muted(clip_id, bool(change["muted"]))
        transform = {key: float(change[name]) for name, key in (
            ("scale_percent", "scale_percent"), ("position_x", "position_x"),
            ("position_y", "position_y"), ("rotation", "rotation_degrees"),
            ("opacity_percent", "opacity_percent")) if change.get(name) is not None}
        if transform:
            controller.set_clip_transform(clip_id, transform)
        fades = {key: micro(change[name]) for name, key in (
            ("fade_in", "video_fade_in_us"), ("fade_out", "video_fade_out_us"),
            ("audio_fade_in", "audio_fade_in_us"), ("audio_fade_out", "audio_fade_out_us"))
            if change.get(name) is not None}
        if fades:
            controller.set_clip_fades(clip_id, fades)
        if change.get("color"):
            allowed = {"exposure_ev", "contrast_percent", "highlights_percent", "shadows_percent",
                       "whites_percent", "blacks_percent", "saturation_percent",
                       "vibrance_percent", "temperature_percent", "tint_percent", "fade_percent"}
            values = {k: float(v) for k, v in dict(change["color"]).items() if k in allowed}
            if values:
                controller.commit_clip_color(clip_id, values)
        if change.get("fill_frame"):
            controller.fit_clip_to_frame(clip_id, fill=True)
        if change.get("green_screen") is not None:
            controller.enable_chroma_key([clip_id], bool(change["green_screen"]))

    def edit_clips(self, params: dict, reply: Reply) -> None:
        changes = _require(params, "changes")
        with self.transaction(f"Réglage de {len(changes)} clip(s)"):
            for change in changes:
                clip = self._clip(_require(change, "clip_id"))
                self._apply_changes(clip, {k: v for k, v in change.items() if k != "media_id"})
        self._done(reply, f"{len(changes)} clip(s) modifié(s).",
                   duree_montage=seconds(self.timeline.duration_us))

    def split(self, params: dict, reply: Reply) -> None:
        times = params.get("times") or [_require(params, "time")]
        clip_ids = params.get("clip_ids") or None
        with self.transaction(f"Coupe ({len(times)})"):
            for value in sorted((micro(t) for t in times), reverse=True):
                self.controller.split_at(value, clip_ids)
        self._done(reply, f"Coupé à {len(times)} endroit(s).")

    def delete_clips(self, params: dict, reply: Reply) -> None:
        ids = [str(i) for i in _require(params, "clip_ids")]
        for clip_id in ids:
            self._clip(clip_id)
        ripple = bool(params.get("ripple", True))
        if params.get("everywhere"):
            # V0.18.8 : « supprimer ce plan et refermer » sur TOUTES les pistes
            # (musique, sons, titres et sous-titres suivent).
            spans = [(self._clip(i).timeline_start_us, self._clip(i).timeline_end_us) for i in ids]
            before = seconds(self.timeline.duration_us)
            with self.transaction(f"Plan(s) retiré(s) partout ({len(ids)})"):
                self._remove_ranges(spans)
            self._done(reply, f"{len(ids)} plan(s) retiré(s) avec ce qu'il y a au-dessus et "
                       "dessous ; le montage est refermé.", duree_avant=before,
                       duree_montage=seconds(self.timeline.duration_us))
            return
        with self.transaction(f"Suppression de {len(ids)} clip(s)"):
            self.controller.delete_clips(ids, ripple=ripple)
        self._done(reply, f"{len(ids)} clip(s) supprimé(s)" + (" et trous refermés." if ripple else "."),
                   duree_montage=seconds(self.timeline.duration_us))

    def cut_ranges(self, params: dict, reply: Reply) -> None:
        ranges = [(micro(a), micro(b)) for a, b in _require(params, "ranges")]
        if any(b <= a for a, b in ranges):
            raise ToolError("Chaque passage doit être [début, fin] avec fin > début.")
        before = seconds(self.timeline.duration_us)
        with self.transaction(f"Passages retirés ({len(ranges)})"):
            moved = self._remove_ranges(ranges)
        self._done(reply, f"{len(ranges)} passage(s) retiré(s) de toute la timeline.",
                   duree_avant=before, duree_montage=seconds(self.timeline.duration_us),
                   bords_ajustes=moved or None)

    def _remove_ranges(self, ranges: list[tuple[int, int]]) -> list[str] | None:
        """V0.18.8 : chaque bord de passage tout près (moins de 3 images) d'un bord de
        clip est calé dessus : plus de bout de clip minuscule qui fait échouer la
        coupe (« Deux clips se chevauchent »). Erreur restante : clips nommés."""

        from cuvio.core.timecode import frame_duration_us

        settings = self.project.settings
        frame = frame_duration_us(settings.fps_numerator, settings.fps_denominator)
        near = max(self.controller.timeline_engine.MIN_CLIP_DURATION_US, frame * 3)
        edges = sorted({e for c in self.timeline.clips
                        if not self.timeline.track_state(c.track).locked
                        for e in (c.timeline_start_us, c.timeline_end_us)})
        moved = []

        def snap(point: int) -> int:
            close = [e for e in edges if 0 < abs(e - point) <= near]
            if not close:
                return point
            best = min(close, key=lambda e: abs(e - point))
            moved.append(f"{point / 1e6:.2f} s → {best / 1e6:.2f} s")
            return best

        fixed = []
        for start, end in ranges:
            a = round(round(snap(start) / frame) * frame)
            b = round(round(snap(end) / frame) * frame)
            if b > a:
                fixed.append((max(0, a), b))
        if not fixed:
            raise ToolError("Les passages sont plus courts qu'une image.")
        before = self.controller._snapshot()  # noqa: SLF001
        from cuvio.engines.timeline_engine import TimelineError

        try:
            self.controller.timeline_engine.remove_time_ranges(fixed)
        except TimelineError as exc:
            raise ToolError(f"{exc} Coupe ces passages un par un, ou delete_clips "
                            "everywhere=true sur le plan entier.") from exc
        self.controller._follow_edit_with_subtitles(before, "Passages retirés")  # noqa: SLF001
        return moved or None

    # -- effets, textes, sons --------------------------------------------------------

    # Effets « maison » posés par d'autres outils de Cuvio que les recettes.
    SPECIAL_EFFECTS = {
        "zoom_alterne": "Un plan sur deux un peu plus serré (dynamise les coupes)",
        "fond_flou": "Fond flou derrière les plans d'un autre format",
        "ken_burns_photos": "Mouvement lent sur toutes les photos",
    }

    def apply_effect(self, params: dict, reply: Reply) -> None:
        """Un effet, ou plusieurs (``items``) en une seule étape d'annulation."""

        items = params.get("items") or [params]
        labels = []
        with self.transaction(f"Effets ({len(items)})" if len(items) > 1 else "Effet"):
            for item in items:
                labels.append(self._one_effect(item))
        self._done(reply, f"{len(items)} effet(s) posé(s) : " + ", ".join(labels) + ".")

    def _one_effect(self, params: dict) -> str:
        from cuvio.core.effect_recipes import RECIPES

        key = str(_require(params, "effect"))
        clip_ids = [str(i) for i in params.get("clip_ids") or []]
        intensity = str(params.get("intensity") or "normal")
        if intensity not in ("leger", "normal", "fort"):
            raise ToolError("intensity : leger, normal ou fort.")
        controller = self.controller
        if key in self.SPECIAL_EFFECTS:
            if key == "zoom_alterne":
                ids = clip_ids or [c.id for c in self.timeline.sorted_clips()
                                   if self.timeline.is_video_track(c.track)]
                ok = controller.apply_alternating_zoom(ids, intensity=intensity)
            elif key == "fond_flou":
                ok = controller.apply_background_blur(clip_ids or None)
            else:
                ok = controller.apply_ken_burns_to_photos(intensity=intensity)
            if not ok:
                raise ToolError(f"« {key} » n'a rien trouvé à faire ici.")
            return key
        recipe = RECIPES.get(key)
        if recipe is None:
            raise ToolError(f"Effet inconnu : {key} (voir list_effects).")
        scope = "clips"
        if params.get("time") is not None:
            position = micro(params["time"])
            self.window.playback.seek_timeline(position)
            if not clip_ids:
                clip = self._top_video_clip(position)
                if clip is None:
                    raise ToolError(f"{recipe.label} : aucun clip vidéo à {params['time']} s.")
                clip_ids = [clip.id]
            # V0.18.8 : l'effet s'arrête à la fin du clip (avant, il débordait sur
            # le suivant et review_edit criait « même effet deux fois »).
            scope = "tete_clip"
            clip = self._clip(clip_ids[0])
            room = clip.timeline_end_us - position
            if room < 120_000:
                raise ToolError(f"{recipe.label} : moins de 0,12 s avant la fin du clip à "
                                f"{params['time']} s ; pose-le plus tôt ou sur le clip suivant.")
            wanted = micro(params["duration"]) if params.get("duration") else \
                recipe.default_duration_us
            params = {**params, "duration": min(wanted, room) / 1e6}
        elif not clip_ids:
            raise ToolError(f"{recipe.label} : donne clip_ids ou time.")
        ok = controller.apply_effect_recipe(
            key, clip_ids, intensity=intensity,
            duration_us=micro(params["duration"]) if params.get("duration") else None,
            with_sound=bool(params.get("with_sound", True)), scope=scope)
        if not ok:
            raise ToolError(f"{recipe.label} n'a pas pu être posé ici.")
        return recipe.label

    def add_title(self, params: dict, reply: Reply) -> None:
        """Un titre, ou plusieurs (``items``) en une seule étape."""

        items = params.get("items") or [params]
        if params.get("items"):
            # V0.18.8 : le style donné à côté de ``items`` vaut pour chaque titre
            # (Claude avait refait 15 titres blancs fins).
            shared = {k: v for k, v in params.items() if k != "items" and v is not None}
            items = [{**shared, **item} for item in items]
        ids = []
        with self.transaction(f"Titres ({len(items)})" if len(items) > 1
                              else f"Titre « {str(items[0].get('text', ''))[:30]} »"):
            for item in items:
                ids.append(self._one_title(item))
        self._done(reply, f"{len(ids)} titre(s) posé(s).", title_ids=ids,
                   title_id=ids[0] if len(ids) == 1 else None)

    def _one_title(self, params: dict) -> str:
        from cuvio.core.title_presets import builtin_title_presets

        text = str(_require(params, "text"))
        start = micro(params.get("start") or 0)
        duration = micro(params.get("duration") or 3.0)
        style: dict = {}
        preset_id = params.get("preset") or getattr(self, "last_title_preset", None)
        if preset_id:
            preset = next((p for p in builtin_title_presets()
                           if p.id == preset_id or p.name == preset_id), None)
            if preset is None:
                raise ToolError(f"Style de titre inconnu : {preset_id} (voir list_effects).")
            style = preset.normalized_style()
            self.last_title_preset = preset.id
        if params.get("size"):
            style["font_size_px"] = float(params["size"])
        title_id = self.controller.add_title_at(
            text, start, duration_us=duration, style_values=style,
            position_y=float(params.get("position_y") or 0.0),
            position_x=float(params.get("position_x") or 0.0))
        if not title_id:
            raise ToolError(f"Le titre « {text[:30]} » n'a pas pu être posé.")
        self._title_animations(title_id, params)
        if params.get("behind_subject"):
            self.controller.update_title(title_id, {"behind_subject": True})
        return title_id

    def _title_animations(self, title_id: str, params: dict) -> None:
        from cuvio.core.title_animation_catalog import TITLE_ANIMATION_BY_ID

        fps = self.project.settings.fps_numerator / max(1, self.project.settings.fps_denominator)
        for key, category in (("animation_in", "entry"), ("animation_out", "exit"),
                              ("animation_accent", "accent")):
            effect = params.get(key)
            if not effect:
                continue
            definition = TITLE_ANIMATION_BY_ID.get(str(effect))
            if definition is None or definition.category != category:
                raise ToolError(f"Animation inconnue pour {key} : {effect} (voir list_effects).")
            self.controller.set_title_animation(title_id, category, str(effect),
                                                max(1, round(fps * 0.5)))

    def edit_title(self, params: dict, reply: Reply) -> None:
        title_id = str(_require(params, "title_id"))
        index = self.timeline.title_clip_index(title_id)
        if index < 0:
            raise ToolError(f"Titre introuvable : {title_id} (voir get_timeline).")
        title = self.timeline.title_clips[index]
        with self.transaction("Titre modifié"):
            values = {}
            if params.get("text") is not None:
                values["text"] = str(params["text"])
            for name in ("position_x", "position_y", "scale_percent", "opacity_percent"):
                if params.get(name) is not None:
                    values[name] = float(params[name])
            if values:
                self.controller.update_title(title_id, values)
            if params.get("start") is not None:
                self.controller.move_title(title_id, micro(params["start"]), title.track)
            if params.get("duration") is not None:
                self.controller.set_title_duration(title_id, micro(params["duration"]))
            self._title_animations(title_id, params)
        self._done(reply, "Titre modifié.")

    def delete_title(self, params: dict, reply: Reply) -> None:
        title_id = str(_require(params, "title_id"))
        with self.transaction("Titre supprimé"):
            self.controller.delete_title(title_id)
        self._done(reply, "Titre supprimé.")

    def add_transition(self, params: dict, reply: Reply) -> None:
        from cuvio.core.transitions import TRANSITION_KINDS

        kind = str(params.get("kind") or "crossfade")
        if kind not in TRANSITION_KINDS:
            raise ToolError(f"Transition inconnue : {kind} (voir list_effects).")
        times = params.get("times") or [_require(params, "time")]
        duration = micro(params.get("duration") or 0.5)
        notes: list[str] = []
        from cuvio.core.xfade_pro import PARAMETER_KINDS

        options = {}
        for name in PARAMETER_KINDS.get(kind, ()):
            if params.get(name) not in (None, ""):
                options[name] = params[name]
        previous_sound = self.controller.auto_transition_sound
        if params.get("sound") is not None:
            self.controller.auto_transition_sound = bool(params.get("sound"))
        try:
            with self.transaction(f"Transition ({len(times)})") as errors:
                for value in times:
                    tid = self.controller.add_transition(
                        kind, duration, micro(value), recipe_parameters=options or None)
                    if not tid:
                        reason = errors[-1] if errors else "pas de coupe entre deux clips vidéo ici"
                        errors.clear()
                        raise ToolError(f"Transition impossible près de {value} s : {reason}")
                    if self.controller.transition_warning(tid):
                        notes.append(str(value))
        finally:
            self.controller.auto_transition_sound = previous_sound
        text = f"{len(times)} transition(s) posée(s)."
        if previous_sound and params.get("sound") is not False:
            from cuvio.services.transition_sounds import sound_for

            if sound_for(kind) is not None:
                text += " Un son (whoosh…) est posé automatiquement sur la coupe (sound=false pour l'éviter)."
        if notes:
            text += (" Attention : à " + ", ".join(notes) + " s la coupe est dans un même plan, "
                     "les deux côtés se ressemblent et ce fondu / volet sera peu visible ; "
                     "préférez une transition Lumière ou Mouvement rapide (lt_*, mv_*) à cet endroit.")
        self._done(reply, text)

    def _sound_entry(self, sound_id: str):
        library = self.window.sound_widget.library
        entry = next((e for e in library.entries() if e.id == sound_id), None)
        if entry is None:
            raise ToolError(f"Son introuvable : {sound_id} (voir search_sounds).")
        return entry

    def add_sound(self, params: dict, reply: Reply) -> None:
        """Un son / mème, ou plusieurs (``items``) en une seule étape."""

        items = params.get("items") or [params]
        before_ids = {c.id for c in self.timeline.clips}
        names = []
        with self.transaction(f"Sons ({len(items)})" if len(items) > 1 else "Son"):
            for item in items:
                names.append(self._one_sound(item))
        new = [c for c in self.timeline.clips if c.id not in before_ids]
        self._done(reply, f"{len(items)} son(s) posé(s) : " + ", ".join(names) + ".",
                   clips=[{"clip_id": c.id, "piste": self.timeline.track_label(c.track),
                           "debut": seconds(c.timeline_start_us), "fin": seconds(c.timeline_end_us),
                           "media": self.project.media[c.media_id].filename
                           if c.media_id in self.project.media else None}
                          for c in sorted(new, key=lambda c: c.timeline_start_us)])

    def _one_sound(self, params: dict) -> str:
        if params.get("path") and not params.get("sound_id"):
            # V0.18.8 : un fichier (son téléchargé par add_audio, ou du PC).
            from types import SimpleNamespace

            path = Path(str(params["path"]))
            if not path.is_file():
                raise ToolError(f"Fichier introuvable : {path}")
            suffix = path.suffix.lower()
            entry = SimpleNamespace(path=path, title=path.stem,
                                    kind="video" if suffix in (".mp4", ".mov", ".webm", ".mkv")
                                    else "audio")
        else:
            entry = self._sound_entry(str(_require(params, "sound_id")))
        if params.get("time") is None:
            raise ToolError(f"« {entry.title} » : time manquant.")
        position = micro(params["time"])
        effect = params.get("effect")
        before_ids = {c.id for c in self.timeline.clips}
        if effect:
            from cuvio.core.effect_recipes import SOUND_EFFECT_KEYS

            if effect not in SOUND_EFFECT_KEYS:
                raise ToolError("effect : " + ", ".join(SOUND_EFFECT_KEYS))
            self.window.playback.seek_timeline(position)
            self.controller.add_library_sound_with_effect(str(entry.path), str(effect), position)
        else:
            track = self.track(params["track"], video=entry.kind == "video", create=True) \
                if params.get("track") else None
            if not self.controller.add_library_files([str(entry.path)], position, track):
                raise ToolError(f"« {entry.title} » n'a pas pu être posé.")
        new = [c for c in self.timeline.clips if c.id not in before_ids]
        for clip in new:
            if params.get("volume_db") is not None:
                self.controller.set_clip_volume(clip.id, float(params["volume_db"]))
            if params.get("duration") and entry.kind == "video":
                end = clip.source_in_us + micro(params["duration"])
                if end < clip.source_out_us:
                    self.controller.trim_end(clip.id, end)
        return entry.title

    def add_music(self, params: dict, reply: Reply) -> None:
        if params.get("media_id"):
            media = self._media(params["media_id"])
        elif params.get("path") or params.get("sound_id"):
            path = str(params.get("path") or self._sound_entry(str(params["sound_id"])).path)
            if not Path(path).is_file():
                raise ToolError(f"Fichier introuvable : {path}")
            known = {m.id for m in self.project.media.values()}
            self.controller.import_media([path])
            media = next((m for m in self.project.media.values()
                          if m.id not in known or Path(m.source_path) == Path(path)), None)
            if media is None:
                raise ToolError("La musique n'a pas pu être importée.")
        else:
            raise ToolError("Donne media_id, path ou sound_id.")
        segment = {"media_id": media.id, "start": params.get("source_start", 0),
                   "end": params.get("source_end"),
                   "volume_db": params.get("volume_db", -14.0),
                   "audio_fade_in": params.get("fade_in", 1.0),
                   "audio_fade_out": params.get("fade_out", 2.0)}
        track = params.get("track") or "A2"
        answers = []
        self.assemble({"segments": [segment], "track": track, "at": params.get("start", 0)},
                      answers.append)
        answer = answers[0]
        if not answer.get("ok"):
            reply(answer)
            return
        clips = answer["data"]["clips"]
        clip = clips[0] if clips else None
        end = self._video_end_us()
        if clip and params.get("loop", True) and end:
            # V0.18.2 : la musique est répétée (fondu enchaîné) jusqu'à la fin du montage.
            current = self._clip(clip["clip_id"])
            copies = 0
            with self.transaction("Musique répétée"):
                while current.timeline_end_us < end - 500_000 and copies < 40:
                    copy = self.controller.timeline_engine.insert_media(
                        media, timeline_start_us=current.timeline_end_us,
                        ripple_on_collision=False, track=current.track,
                        clip_duration_us=current.source_out_us - current.source_in_us)
                    copy.source_in_us, copy.source_out_us = current.source_in_us, current.source_out_us
                    copy.volume_db = current.volume_db
                    copy.audio_fade_in_us = copy.audio_fade_out_us = 400_000
                    self.controller.timeline_engine.validate()
                    clips.append({"clip_id": copy.id, "piste": self.timeline.track_label(copy.track),
                                  "debut": seconds(copy.timeline_start_us),
                                  "fin": seconds(copy.timeline_end_us), "media": media.filename})
                    current, copies = copy, copies + 1
        clip = clips[-1] if clips else None
        if clip and params.get("fit_to_edit", True):
            current = self._clip(clip["clip_id"])
            if end and current is not None and current.timeline_end_us > end:
                with self.transaction("Musique à la longueur du montage"):
                    self.controller.trim_end(
                        current.id, current.source_in_us + end - current.timeline_start_us)
                    self.controller.set_clip_fades(current.id, {"audio_fade_out_us": 2_000_000})
                clip["fin"] = seconds(end)
        note = ""
        registry = self.window.commands.registry
        duck = registry.get("audio.duck")
        if params.get("duck", True) and duck is not None:
            center = self.window.commands
            reason = center.availability(duck)
            if reason:
                note = f" Musique sous la voix non appliquée : {reason}"
            else:
                QTimer.singleShot(0, lambda: center.trigger("audio.duck"))
                note = " La musique baisse quand ça parle (étape d'annulation à part)."
        self._done(reply, f"Musique « {media.filename} » posée." + note, clips=clips)

    def _top_video_clip(self, position: int):
        timeline = self.timeline
        for track in reversed(timeline.video_track_ids):
            clip = timeline.video_clip_at(position, track)
            if clip is not None:
                return clip
        return None

    def _video_end_us(self) -> int:
        return max((c.timeline_end_us for c in self.timeline.clips
                    if self.timeline.is_video_track(c.track)), default=0)

    def add_marker(self, params: dict, reply: Reply) -> None:
        times = params.get("markers") or [{"time": _require(params, "time"),
                                           "name": params.get("name", "")}]
        with self.transaction(f"Marqueur(s) ({len(times)})"):
            for item in times:
                self.controller.add_marker(micro(item["time"]), str(item.get("name") or ""))
        self._done(reply, f"{len(times)} marqueur(s) posé(s).")

    # -- sous-titres -------------------------------------------------------------------

    def make_subtitles(self, params: dict, reply: Reply) -> None:
        window = self.window
        transcription = window.transcription_controller
        if transcription.is_running:
            raise ToolError("Une transcription est déjà en cours dans Cuvio.")
        if self._busy("analyse"):
            raise ToolError("Une analyse de rushs est en cours : attends sa fin (get_job).")
        language = params.get("language", "fr") or None
        style_id = params.get("style")
        if style_id:
            from cuvio.core.subtitle_styles import SUBTITLE_STYLE_IDS

            if style_id not in SUBTITLE_STYLE_IDS:
                raise ToolError(f"Style de sous-titres inconnu : {style_id} (voir list_effects).")
        job = self.jobs.external("sous_titres", "Sous-titres du montage")
        connections = []
        from cuvio.services import transcription_service

        transcription_service.SENSITIVE_MODE = bool(params.get("sensitive"))

        def disconnect() -> None:
            transcription_service.SENSITIVE_MODE = False
            for signal, slot in connections:
                try:
                    signal.disconnect(slot)
                except (RuntimeError, TypeError):
                    pass

        def progress(percent: int, message: str) -> None:
            job.progress, job.message = int(percent), str(message)

        def completed(_cues) -> None:
            disconnect()
            QTimer.singleShot(0, finish)

        def finish() -> None:
            burn = bool(params.get("burn_in", True))
            values = {}
            if style_id:
                from cuvio.core.subtitle_styles import subtitle_style_definition

                values = subtitle_style_definition(style_id).track_values()
            self.controller.set_subtitle_track_settings(
                {**values, "visible": burn, "burn_in": burn},
                history_label="Claude : sous-titres" + (" incrustés" if burn else " (cachés)"))
            result = {"sous_titres": len(self.project.subtitles),
                      "langue": self.project.subtitle_language or language}
            gaps = self.subtitle_gaps()
            if gaps:
                # V0.18.8 : dire où rien n'a été entendu (plans sombres, voix sous un film).
                result["passages_sans_sous_titres"] = gaps
                result["si_on_y_parle"] = (
                    "relance make_subtitles sensitive=true (voix couverte, loin du micro), ou "
                    "lis get_rush_analysis du rush à ce moment (sa transcription est faite sur "
                    "le rush seul) et écris-les avec edit_subtitles add=[{start, end, text}]")
            self.jobs.finish(job, result=result)

        def failed(message: str) -> None:
            disconnect()
            self.jobs.finish(job, "echec", str(message))

        def cancelled() -> None:
            disconnect()
            self.jobs.finish(job, "annule", "Transcription annulée.")

        for signal, slot in ((transcription.progress, progress),
                             (transcription.completed, completed),
                             (transcription.failed, failed),
                             (transcription.cancelled, cancelled)):
            signal.connect(slot)
            connections.append((signal, slot))
        profile = "fast"
        try:
            profile = window.subtitle_window.transcription_profile()
        except Exception:  # noqa: BLE001
            pass
        window._start_transcription((language, profile, False, False,  # noqa: SLF001
                                     str(params.get("vocabulary") or "")))
        if not transcription.is_running and job.status == "en_cours":
            disconnect()
            self.jobs.finish(job, "echec", "La transcription n'a pas démarré (montage sans son ?).")
        reply({"ok": True, "data": job.to_dict()})

    def subtitle_gaps(self, minimum_s: float = 5.0) -> list[list[float]]:
        """Passages de plus de ``minimum_s`` avec des plans qui ont du son mais aucun
        sous-titre (temps de la timeline)."""

        timeline = self.timeline
        voiced = sorted((c.timeline_start_us, c.timeline_end_us) for c in timeline.clips
                        if c.track == timeline.video_track_ids[0] and not c.muted
                        and self.project.media.get(c.media_id) is not None
                        and self.project.media[c.media_id].has_audio)
        if not voiced or not self.project.subtitles:
            return []
        covered = sorted((c.start_us, c.end_us) for c in self.project.subtitles)
        gaps, cursor = [], voiced[0][0]
        end_all = max(b for _a, b in voiced)
        for a, b in covered + [(end_all, end_all)]:
            if a - cursor >= minimum_s * 1e6:
                gaps.append([round(cursor / 1e6, 1), round(a / 1e6, 1)])
            cursor = max(cursor, b)
        return gaps[:12]

    # -- sélection, tête de lecture, commandes ----------------------------------------

    def select(self, params: dict, reply: Reply) -> None:
        ids = [str(i) for i in params.get("clip_ids") or []]
        for clip_id in ids:
            self._clip(clip_id)
        view = self.window.timeline_panel.view
        view.select_clip_ids(ids)
        try:
            view.selectionChangedByUser.emit(ids)  # type: ignore[attr-defined]
        except AttributeError:
            pass
        if hasattr(self.window, "_selection_changed"):
            self.window._selection_changed(ids)  # noqa: SLF001
        self._done(reply, f"{len(ids)} clip(s) sélectionné(s).")

    def seek(self, params: dict, reply: Reply) -> None:
        position = micro(_require(params, "time") if params.get("time") is not None else 0)
        self.window.playback.seek_timeline(position)
        self._done(reply, f"Tête de lecture à {seconds(position)} s.")

    def run_command(self, params: dict, reply: Reply) -> None:
        registry = self.window.commands.registry
        command_id = str(_require(params, "command_id"))
        command = registry.get(command_id)
        if command is None:
            raise ToolError(f"Commande inconnue : {command_id} (voir list_commands).")
        if command.confirm or command_id in BLOCKED_COMMANDS:
            raise ToolError("Cette commande n'est pas lancée par Claude (utilise save_project, "
                            "export_video, ou demande à l'utilisateur).")
        center = self.window.commands
        reason = center.availability(command)
        if reason:
            raise ToolError(f"Commande indisponible : {reason}")
        # Lancée juste après la réponse : une commande qui ouvre une fenêtre ne
        # bloque pas Claude ; l'utilisateur la voit et la remplit.
        QTimer.singleShot(0, lambda: center.trigger(command_id))
        self._done(reply, f"« {command.current_label()} » lancée. Si une fenêtre s'ouvre, "
                          "l'utilisateur la voit dans Cuvio.")

    def undo(self, params: dict, reply: Reply) -> None:
        steps = max(1, min(20, int(params.get("steps") or 1)))
        labels = []
        for _ in range(steps):
            if not self.controller.history.can_undo:
                break
            labels.append(self.controller.history.undo_label)
            self.controller.undo()
        self._done(reply, f"{len(labels)} étape(s) annulée(s).", annule=labels)

    def redo(self, params: dict, reply: Reply) -> None:
        steps = max(1, min(20, int(params.get("steps") or 1)))
        done = 0
        for _ in range(steps):
            if not self.controller.history.can_redo:
                break
            self.controller.redo()
            done += 1
        self._done(reply, f"{done} étape(s) rétablie(s).")

    # -- enregistrer, exporter (avec confirmation) ----------------------------------

    def save_project(self, params: dict, reply: Reply) -> None:
        controller = self.controller
        current = controller.project_path
        target = Path(params["path"]).expanduser() if params.get("path") else current
        if target is None:
            raise ToolError("Le projet n'a pas encore de fichier : donne path (…/nom.cuvio.json).")
        name = target.name
        if not name.lower().endswith(".cuvio.json"):
            if name.lower().endswith(".cuvio"):
                name += ".json"
            elif name.lower().endswith(".json"):
                name = name[:-5] + ".cuvio.json"
            else:
                name += ".cuvio.json"
            target = target.with_name(name)
        if not target.parent.is_dir():
            raise ToolError(f"Dossier introuvable : {target.parent}")
        same = current is not None and target.resolve() == Path(current).resolve()
        if target.exists() and not same:
            answer = QMessageBox.question(
                self.window, "Claude veut enregistrer",
                f"Claude veut enregistrer le projet par-dessus ce fichier :\n{target}\n\n"
                "L'écraser ?")
            if answer != QMessageBox.StandardButton.Yes:
                reply({"ok": False, "error": "L'utilisateur a refusé d'écraser ce fichier."})
                return
        saved = controller.save_project(target)
        if saved is None:
            raise ToolError("Le projet n'a pas pu être enregistré.")
        self._done(reply, f"Projet enregistré : {saved}", fichier=str(saved))

    def exchange_xml(self, params: dict, reply: Reply) -> None:
        """V0.23 : montage ↔ Premiere Pro / DaVinci Resolve (XML)."""

        action = str(params.get("action") or "export")
        path = str(_require(params, "path"))
        if action == "import":
            if not Path(path).is_file():
                raise ToolError(f"Fichier introuvable : {path}")
            errors: list[str] = []
            self.controller.errorOccurred.connect(errors.append)
            try:
                result = self.controller.import_interchange(
                    path, str(params.get("sequence") or "") or None)
            finally:
                self.controller.errorOccurred.disconnect(errors.append)
            if not result:
                raise ToolError(errors[-1] if errors else "Import impossible.")
            self._refresh()
            self._done(reply, f"Montage importé dans une nouvelle séquence : {result['clips']} "
                       f"plan(s), {result['transitions']} fondu(s).",
                       medias_introuvables=result["missing"] or None,
                       notes=result["notes"] or None)
            return
        target = str(params.get("target") or "premiere")
        if target not in ("premiere", "resolve"):
            raise ToolError("target : premiere ou resolve")
        if not path.lower().endswith(".xml"):
            path += ".xml"
        report = self.controller.export_interchange(path, target)
        if report is None:
            raise ToolError("Export XML impossible.")
        self._done(reply, f"Montage exporté pour {'DaVinci Resolve' if target == 'resolve' else 'Premiere Pro'} : {path}",
                   plans=report.clips, sons=report.audio, fondus=report.transitions,
                   non_exporte=report.skipped or None)

    def export_video(self, params: dict, reply: Reply) -> None:
        from cuvio.engines.export_presets import PRESET_KEYS

        preset = str(params.get("preset") or "project")
        if preset not in PRESET_KEYS:
            raise ToolError("preset : " + ", ".join(PRESET_KEYS))
        if not self.timeline.clips:
            raise ToolError("La timeline est vide.")
        window = self.window
        from cuvio.ui.export_dialog import ExportDialog

        project = self.project
        dialog = ExportDialog(window.controller.export_engine, project, None, window,
                              work_area=project.timeline.work_area, queue=window.export_queue)
        index = dialog.preset_combo.findData(preset)
        if index >= 0:
            dialog.preset_combo.setCurrentIndex(index)
        if params.get("path"):
            dialog.path_edit.setText(str(Path(params["path"]).expanduser()))
        dialog.accepted.connect(window._show_export_queue)  # noqa: SLF001
        link = getattr(window, "claude_link", None)
        allowed = bool(link is not None and link.export_direct)
        direct = params.get("direct", True) is not False and allowed
        if direct:
            # V0.18.8 : Claude lance l'export lui-même (réglage du menu Claude, actif par
            # défaut). Jamais d'écrasement : un fichier existant reçoit un nouveau nom.
            output = Path(dialog.path_edit.text().strip() or "")
            if not output.parent.is_dir():
                raise ToolError(f"Dossier introuvable pour l'export : {output.parent}")
            pending = window.export_queue.pending_outputs() if window.export_queue else set()
            candidate, number = output, 2
            while candidate.exists() or str(candidate).lower() in pending:
                candidate = output.with_name(f"{output.stem} ({number}){output.suffix}")
                number += 1
            dialog.path_edit.setText(str(candidate))
            dialog._start_export()  # noqa: SLF001
            self._export_dialog = dialog
            self._done(reply, "Export lancé (sans fenêtre). Avancement et fin : get_status "
                              "(exports). Ne modifie plus le montage pendant l'export.",
                       fichier=str(candidate),
                       renomme=str(candidate) if candidate != output else None)
            return
        dialog.setWindowTitle("Export demandé par Claude — vérifie puis clique sur Exporter")
        dialog.setModal(False)
        dialog.show()
        dialog.raise_()
        self._export_dialog = dialog
        self._done(reply, "La fenêtre d'export est ouverte dans Cuvio : l'utilisateur vérifie "
                          "et clique sur Exporter" + ("" if allowed else " (export direct "
                          "désactivé dans le menu Claude)") + ". L'avancement est dans "
                          "get_status (exports).",
                   fichier=dialog.path_edit.text())

    # -- couleur, vitesse, son (V0.18.2) ---------------------------------------------

    COLOR_PRESETS = {
        "punchy": {"contrast_percent": 18, "saturation_percent": 118, "vibrance_percent": 15,
                   "blacks_percent": -8},
        "chaud": {"temperature_percent": 18, "saturation_percent": 108, "contrast_percent": 8},
        "froid": {"temperature_percent": -16, "tint_percent": -4, "contrast_percent": 8},
        "cinema": {"contrast_percent": 14, "saturation_percent": 88, "highlights_percent": -18,
                   "shadows_percent": 10, "fade_percent": 8, "temperature_percent": 4},
        "pastel": {"contrast_percent": -10, "saturation_percent": 85, "fade_percent": 14,
                   "highlights_percent": -6},
        "noir_et_blanc": {"saturation_percent": 0, "contrast_percent": 20},
        "neutre": {key: 0.0 for key in ("exposure_ev", "contrast_percent", "highlights_percent",
                                        "shadows_percent", "whites_percent", "blacks_percent",
                                        "vibrance_percent", "temperature_percent", "tint_percent",
                                        "fade_percent")} | {"saturation_percent": 100.0},
    }

    def _video_clip_ids(self, ids) -> list[str]:
        timeline = self.timeline
        if ids in (None, "", "all", ["all"]):
            return [c.id for c in timeline.sorted_clips() if timeline.is_video_track(c.track)
                    and c.media_id in self.project.media
                    and self.project.media[c.media_id].has_video]
        for clip_id in ids:
            self._clip(clip_id)
        return [str(i) for i in ids]

    def color_grade(self, params: dict, reply: Reply) -> None:
        """Couleur : « auto » (chaque plan corrigé d'après ses images, en tâche de
        fond), « harmonize » (plans rapprochés d'une référence), un preset (punchy,
        chaud, cinema…), un LUT, ou des réglages précis. Une étape d'annulation."""

        mode = str(params.get("mode") or "auto")
        ids = self._video_clip_ids(params.get("clip_ids"))
        if not ids:
            raise ToolError("Aucun plan vidéo à corriger.")
        controller = self.controller
        if mode == "auto":
            from cuvio.services.auto_color_service import AutoColorService

            intensity = float(params.get("intensity") or 70)
            service = AutoColorService(controller.export_engine.tools)
            clips = [(cid, self._clip(cid)) for cid in ids]
            targets = [(cid, self.project.media[clip.media_id], clip) for cid, clip in clips]
            then = params.get("then") or {}

            def work(job) -> dict:
                results = {}
                for index, (cid, media, clip) in enumerate(targets):
                    if job.cancel.is_set():
                        break
                    job.message = f"Couleur du plan {index + 1}/{len(targets)}…"
                    try:
                        results[cid] = service.analyze(media, clip).values()
                    except Exception as exc:  # noqa: BLE001 - un plan raté n'arrête pas les autres
                        results[cid] = None
                        job.message = str(exc)
                    job.progress = round((index + 1) / len(targets) * 95)
                done = threading_event()
                outcome: dict = {}

                def apply() -> None:
                    try:
                        with self.quiet_errors(), self.transaction(
                                f"Couleur automatique ({len(results)} plans)"):
                            for cid, values in results.items():
                                if values and self.timeline.clip_index(cid) >= 0:
                                    controller.apply_automatic_color(
                                        cid, values, intensity_percent=intensity)
                            if then:
                                for cid in results:
                                    if self.timeline.clip_index(cid) >= 0:
                                        self._grade_values(cid, then, add=True)
                        outcome["ok"] = sum(1 for v in results.values() if v)
                    except ToolError as exc:
                        outcome["error"] = str(exc)
                    finally:
                        done.set()

                QTimer.singleShot(0, self.window, apply)
                done.wait(60)
                if "error" in outcome:
                    raise RuntimeError(outcome["error"])
                return {"plans_corriges": outcome.get("ok", 0), "plans": len(targets)}

            job = self.jobs.start("couleur", f"Couleur automatique ({len(ids)} plans)", work)
            reply({"ok": True, "data": {**job.to_dict(), "conseil": "get_job pour suivre."}})
            return
        if mode == "harmonize":
            # V0.18.10 : mesures FFmpeg en tâche de fond (194 s de gel chez Clément).
            reference = str(params.get("reference_clip_id") or ids[0])

            def work(job) -> dict:
                job.message = "Mesure des couleurs…"

                def step(index, total) -> None:
                    job.message = f"Couleur du plan {index + 1}/{total}…"
                    job.progress = round(index / max(1, total) * 90)

                measured, error = controller.harmonize_measure(
                    ids, reference, progress=step, cancel=job.cancel)
                if error:
                    raise RuntimeError(error)
                done = threading_event()
                outcome: dict = {}

                def apply() -> None:
                    try:
                        with self.quiet_errors(), self.transaction(
                                f"Couleur harmonize ({len(ids)} plans)"):
                            outcome["ok"] = controller.harmonize_apply(measured)
                    except ToolError as exc:
                        outcome["error"] = str(exc)
                    finally:
                        done.set()

                QTimer.singleShot(0, self.window, apply)
                done.wait(60)
                if "error" in outcome:
                    raise RuntimeError(outcome["error"])
                return {"plans_corriges": outcome.get("ok", 0), "plans": len(ids)}

            job = self.jobs.start("couleur", f"Harmoniser la couleur ({len(ids)} plans)", work)
            reply({"ok": True, "data": {**job.to_dict(), "conseil": "get_job pour suivre."}})
            return
        with self.transaction(f"Couleur {mode} ({len(ids)} plans)"):
            if mode == "lut":
                wanted = str(_require(params, "lut")).casefold()
                luts = controller.available_luts()
                lut = next((l for l in luts if l["name"].casefold() == wanted
                            or Path(l["path"]).stem.casefold() == wanted), None)
                if lut is None:
                    raise ToolError("LUT inconnu. Disponibles : "
                                    + ", ".join(l["name"] for l in luts[:30]))
                for cid in ids:
                    controller.select_clip_lut(cid, lut["path"])
                    if params.get("intensity") is not None:
                        controller.commit_clip_lut_intensity(cid, float(params["intensity"]))
            elif mode in self.COLOR_PRESETS or mode == "values":
                values = self.COLOR_PRESETS.get(mode) or dict(_require(params, "values"))
                for cid in ids:
                    self._grade_values(cid, values, add=mode != "neutre")
            else:
                raise ToolError("mode : auto, harmonize, lut, values, "
                                + ", ".join(self.COLOR_PRESETS))
        self._done(reply, f"Couleur « {mode} » sur {len(ids)} plan(s).")

    def _grade_values(self, clip_id: str, values: dict, *, add: bool) -> None:
        clip = self._clip(clip_id)
        allowed = {"exposure_ev", "contrast_percent", "highlights_percent", "shadows_percent",
                   "whites_percent", "blacks_percent", "saturation_percent", "vibrance_percent",
                   "temperature_percent", "tint_percent", "fade_percent"}
        result = {}
        for key, value in values.items():
            if key not in allowed:
                continue
            if add and key == "saturation_percent":
                result[key] = getattr(clip, key) * float(value) / 100.0
            elif add:
                result[key] = getattr(clip, key) + float(value)
            else:
                result[key] = float(value)
        if result:
            self.controller.commit_clip_color(clip_id, result)

    SPEED_KINDS = {
        "ralenti_dramatique": "Ralenti dramatique autour de time (rampe)",
        "acceleration": "Accélère de plus en plus jusqu'à la fin du plan",
        "deceleration": "Ralentit de plus en plus jusqu'à la fin du plan",
        "arret_sur_image": "Image figée à time pendant duration (s)",
        "rembobinage": "Rembobinage VHS : les secondes avant time repassent à l'envers",
        "inverser": "Plan entier à l'envers",
        "vitesse": "Vitesse fixe du plan (speed_percent)",
    }

    def speed_effect(self, params: dict, reply: Reply) -> None:
        items = params.get("items") or [params]
        done = []
        with self.transaction(f"Vitesse ({len(items)})"):
            for item in items:
                done.append(self._one_speed(item))
        self._done(reply, f"{len(done)} effet(s) de vitesse : " + ", ".join(done) + ".",
                   duree_montage=seconds(self.timeline.duration_us))

    def _one_speed(self, params: dict) -> str:
        kind = str(_require(params, "kind"))
        if kind not in self.SPEED_KINDS:
            raise ToolError("kind : " + ", ".join(self.SPEED_KINDS))
        controller = self.controller
        position = micro(params["time"]) if params.get("time") is not None else None
        clip = None
        if params.get("clip_id"):
            clip = self._clip(params["clip_id"])
        elif position is not None:
            clip = self._top_video_clip(position)
        if clip is None:
            raise ToolError(f"{kind} : donne clip_id ou time sur un plan vidéo.")
        if position is not None:
            self.window.playback.seek_timeline(position)
        if kind in ("ralenti_dramatique", "acceleration", "deceleration"):
            ok = controller.apply_speed_ramp(clip.id, kind, position)
        elif kind == "arret_sur_image":
            ok = controller.create_freeze_frame(
                position if position is not None else clip.timeline_start_us,
                micro(params.get("duration") or 1.0)) is not None
        elif kind == "rembobinage":
            ok = controller.apply_rewind_effect(clip.id, float(params.get("duration") or 2.0))
        elif kind == "inverser":
            ok = controller.reverse_clips([clip.id])
        else:
            controller.set_clip_speed(clip.id, float(_require(params, "speed_percent")),
                                      True, ripple_following=True)
            ok = True
        if not ok:
            raise ToolError(f"{kind} impossible sur ce plan.")
        return kind

    def clean_audio(self, params: dict, reply: Reply) -> None:
        """Voix propre (débruitage, égaliseur, compresseur) sur les plans qui parlent."""

        ids = params.get("clip_ids") or None
        with self.transaction("Voix propre"):
            count = self.controller.apply_clean_voice(ids)
            if not count:
                raise ToolError("Aucun plan avec de la voix à nettoyer.")
        self._done(reply, f"Voix propre sur {count} plan(s).")

    def get_editing_guide(self, params: dict, reply: Reply) -> None:
        from cuvio.claude_connector.guide import editing_guide

        reply({"ok": True, "data": editing_guide(str(params.get("style") or "vlog_fun"),
                                                 self.polish_checklist())})

    def get_manual(self, params: dict, reply: Reply) -> None:
        from cuvio.claude_connector.guide import manual

        reply({"ok": True, "data": manual(params.get("topic"))})

    def ignored_kinds(self) -> set[str]:
        return self.ignored.setdefault(self.project.active_sequence_id, set())

    def review_edit(self, params: dict, reply: Reply) -> None:
        from cuvio.claude_connector.review import KINDS, review

        self.use_sequence(params)
        kinds = self.ignored_kinds()
        for key, add in (("ignore", True), ("unignore", False)):
            values = params.get(key) or []
            values = [values] if isinstance(values, str) else values
            bad = [v for v in values if v not in KINDS]
            if bad:
                raise ToolError(f"{key} : type inconnu {bad} ; types : " + ", ".join(KINDS))
            (kinds.update if add else kinds.difference_update)(values)
        self.reviewed = True
        sequence = self.project.active_sequence_id
        self.review_rounds[sequence] = self.review_rounds.get(sequence, 0) + 1
        data = review(self, str(params.get("style") or "vlog_fun"))
        data["sequence"] = self.project.active_sequence.name
        data["tour"] = self.review_rounds[sequence]
        if self.review_rounds[sequence] >= 3 and data.get("problemes"):
            data["verdict"] = (f"Tour {self.review_rounds[sequence]} : corrige seulement ce qui "
                               "compte vraiment pour la vidéo ; pour le reste, une décision prise "
                               "se garde (ignore=[type]) et tu peux conclure.")
        reply({"ok": True, "data": data})

    # -- catalogue -----------------------------------------------------------------

    def list_effects(self, params: dict, reply: Reply) -> None:
        from cuvio.core.effect_recipes import RECIPES, SOUND_EFFECT_KEYS
        from cuvio.core.subtitle_styles import SUBTITLE_STYLES
        from cuvio.core.title_animation_catalog import TITLE_ANIMATION_BY_ID
        from cuvio.core.title_presets import builtin_title_presets
        from cuvio.core.transitions import TRANSITION_KINDS
        from cuvio.core.clip_effects import EFFECT_CATALOG
        from cuvio.core.layers import BLEND_MODE_KEYS, LAYER_PRESET_KEYS
        from cuvio.core.models.subtitle import SUBTITLE_WORD_EFFECTS
        from cuvio.engines.export_presets import PRESETS

        reply({"ok": True, "data": {
            "effets": [{"id": r.key, "nom": r.label, "famille": r.family,
                        "description": r.description, "duree": seconds(r.default_duration_us),
                        "sur_tout_le_clip": bool(getattr(r, "durable", False) or r.whole_clip)}
                       for r in RECIPES.values()],
            "effets_avec_son": list(SOUND_EFFECT_KEYS),
            # V0.22 : 120 transitions, par famille, avec leur nom
            "transitions": _transition_list(TRANSITION_KINDS),
            "styles_de_titre": [{"id": p.id, "nom": p.name, "categorie": p.category}
                                for p in builtin_title_presets()],
            "animations_de_titre": {
                cat: sorted(k for k, d in TITLE_ANIMATION_BY_ID.items() if d.category == cat)
                for cat in ("entry", "exit", "accent")},
            "styles_de_sous_titres": [{"id": d.style_id, "nom": d.label} for d in SUBTITLE_STYLES],
            "exports": [{"id": p.key, "nom": p.label} for p in PRESETS],
            "effets_speciaux": self.SPECIAL_EFFECTS,
            "couleur": {"modes": ["auto", "harmonize", "lut", "values"],
                        "presets": list(self.COLOR_PRESETS),
                        "luts": [l["name"] for l in self.controller.available_luts()][:60]},
            "vitesse": self.SPEED_KINDS,
            # V0.18.3
            "effets_pile": [{"id": spec.kind, "nom": spec.label, "groupe": spec.group,
                             "description": spec.description,
                             "intensite_defaut": spec.default_amount}
                            for spec in EFFECT_CATALOG.values()],
            "mises_en_page": sorted(LAYER_PRESET_KEYS | {"duo_cote", "duo_haut_bas"}),
            "modes_de_fusion": sorted(BLEND_MODE_KEYS),
            "formats": list(self.controller.SEQUENCE_FORMATS),
            "effets_de_mots_sous_titres": list(SUBTITLE_WORD_EFFECTS),
            "easing": ["douce", "lineaire", "fixe", "accelere", "ralentit",
                       "accelere_ralentit"],
        }})

    # -- analyse des rushs -----------------------------------------------------------

    def analyze_rushes(self, params: dict, reply: Reply) -> None:
        ids = params.get("media_ids") or [m.id for m in self.project.media.values()
                                          if m.has_video or m.has_audio]
        medias = [self._media(i) for i in ids]
        medias = [m for m in medias if not m.is_image]
        if not medias:
            raise ToolError("Aucun rush vidéo ou audio à analyser.")
        transcribe = bool(params.get("transcribe", True))
        language = params.get("language", "fr") or None
        transcription = self.window.transcription_controller
        if transcribe and transcription.is_running:
            raise ToolError("Une transcription tourne déjà dans Cuvio : attends qu'elle finisse.")
        if self._busy("analyse"):
            raise ToolError("Une analyse de rushs est déjà en cours (get_job).")
        # Le modèle Whisper déjà chargé par Cuvio sert aussi ici (un seul en mémoire).
        shared = getattr(transcription, "_service", None)
        ffmpeg = self.controller.export_engine.tools.ffmpeg
        reports = self._reports

        def work(job) -> dict:
            service = None
            total = len(medias) * (2 if transcribe else 1)
            step = 0
            summary = []
            for media in medias:
                if job.cancel.is_set():
                    break
                job.message = f"Images de {media.filename}…"
                report = analysis.visual_report(media, ffmpeg=ffmpeg,
                                                cancel=job.cancel.is_set)
                step += 1
                job.progress = round(step / total * 100)
                if transcribe and media.has_audio:
                    if service is None:
                        from cuvio.services.transcription_service import TranscriptionService

                        service = shared or TranscriptionService()
                        service.lyrics_mode = False
                        service.vocabulary = str(params.get("vocabulary") or "")
                    base = job.progress

                    def progress(percent, message, media=media, base=base):
                        job.message = f"Parole de {media.filename} : {message}"
                        job.progress = min(99, base + round(percent / total))

                    report.speech = analysis.transcribe_media(
                        media, language=language, service=service, progress=progress,
                        cancel=job.cancel)
                    step += 1
                    job.progress = round(step / total * 100)
                elif transcribe:
                    report.speech = {"langue": None, "phrases": []}
                reports[media.id] = report
                summary.append({"media_id": media.id, "nom": media.filename,
                                "duree": round(report.duration_s, 1),
                                "plans": len(report.shots),
                                "phrases": len((report.speech or {}).get("phrases", []))})
            return {"rushs": summary,
                    "suite": "get_rush_analysis(media_id) pour le détail de chaque rush"}

        job = self.jobs.start("analyse", f"Analyse de {len(medias)} rush(s)", work)
        reply({"ok": True, "data": {**job.to_dict(), "conseil": (
            "Long : environ 1 min par 10 min de rush avec la transcription. Appelle get_job "
            "avec wait pour suivre.")}})

    def _busy(self, kind: str) -> bool:
        return any(job.kind == kind and job.status == "en_cours" for job in self.jobs.all())

    def get_job(self, params: dict, reply: Reply) -> None:
        job = self.jobs.get(str(_require(params, "job_id")))
        if job is None:
            raise ToolError("Travail inconnu (Cuvio a peut-être été relancé).")
        if params.get("cancel"):
            job.cancel.set()
            try:
                if job.kind == "sous_titres":
                    self.window.transcription_controller.cancel()
                if job.on_cancel is not None:
                    job.on_cancel()
            except Exception:  # noqa: BLE001
                pass
        wait_ms = int(max(0.0, min(45.0, float(params.get("wait") or 0))) * 1000)
        if job.done.is_set() or wait_ms == 0:
            reply({"ok": True, "data": job.to_dict()})
            return
        timer = QTimer(self.window)
        timer.setInterval(250)
        state = {"left": wait_ms}

        def tick() -> None:
            state["left"] -= 250
            if job.done.is_set() or state["left"] <= 0:
                timer.stop()
                timer.deleteLater()
                reply({"ok": True, "data": job.to_dict()})

        timer.timeout.connect(tick)
        timer.start()

    def _report(self, media) -> analysis.RushReport:
        report = self._reports.get(media.id)
        if report is None:
            report = analysis.RushReport(media.id, media.filename, media.duration_us / 1e6)
            from cuvio.services.music_edit import load_cached_rush

            rush = load_cached_rush(media)
            if rush is not None:
                duration = media.duration_us / 1e6
                report.shots = [[float(a), float(b)] for a, b in rush.segments]
                report.interest = analysis.per_second(rush.interest, rush.fps, duration)
                report.motion = analysis.per_second(rush.motion, rush.fps, duration)
                report.faces = analysis.per_second(rush.faces, rush.fps, duration)
                report.visual_done = True
            report.speech = analysis.cached_speech(media, "fr") or analysis.cached_speech(media, "")
        return report

    def get_rush_analysis(self, params: dict, reply: Reply) -> None:
        media = self._media(_require(params, "media_id"))
        report = self._report(media)
        reply({"ok": True, "data": report.summary(
            params.get("start"), params.get("end"), words=bool(params.get("words")))})

    def get_media_frames(self, params: dict, reply: Reply) -> None:
        import threading

        media = self._media(_require(params, "media_id"))
        if not media.is_online:
            raise ToolError(f"Fichier introuvable : {media.filename}")
        self.viewed.add(media.id)
        duration = media.duration_us / 1e6
        times = [float(t) for t in params.get("times") or []][:24]
        if not times:
            times = analysis.sheet_times(duration, count=int(params.get("count") or 8),
                                         start=params.get("start"), end=params.get("end"))
        times = [min(max(0.0, t), max(0.0, duration - 0.05)) for t in times]
        width = max(120, min(640, int(params.get("width") or 320)))
        ffmpeg = self.controller.export_engine.tools.ffmpeg
        path = media.source_path

        def work() -> None:
            try:
                png = analysis.contact_sheet(ffmpeg, path, times, width=width,
                                             columns=int(params.get("columns") or 4))
            except Exception as exc:  # noqa: BLE001
                reply({"ok": False, "error": f"Images non lues : {exc}"})
                return
            reply({"ok": True, "content": [
                {"type": "text", "text": f"{media.filename} — images à "
                                         + ", ".join(f"{t:.2f}" for t in times) + " s (source)."},
                {"type": "image", "mimeType": "image/png",
                 "data": base64.b64encode(png).decode("ascii")}]})

        threading.Thread(target=work, name="claude-frames", daemon=True).start()


MEDIA_SUFFIXES = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".mts", ".m2ts", ".mxf",
                  ".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wma",
                  ".aif", ".aiff", ".ts", ".mpg", ".mpeg", ".wmv", ".3gp",
                  ".png", ".jpg", ".jpeg", ".webp", ".heic", ".gif"}

# Commandes qui quittent, remplacent le projet ou ouvrent un fichier choisi par
# l'utilisateur : jamais lancées par Claude.
BLOCKED_COMMANDS = {"file.new", "file.open", "file.quit", "file.save", "file.save_as",
                    "file.close", "file.export", "file.import_project"}


def _transition_list(kinds) -> list[dict]:
    from cuvio.core.models.transition import transition_label
    from cuvio.core.transition_library import category_for

    return [{"id": kind, "nom": transition_label(kind), "famille": category_for(kind)}
            for kind in sorted(kinds, key=lambda k: (category_for(k), k))]

