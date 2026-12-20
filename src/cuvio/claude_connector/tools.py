"""Ce que Claude peut lire dans Cuvio (V0.18.0, lecture seule).

Chaque outil reçoit la fenêtre principale et ses paramètres, et répond par
``reply({"ok": True, "data": …})`` ou ``reply({"ok": False, "error": …})``.
Tout tourne sur le fil de l'interface : on lit le projet tel qu'il est à
l'écran, sans copie.
"""

from __future__ import annotations

import base64
from collections.abc import Callable

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QTimer

from cuvio.claude_connector.mcp_server import TOOLS

Reply = Callable[[dict], None]

FRAME_WAIT_MS = 8_000


def seconds(value_us: int | float | None) -> float | None:
    if value_us is None:
        return None
    return round(float(value_us) / 1_000_000, 3)


def micro(value_s) -> int | None:
    if value_s is None:
        return None
    return max(0, int(round(float(value_s) * 1_000_000)))


def png_bytes(image) -> bytes:
    buffer_bytes = QByteArray()
    buffer = QBuffer(buffer_bytes)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    buffer.close()
    return bytes(buffer_bytes)


def render_frame_at(window, target: int | None, width: int, height: int,
                    done: Callable, *, with_titles: bool = True) -> None:
    """Image du programme à ``target`` (µs, timeline), rendue quand le lecteur l'a
    décodée : ``done(image, None)`` ou ``done(None, message)``."""

    playback = window.playback
    project = window.controller.project

    def send() -> None:
        image = window.monitor.video_canvas.render_program_image(width, height,
                                                                 with_titles=with_titles)
        if image is None or image.isNull():
            done(None, "Le lecteur n'affiche pas encore d'image (timeline vide ou image en "
                       "cours de calcul).")
            return
        done(image, None)

    if target is None or target == int(playback.timeline_position_us):
        send()
        return
    duration = project.timeline.duration_us
    if duration and target > duration:
        done(None, f"Le montage dure {seconds(duration)} s.")
        return
    state = {"done": False}
    timer = QTimer(window)
    timer.setSingleShot(True)

    def busy() -> bool:
        # V0.18.6 : juste après une modification, le lecteur recalcule l'image de
        # l'ANCIENNE position et peut montrer une image d'avant le changement :
        # on attend que plus aucune image fixe ne soit en cours.
        return bool(getattr(playback, "_still_inflight", False)
                    or getattr(playback, "_still_dirty", False))

    def finish(*_args, final: bool = False) -> None:
        if state["done"]:
            return
        if not final and busy():
            return                                   # la bonne image arrive ensuite
        state["done"] = True
        try:
            playback.frameReady.disconnect(on_frame)
        except (RuntimeError, TypeError):
            pass
        timer.stop()
        timer.deleteLater()
        send()

    def on_frame(*_args) -> None:
        # Laisser le lecteur peindre l'image reçue avant de la relire.
        QTimer.singleShot(60, finish)

    playback.frameReady.connect(on_frame)
    timer.timeout.connect(lambda: finish(final=True))
    timer.start(FRAME_WAIT_MS)
    playback.seek_timeline(target)


class ClaudeTools:
    def __init__(self, window) -> None:
        self.window = window
        self.handlers: dict[str, Callable[[dict, Reply], None]] = {
            "get_status": self.get_status,
            "get_timeline": self.get_timeline,
            "list_media": self.list_media,
            "get_transcript": self.get_transcript,
            "get_frame": self.get_frame,
            "list_commands": self.list_commands,
            "search_sounds": self.search_sounds,
        }
        # V0.18.1 : outils de montage et d'analyse des rushs.
        from cuvio.claude_connector.editing import ClaudeEditor

        self.editor = ClaudeEditor(window)
        # V0.18.3 : onglet IA et le reste de Cuvio.
        from cuvio.claude_connector.ai_tools import ClaudeAI
        from cuvio.claude_connector.studio import ClaudeStudio

        self.ai = ClaudeAI(self.editor)
        self.studio = ClaudeStudio(self.editor)
        # V0.18.6 : visuels du web, oreille, cartes, versions, publication.
        from cuvio.claude_connector.ears import ClaudeEars
        from cuvio.claude_connector.finishing import ClaudeFinishing
        from cuvio.claude_connector.web_visuals import ClaudeWeb

        self.web = ClaudeWeb(self.editor)
        self.ears = ClaudeEars(self.editor)
        self.finishing = ClaudeFinishing(self.editor, self.ears)
        # V0.18.8 : sons et musiques d'internet, aperçu en mouvement, réel automatique.
        from cuvio.claude_connector.highlights import ClaudeHighlights
        from cuvio.claude_connector.web_audio import ClaudeWebAudio

        self.web_audio = ClaudeWebAudio(self.editor)
        self.highlights = ClaudeHighlights(self.editor)
        # V0.18.13 : expertise de montage (« comment rendre ça plus dynamique ? »).
        from cuvio.claude_connector.expertise import ClaudeExpert

        self.expert = ClaudeExpert(self.editor)
        # V0.19.0 : multicam.
        from cuvio.claude_connector.multicam_tools import ClaudeMulticam

        self.multicam = ClaudeMulticam(self.editor)
        # V1.12.0 : carte d'ennui et style copié d'une vidéo.
        from cuvio.claude_connector.style_tools import ClaudeStyle

        self.style = ClaudeStyle(self.editor)
        self.handlers.update({name: (lambda params, reply, name=name:
                                     self.editor(name, params, reply))
                              for name in self.editor.handlers})
        self.handlers["search_sounds"] = self.web_audio.wrap_search_sounds(
            self.handlers["search_sounds"])
        self.handlers["__tools__"] = self.list_tools
        missing = {tool["name"] for tool in TOOLS} - set(self.handlers)
        assert not missing, missing

    # -- aiguillage ----------------------------------------------------------------

    def __call__(self, method: str, params: dict, reply: Reply) -> None:
        handler = self.handlers.get(method)
        if handler is None:
            reply({"ok": False, "error": f"Outil inconnu : {method}"})
            return
        handler(params, reply)

    @property
    def controller(self):
        return self.window.controller

    @property
    def project(self):
        return self.window.controller.project

    # -- outils --------------------------------------------------------------------

    def get_status(self, params: dict, reply: Reply) -> None:
        from cuvio import __version__

        project, controller = self.project, self.controller
        settings = project.settings
        timeline = project.timeline
        panel = self.window.timeline_panel
        active = project.active_sequence_id
        fps = settings.fps_numerator / max(1, settings.fps_denominator)
        reply({"ok": True, "data": {
            "cuvio": __version__,
            "projet": project.name,
            "fichier": str(controller.project_path) if controller.project_path else None,
            "modifications_non_enregistrees": bool(controller.dirty),
            "sequences": [{"id": slot.id, "nom": slot.name, "active": slot.id == active}
                          for slot in project.sequences],
            "format": {"largeur": settings.width, "hauteur": settings.height,
                       "images_par_seconde": round(fps, 3)},
            "duree": seconds(timeline.duration_us),
            "tete_de_lecture": seconds(self.window.playback.timeline_position_us),
            "selection": {"clips": list(panel.selected_clip_ids),
                          "titre": panel.selected_title_id},
            "nombre": {"medias": len(project.media), "clips": len(timeline.clips),
                       "titres": len(timeline.title_clips),
                       "sous_titres": len(project.subtitles)},
            "annuler": controller.history.undo_label or None,
            "exports": self._exports(),
            "travaux": [job.to_dict() for job in self.editor.jobs.all()
                        if job.status == "en_cours"],
        }})

    def _exports(self) -> list[dict]:
        queue = getattr(self.window, "export_queue", None)
        if queue is None:
            return []
        items = []
        for job in list(getattr(queue, "jobs", []))[-5:]:
            item = {"fichier": str(job.output), "etat": str(getattr(job, "status", ""))}
            progress = getattr(job, "progress", None)
            if progress is not None:
                item["progression"] = progress
            items.append(item)
        return items

    def list_tools(self, params: dict, reply: Reply) -> None:
        """Le connecteur demande la liste des outils de cette version de Cuvio."""

        from cuvio.claude_connector import mcp_server

        reply({"ok": True, "tools": mcp_server.TOOLS, "instructions": mcp_server.INSTRUCTIONS,
               "version": mcp_server.SERVER_VERSION})

    def get_timeline(self, params: dict, reply: Reply) -> None:
        project = self.project
        timeline = project.timeline
        start, end = micro(params.get("start")), micro(params.get("end"))

        def keep(begin: int, finish: int) -> bool:
            return (start is None or finish > start) and (end is None or begin < end)

        tracks = []
        for track in timeline.display_track_ids:
            state = timeline.track_state(track)
            video = timeline.is_video_track(track)
            tracks.append({
                "piste": timeline.track_label(track), "nom": timeline.track_label(track, long=True),
                "type": "video" if video else "audio",
                **{key: True for key, on in (("verrouillee", state.locked), ("muette", state.muted),
                                             ("solo", state.solo), ("cachee", not state.visible))
                   if on},
            })
        clips = []
        for clip in timeline.sorted_clips():
            if not keep(clip.timeline_start_us, clip.timeline_end_us):
                continue
            media = project.media.get(clip.media_id)
            item = {
                "id": clip.id, "piste": timeline.track_label(clip.track),
                "debut": seconds(clip.timeline_start_us), "fin": seconds(clip.timeline_end_us),
                "media": media.filename if media else None, "media_id": clip.media_id,
                "source": [seconds(clip.source_in_us), seconds(clip.source_out_us)],
            }
            if clip.is_freeze_frame:
                item["arret_sur_image"] = True
            if abs(clip.speed_percent - 100.0) > 0.01:
                item["vitesse_pourcent"] = round(clip.speed_percent, 2)
            if clip.muted:
                item["muet"] = True
            if abs(clip.volume_db) > 0.01:
                item["volume_db"] = round(clip.volume_db, 2)
            for key, value, default in (("echelle_pourcent", clip.scale_percent, 100.0),
                                        ("opacite_pourcent", clip.opacity_percent, 100.0),
                                        ("rotation", clip.rotation_degrees, 0.0)):
                if abs(value - default) > 0.01:
                    item[key] = round(value, 2)
            if clip.position_x or clip.position_y:
                item["position"] = [round(clip.position_x, 2), round(clip.position_y, 2)]
            effects = [effect.kind for effect in clip.effects if effect.enabled]
            if effects:
                item["effets"] = effects
            if clip.applied_recipes:
                item["recettes"] = list(clip.applied_recipes)
            if clip.chroma_enabled:
                item["fond_vert"] = clip.chroma_color
            if clip.blend_mode and clip.blend_mode != "normal":
                item["fusion"] = clip.blend_mode
            if clip.subject_mode:
                item["detourage"] = clip.subject_mode
            if clip.property_keyframes:
                item["images_cles"] = sorted(clip.property_keyframes)
            fades = {key: seconds(value) for key, value in (
                ("fondu_video_entree", clip.video_fade_in_us),
                ("fondu_video_sortie", clip.video_fade_out_us),
                ("fondu_audio_entree", clip.audio_fade_in_us),
                ("fondu_audio_sortie", clip.audio_fade_out_us)) if value}
            item.update(fades)
            clips.append(item)
        titles = [{
            "id": title.id, "texte": title.text, "piste": timeline.track_label(title.track),
            "debut": seconds(title.timeline_start_us),
            "fin": seconds(title.timeline_start_us + title.duration_us),
            **({"derriere_le_sujet": True} if title.behind_subject else {}),
        } for title in timeline.sorted_title_clips()
            if keep(title.timeline_start_us, title.timeline_start_us + title.duration_us)]
        transitions = [{
            "id": item.id, "type": item.kind, "sortant": item.outgoing_clip_id,
            "entrant": item.incoming_clip_id, "duree": seconds(item.duration_us),
        } for item in timeline.transitions]
        markers = [{"temps": seconds(m.time_us), "nom": m.name}
                   for m in sorted(project.markers, key=lambda m: m.time_us)
                   if keep(m.time_us, m.time_us + 1)]
        data = {
            "sequence": project.active_sequence.name,
            "duree": seconds(timeline.duration_us),
            "pistes": tracks, "clips": clips, "titres": titles,
            "transitions": transitions, "marqueurs": markers,
        }
        area = timeline.work_area
        if area:
            data["zone_de_travail"] = [seconds(area[0]), seconds(area[1])]
        if timeline.beat_grid_us:
            data["temps_de_la_musique"] = len(timeline.beat_grid_us)
        if start is not None or end is not None:
            data["intervalle"] = [seconds(start), seconds(end)]
        reply({"ok": True, "data": data})

    def list_media(self, params: dict, reply: Reply) -> None:
        from cuvio.engines.offline_media import offline_media_ids

        project = self.project
        offline = offline_media_ids(project)
        uses: dict[str, int] = {}
        for clip in project.timeline.clips:
            uses[clip.media_id] = uses.get(clip.media_id, 0) + 1
        media = []
        for asset in sorted(project.media.values(), key=lambda a: a.filename.casefold()):
            item = {
                "id": asset.id, "nom": asset.filename, "type": asset.media_kind,
                "duree": seconds(asset.duration_us), "chemin": asset.source_path,
                "utilisations": uses.get(asset.id, 0),
            }
            if asset.has_video and asset.width:
                item["taille"] = f"{asset.width}x{asset.height}"
                item["images_par_seconde"] = round(
                    asset.fps_numerator / max(1, asset.fps_denominator), 3)
            item["son"] = bool(asset.has_audio)
            if asset.id in offline:
                item["hors_ligne"] = True
            media.append(item)
        reply({"ok": True, "data": {"medias": media}})

    def get_transcript(self, params: dict, reply: Reply) -> None:
        project = self.project
        start, end = micro(params.get("start")), micro(params.get("end"))
        with_words = bool(params.get("words"))
        speakers = {speaker.id: speaker.name for speaker in project.speakers}
        cues = []
        for cue in sorted(project.subtitles, key=lambda c: c.start_us):
            if (start is not None and cue.end_us <= start) or (end is not None and cue.start_us >= end):
                continue
            item = {"id": cue.id, "debut": seconds(cue.start_us), "fin": seconds(cue.end_us),
                    "texte": cue.text}
            if cue.speaker:
                item["qui"] = speakers.get(cue.speaker, cue.speaker)
            if with_words and cue.words:
                item["mots"] = [[w.text, seconds(w.start_us), seconds(w.end_us)] for w in cue.words]
            cues.append(item)
        if not project.subtitles:
            reply({"ok": True, "data": {"sous_titres": [], "note": (
                "Pas encore de transcription dans ce projet. Dans Cuvio : "
                "Sous-titres › Transcrire.")}})
            return
        data = {"langue": project.subtitle_language or None, "sous_titres": cues}
        reply({"ok": True, "data": data})

    def get_frame(self, params: dict, reply: Reply) -> None:
        settings = self.project.settings
        width = int(params.get("width") or 960)
        width = max(160, min(1920, width))
        height = max(90, round(width * settings.height / max(1, settings.width)))
        playback = self.window.playback

        def send(image, error) -> None:
            if error:
                reply({"ok": False, "error": error})
                return
            reply({"ok": True, "content": [
                {"type": "text", "text": (
                    f"Image à {seconds(playback.timeline_position_us)} s "
                    f"({width}x{height}).")},
                {"type": "image", "mimeType": "image/png",
                 "data": base64.b64encode(png_bytes(image)).decode("ascii")},
            ]})

        render_frame_at(self.window, micro(params.get("time")), width, height, send)

    def list_commands(self, params: dict, reply: Reply) -> None:
        registry = self.window.commands.registry
        query = str(params.get("query") or "").strip()
        commands = registry.search(query, limit=80) if query else list(registry)
        items = []
        for command in commands:
            item = {"id": command.id, "nom": command.current_label(), "groupe": command.group}
            if command.shortcuts:
                item["raccourci"] = command.shortcuts[0]
            if command.menu:
                item["menu"] = command.menu.replace("/", " › ")
            reason = command.reason()
            if reason:
                item["indisponible"] = reason
            if command.description:
                item["description"] = command.description
            items.append(item)
        reply({"ok": True, "data": {"commandes": items}})

    def search_sounds(self, params: dict, reply: Reply) -> None:
        library = self.window.sound_widget.library
        limit = max(1, min(100, int(params.get("limit") or 25)))
        found = library.search(str(params.get("query") or ""))
        labels = library.categories()
        reply({"ok": True, "data": {"total": len(found), "sons": [{
            "id": entry.id, "titre": entry.title,
            "categorie": labels.get(entry.category, entry.category),
            "duree": seconds(entry.duration_us), "type": entry.kind,
            "origine": "Ma bibliothèque" if entry.source == "perso" else "pack Cuvio",
        } for entry in found[:limit]]}})
