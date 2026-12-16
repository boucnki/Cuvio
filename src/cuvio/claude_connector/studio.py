"""Le reste de Cuvio pour Claude (V0.18.3).

V0.18.2 : Claude avait les zooms tout faits, la couleur, les sons, les titres.
Il lui manquait ce que Clément utilise à la main : la pile d'effets d'un clip
(vignette, grain, lueur, fuite de lumière, looks…) avec intensité animée, les
images-clés de position / taille / rotation (mouvements de caméra sur mesure),
les incrustations (image dans l'image, écran partagé, bordure, coins arrondis,
fusion), le recadrage, le format de la séquence, les coupes J / L, la
correction des sous-titres, les temps de la musique, le montage sur la musique,
« Autre moment de ce rush », et trouver une musique sur le PC.

Chaque outil d'écriture reste une seule étape « Claude : … » (Ctrl+Z).
"""

from __future__ import annotations

import os
import threading
from pathlib import Path

from PySide6.QtCore import QTimer

from cuvio.claude_connector.tools import Reply, micro, seconds

AUDIO_SUFFIXES = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wma",
                  ".aif", ".aiff"}
VIDEO_SUFFIXES = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".mts", ".m2ts", ".ts",
                  ".mpg", ".mpeg", ".wmv", ".3gp", ".mxf"}
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".heic", ".webp", ".bmp", ".tif", ".tiff"}
KIND_SUFFIXES = {"musique": AUDIO_SUFFIXES, "audio": AUDIO_SUFFIXES, "video": VIDEO_SUFFIXES,
                 "image": IMAGE_SUFFIXES, "photo": IMAGE_SUFFIXES}
EASINGS = {"douce": "smooth", "lineaire": "linear", "fixe": "hold", "accelere": "ease_in",
           "ralentit": "ease_out", "accelere_ralentit": "ease_in_out"}


class ClaudeStudio:
    def __init__(self, editor) -> None:
        self.editor = editor
        self.window = editor.window
        editor.handlers.update({
            "clip_effects": self.clip_effects,
            "animate_clip": self.animate_clip,
            "layout_clips": self.layout_clips,
            "set_format": self.set_format,
            "audio_edit": self.audio_edit,
            "edit_subtitles": self.edit_subtitles,
            "music_beats": self.music_beats,
            "music_edit": self.music_edit,
            "swap_moment": self.swap_moment,
            "find_files": self.find_files,
        })

    # -- utilitaires --------------------------------------------------------------------

    @property
    def controller(self):
        return self.window.controller

    @property
    def project(self):
        return self.window.controller.project

    @property
    def engine(self):
        return self.window.controller.timeline_engine

    def _error(self, message: str):
        from cuvio.claude_connector.editing import ToolError

        return ToolError(message)

    def _items(self, params: dict) -> list[dict]:
        items = params.get("items")
        if items:
            return [dict(item) for item in items]
        return [dict(params)]

    def _clips_for(self, item: dict) -> list:
        ids = item.get("clip_ids") or ([item["clip_id"]] if item.get("clip_id") else [])
        if ids:
            return [self.editor._clip(cid) for cid in ids]  # noqa: SLF001
        at = micro(item.get("time"))
        if at is not None:
            clip = self.editor._top_video_clip(int(at))  # noqa: SLF001
            if clip is None:
                raise self._error(f"Aucun clip vidéo à {item['time']} s.")
            return [clip]
        raise self._error("Donne clip_ids, clip_id ou time.")

    def _relative(self, clip, time_s) -> int:
        at = micro(time_s)
        if at is None:
            raise self._error("Chaque image-clé a besoin de time (s, timeline).")
        at = max(clip.timeline_start_us, min(clip.timeline_end_us - 1, int(at)))
        return self.controller._clip_relative_frame_time(clip, at)  # noqa: SLF001

    @staticmethod
    def _easing(value) -> str:
        text = str(value or "douce")
        return EASINGS.get(text, text)

    # -- pile d'effets --------------------------------------------------------------------

    def clip_effects(self, params: dict, reply: Reply) -> None:
        """Effets de la pile du clip (catalogue « effets_pile » de list_effects),
        intensité fixe ou animée (keyframes [[temps, intensité], …])."""

        from cuvio.core.clip_effects import EFFECT_CATALOG

        items = self._items(params)
        done = []
        with self.editor.transaction(f"Effets de clip ({len(items)})"):
            for item in items:
                kind = str(item.get("effect") or "")
                clips = self._clips_for(item)
                for clip in clips:
                    if item.get("remove"):
                        for effect in [e for e in clip.effects if not kind or e.kind == kind]:
                            self.engine.remove_clip_effect(clip.id, effect.id)
                        done.append(f"{kind or 'tous les effets'} retiré(s)")
                        continue
                    if kind not in EFFECT_CATALOG:
                        raise self._error(f"Effet inconnu : {kind} (list_effects › effets_pile).")
                    effect = next((e for e in clip.effects if e.kind == kind), None)
                    if effect is None:
                        effect = self.engine.add_clip_effect(clip.id, kind)
                    if item.get("amount") is not None:
                        self.engine.update_clip_effect(clip.id, effect.id,
                                                       amount=float(item["amount"]))
                    for point in item.get("keyframes") or []:
                        time_s, value = point[0], point[1]
                        easing = self._easing(point[2] if len(point) > 2 else "douce")
                        self.engine.set_property_keyframe(
                            clip.id, effect.property_name, self._relative(clip, time_s),
                            float(value), easing)
                    params_zone = item.get("zone")
                    if params_zone and len(params_zone) == 4:
                        effect.params.update(dict(zip(("x", "y", "w", "h"),
                                                      (float(v) for v in params_zone))))
                    done.append(f"{EFFECT_CATALOG[kind].label} sur {clip.id[:8]}")
        self.editor._done(reply, f"{len(done)} effet(s) réglé(s).", detail=done[:40])  # noqa: SLF001

    # -- images-clés : mouvements sur mesure ------------------------------------------------

    def animate_clip(self, params: dict, reply: Reply) -> None:
        """Images-clés de taille / position / rotation / opacité : poussée lente,
        travelling, glissé d'entrée, zoom sur un détail, inclinaison…"""

        items = self._items(params)
        count = 0
        with self.editor.transaction(f"Animation de {len(items)} clip(s)"):
            for item in items:
                clip = self.editor._clip(item.get("clip_id"))  # noqa: SLF001
                if item.get("clear"):
                    for name in list(clip.property_keyframes):
                        if not name.startswith("effect:"):
                            self.engine.clear_property_keyframes(clip.id, name)
                for key in item.get("keyframes") or []:
                    relative = self._relative(clip, key.get("time"))
                    absolute = clip.timeline_start_us + relative
                    x, y, scale = clip.transform_at(absolute)
                    easing = self._easing(key.get("easing"))
                    self.engine.set_transform_keyframe(
                        clip.id, relative,
                        position_x=float(key.get("x", x)),
                        position_y=float(key.get("y", y)),
                        scale_percent=float(key.get("scale", scale)),
                        interpolation=easing)
                    for name, field in (("rotation", "rotation_degrees"),
                                        ("opacity", "opacity_percent")):
                        if key.get(name) is not None:
                            self.engine.set_property_keyframe(clip.id, field, relative,
                                                              float(key[name]), easing)
                    count += 1
        self.editor._done(reply, f"{count} image(s)-clé(s) posée(s).")  # noqa: SLF001

    # -- incrustations, recadrage, format -------------------------------------------------

    def layout_clips(self, params: dict, reply: Reply) -> None:
        from cuvio.core.layers import BLEND_MODE_KEYS, LAYER_PRESET_KEYS

        items = self._items(params)
        with self.editor.transaction("Mise en page des clips"):
            for item in items:
                clips = self._clips_for(item)
                ids = [c.id for c in clips]
                preset = item.get("preset")
                if preset:
                    if preset not in LAYER_PRESET_KEYS | {"duo_cote", "duo_haut_bas"}:
                        raise self._error(f"preset inconnu : {preset} (list_effects › mises_en_page).")
                    if not self.controller.apply_layer_preset(ids, str(preset)):
                        raise self._error("Mise en page refusée (duo : 2 clips sur 2 pistes "
                                          "qui se chevauchent).")
                layer = {}
                if item.get("blend_mode"):
                    if item["blend_mode"] not in BLEND_MODE_KEYS:
                        raise self._error("blend_mode : " + ", ".join(sorted(BLEND_MODE_KEYS)))
                    layer["blend_mode"] = item["blend_mode"]
                for name, field in (("border", "border_percent"),
                                    ("corner_radius", "corner_radius_percent")):
                    if item.get(name) is not None:
                        layer[field] = float(item[name])
                if item.get("border_color"):
                    layer["border_color"] = str(item["border_color"])
                if layer:
                    self.controller.set_clip_layer(ids, layer)
                crop = item.get("crop")
                if crop or item.get("crop_ratio"):
                    values = {"crop_ratio": str(item.get("crop_ratio") or "free")}
                    for side in ("left", "right", "top", "bottom"):
                        if crop and crop.get(side) is not None:
                            values[f"crop_{side}_percent"] = float(crop[side])
                    for cid in ids:
                        self.controller.set_clip_crop(cid, values)
                if item.get("flip") is not None:
                    for cid in ids:
                        self.controller.set_clip_flips(cid, {"flip_horizontal": bool(item["flip"])})
        self.editor._done(reply, f"Mise en page de {len(items)} groupe(s) de clips.")  # noqa: SLF001

    def set_format(self, params: dict, reply: Reply) -> None:
        wanted = str(params.get("format") or "").replace("x", ":")
        if wanted not in self.controller.SEQUENCE_FORMATS:
            raise self._error("format : " + ", ".join(self.controller.SEQUENCE_FORMATS))
        with self.editor.transaction(f"Format {wanted}"):
            if params.get("reframe", True) is not False:
                framed = self.controller.frame_sequence(wanted, fill=bool(params.get("fill", True)))
            else:
                self.controller.set_sequence_format(wanted)
                framed = 0
        settings = self.project.settings
        self.editor._done(reply, f"Séquence en {wanted} ({settings.width}×{settings.height}), "  # noqa: SLF001
                          f"{framed} clip(s) recadré(s). Plans d'un autre format : "
                          "reframe_subject (suivre la personne) ou apply_effect fond_flou.")

    # -- son : coupes J / L, détacher ---------------------------------------------------------

    def audio_edit(self, params: dict, reply: Reply) -> None:
        items = self._items(params)
        done = []
        with self.editor.transaction("Son des clips") as errors:
            for item in items:
                action = str(item.get("action") or "")
                clip = self.editor._clip(item.get("clip_id"))  # noqa: SLF001
                if action in ("j_cut", "l_cut"):
                    if not self.controller.apply_jl_cut(clip.id, "J" if action == "j_cut" else "L",
                                                        float(item.get("seconds", 0.8))):
                        raise self._error(f"Coupe {action[0].upper()} impossible : "
                                          + (" ; ".join(errors) or "pas assez de son autour"))
                    done.append(f"coupe {action[0].upper()}")
                elif action == "detach":
                    self.controller.detach_audio([clip.id])
                    done.append("son détaché")
                else:
                    raise self._error("action : j_cut, l_cut ou detach.")
        self.editor._done(reply, ", ".join(done) or "rien")  # noqa: SLF001

    # -- sous-titres ------------------------------------------------------------------------

    def edit_subtitles(self, params: dict, reply: Reply) -> None:
        """Corriger le texte, déplacer, supprimer, regrouper (mots par ligne),
        style des mots (couleur d'un mot clé), ou les changer en titres."""

        project = self.project
        by_id = {cue.id: cue for cue in project.subtitles}
        changes = list(params.get("changes") or [])
        deleted = [str(i) for i in params.get("delete") or []]
        with self.editor.transaction("Sous-titres corrigés"):
            for change in changes:
                cue = by_id.get(str(change.get("id")))
                if cue is None:
                    raise self._error(f"Sous-titre introuvable : {change.get('id')} "
                                      "(get_transcript donne les id).")
                values = {}
                if change.get("text") is not None:
                    values["text"] = str(change["text"])
                if change.get("start") is not None:
                    values["start_us"] = int(micro(change["start"]))
                if change.get("end") is not None:
                    values["end_us"] = int(micro(change["end"]))
                if values:
                    self.controller.update_subtitle_cue(cue.id, values)
            if deleted:
                self.controller.delete_subtitle_cues(deleted)
            added = list(params.get("add") or [])
            if added:
                # V0.18.8 : écrire soi-même un sous-titre là où la transcription n'a
                # rien entendu (voix couverte par un film, plan sombre…).
                from cuvio.core.models import SubtitleCue

                cues = [SubtitleCue.from_dict(c.to_dict()) for c in project.subtitles]
                for item in added:
                    start, end = micro(item.get("start")), micro(item.get("end"))
                    text = " ".join(str(item.get("text") or "").split())
                    if start is None or end is None or end <= start or not text:
                        raise self._error("add : [{start, end, text}] avec fin > début.")
                    cues.append(SubtitleCue(start_us=int(start), end_us=int(end), text=text))
                cues.sort(key=lambda c: c.start_us)
                self.controller.set_subtitles(cues, history_label="Sous-titres ajoutés")
            regroup = params.get("regroup")
            if regroup:
                self.controller.regroup_subtitles(int(regroup.get("max_words", 3)),
                                                  int(regroup.get("max_lines", 1)))
            track = {}
            if params.get("style"):
                from cuvio.core.subtitle_styles import SUBTITLE_STYLE_IDS, subtitle_style_definition

                if params["style"] not in SUBTITLE_STYLE_IDS:
                    raise self._error("style inconnu (list_effects › sous_titres).")
                track.update(subtitle_style_definition(params["style"]).track_values())
            if params.get("position_y_percent") is not None:
                track["position_y_percent"] = float(params["position_y_percent"])
            if params.get("word_effect"):
                track["word_effect"] = str(params["word_effect"])
            if params.get("visible") is not None:
                track["visible"] = track["burn_in"] = bool(params["visible"])
            if track:
                self.controller.set_subtitle_track_settings(track)
            if params.get("to_titles"):
                self.controller.convert_subtitles_to_titles()
        self.editor._done(reply, f"{len(changes)} sous-titre(s) modifié(s), "  # noqa: SLF001
                          f"{len(deleted)} supprimé(s), {len(params.get('add') or [])} ajouté(s).")

    # -- musique : temps et montage sur la musique ------------------------------------------

    def _music_media(self, params: dict):
        if params.get("clip_id"):
            clip = self.editor._clip(params["clip_id"])  # noqa: SLF001
            return self.project.media[clip.media_id], clip
        if params.get("media_id"):
            media = self.editor._media(params["media_id"])  # noqa: SLF001
            clip = next((c for c in self.project.timeline.clips if c.media_id == media.id
                         and not self.project.timeline.is_video_track(c.track)), None)
            return media, clip
        timeline = self.project.timeline
        music = [c for c in timeline.clips if not timeline.is_video_track(c.track)
                 and c.duration_us >= 15_000_000]
        if not music:
            raise self._error("Pas de musique dans le montage : donne media_id (list_media).")
        clip = max(music, key=lambda c: c.duration_us)
        return self.project.media[clip.media_id], clip

    def music_beats(self, params: dict, reply: Reply) -> None:
        """Temps forts d'une musique, en temps de la TIMELINE si elle y est posée :
        couper, zoomer, faire apparaître les titres sur ces temps."""

        from cuvio.services.music_edit import analyze_music

        media, clip = self._music_media(params)
        if not media.has_audio:
            raise self._error("Ce média n'a pas de son.")
        start = micro(params.get("start"))
        end = micro(params.get("end"))

        def to_timeline(value_s: float) -> float | None:
            if clip is None:
                return round(value_s, 3)
            source_us = value_s * 1e6
            if not clip.source_in_us <= source_us <= clip.source_out_us:
                return None
            speed = max(0.01, clip.speed_percent / 100)
            return round((clip.timeline_start_us + (source_us - clip.source_in_us) / speed) / 1e6, 3)

        def keep(values) -> list[float]:
            out = []
            for value in values:
                at = to_timeline(float(value))
                if at is None or (start is not None and at * 1e6 < start) \
                        or (end is not None and at * 1e6 > end):
                    continue
                out.append(at)
            return out

        def work(job) -> dict:
            job.message = "Analyse du rythme…"
            music = analyze_music(media.source_path, media.duration_us / 1e6)
            beats = list(music.beats)
            strong = [b for i, b in enumerate(beats) if music.is_downbeat(i)]
            from cuvio.services.music_edit import music_sections

            sections = [[to_timeline(at), name] for at, name in music_sections(music)
                        if to_timeline(at) is not None]
            kept = keep(beats)
            return {
                "repere": "timeline" if clip is not None else "source (musique pas posée)",
                "tempo_bpm": round(60 / max(0.2, (beats[-1] - beats[0]) / max(1, len(beats) - 1)))
                if len(beats) > 1 else None,
                "temps": kept[:400], "premiers_temps_des_mesures": keep(strong)[:150],
                "parties": sections,
                "conseil": "coupe les plans sur les premiers temps, pose zooms et titres sur "
                           "les temps, change de rythme quand la partie change (drop, refrain).",
            }

        job = self.editor.jobs.start("rythme", f"Rythme de {media.filename}", work)
        self.editor.get_job({"job_id": job.id, "wait": 40}, reply)

    def music_edit(self, params: dict, reply: Reply) -> None:
        """Le montage sur la musique de Cuvio : nouvelle séquence, coupes sur les
        temps, meilleurs moments de chaque rush (visages, mouvement, sourires)."""

        from cuvio.infrastructure.ffmpeg_tools import FFmpegTools
        from cuvio.services import music_edit as me

        music = self.editor._media(params.get("music_media_id") or params.get("media_id") or "")  # noqa: SLF001
        if not music.has_audio:
            raise self._error("La musique n'a pas de son.")
        ids = params.get("media_ids")
        rushes = ([self.editor._media(i) for i in ids] if ids else  # noqa: SLF001
                  [m for m in self.project.media.values()
                   if m.id != music.id and (m.has_video or m.is_image) and m.is_online])
        if not rushes:
            raise self._error("Aucun rush (media_ids).")
        pace = str(params.get("pace") or "auto")
        if pace not in me.PACE_LABELS:
            raise self._error("pace : " + ", ".join(me.PACE_LABELS))
        options = {
            "name": str(params.get("name") or "Montage musique"),
            "transitions": str(params.get("transitions") or ""),
            "slow_motion": bool(params.get("slow_motion", False)),
            "opening_title": str(params.get("opening_title") or ""),
            "closing_title": str(params.get("closing_title") or ""),
            "section_markers": True,
            "fill_frame": params.get("fill_frame", True) is not False,
            "ken_burns": True,
        }

        def work(job) -> dict:
            ffmpeg = FFmpegTools.locate().ffmpeg
            job.message = "Rythme de la musique…"
            analysis = me.analyze_music(music.source_path, music.duration_us / 1e6)
            found = []
            for index, media in enumerate(rushes):
                if job.cancel.is_set():
                    raise InterruptedError("Annulé.")
                job.message = f"Rush {index + 1}/{len(rushes)} : {media.filename}"
                job.progress = round(5 + 85 * index / len(rushes))
                if media.is_image:
                    found.append(me.image_rush(media.id, media.filename))
                    continue
                rush = me.load_cached_rush(media)
                if rush is None:
                    rush = me.analyze_rush(media, ffmpeg=ffmpeg, cancel=job.cancel.is_set)
                    me.save_cached_rush(media, rush)
                found.append(rush)
            plan = me.plan_music_edit(analysis, found, pace=pace,
                                      whole_music=bool(params.get("whole_music", False)),
                                      punches=params.get("punches", True) is not False)
            done = threading.Event()
            outcome: dict = {}

            def apply() -> None:
                try:
                    with self.editor.quiet_errors(), self.editor.transaction(
                            "Montage sur la musique") as errors:
                        sequence = self.controller.create_music_edit(music.id, plan, **options)
                        if not sequence:
                            raise self._error(" ; ".join(errors) or "montage impossible")
                    outcome["sequence"] = sequence
                except Exception as exc:  # noqa: BLE001
                    outcome["error"] = str(exc)
                finally:
                    done.set()

            QTimer.singleShot(0, self.window, apply)
            done.wait(60)
            if "error" in outcome:
                raise RuntimeError(outcome["error"])
            return {"sequence_id": outcome.get("sequence"), "resume": plan.summary(),
                    "plans": len(plan.shots), "avertissements": plan.warnings,
                    "suite": "séquence ouverte : habille-la (couleur, titres, effets sur les "
                             "temps : music_beats), puis review_edit."}

        job = self.editor.jobs.start("montage_musique", "Montage sur la musique", work)
        reply({"ok": True, "data": {**job.to_dict(), "conseil": "get_job wait=45 pour suivre."}})

    # -- autre moment ---------------------------------------------------------------------

    def swap_moment(self, params: dict, reply: Reply) -> None:
        items = self._items(params)
        with self.editor.transaction(f"Autre moment ({len(items)} plan(s))"):
            for item in items:
                clip = self.editor._clip(item.get("clip_id"))  # noqa: SLF001
                if not self.controller.swap_clip_moment(clip.id,
                                                        other_rush=bool(item.get("other_rush"))):
                    raise self._error(f"Pas d'autre moment libre pour {clip.id}.")
        self.editor._done(reply, f"{len(items)} plan(s) changé(s) : vérifie avec get_frame.")  # noqa: SLF001

    # -- fichiers du PC -------------------------------------------------------------------

    @staticmethod
    def search_roots() -> list[Path]:
        home = Path.home()
        roots = [home / name for name in ("Music", "Musique", "Downloads", "Téléchargements",
                                          "Videos", "Vidéos", "Pictures", "Images", "Desktop",
                                          "Bureau", "Documents")]
        one = os.environ.get("OneDrive")
        if one:
            roots += [Path(one) / name for name in ("Music", "Musique", "Desktop", "Bureau",
                                                     "Documents", "Pictures", "Images")]
        seen, unique = set(), []
        for root in roots:
            key = str(root).casefold()
            if key not in seen and root.is_dir():
                seen.add(key)
                unique.append(root)
        return unique

    def find_files(self, params: dict, reply: Reply) -> None:
        kind = str(params.get("kind") or "musique")
        suffixes = KIND_SUFFIXES.get(kind)
        if suffixes is None:
            raise self._error("kind : musique, video, image.")
        query = str(params.get("query") or "").casefold()
        folder = params.get("folder")
        roots = [Path(str(folder)).expanduser()] if folder else self.search_roots()
        limit = max(1, min(200, int(params.get("limit") or 60)))
        found = []
        for root in roots:
            if not root.is_dir():
                continue
            base_depth = len(root.parts)
            for directory, subdirs, files in os.walk(root):
                depth = len(Path(directory).parts) - base_depth
                subdirs[:] = [d for d in subdirs if not d.startswith((".", "$"))
                              and d not in ("node_modules", "AppData")] if depth < 4 else []
                for name in files:
                    path = Path(directory) / name
                    if path.suffix.lower() not in suffixes:
                        continue
                    if query and query not in name.casefold() and query not in directory.casefold():
                        continue
                    try:
                        stat = path.stat()
                    except OSError:
                        continue
                    found.append((stat.st_mtime, str(path), stat.st_size))
                if len(found) > 3000:
                    break
        found.sort(reverse=True)
        reply({"ok": True, "data": {
            "dossiers_fouilles": [str(r) for r in roots],
            "fichiers": [{"chemin": p, "mo": round(s / 1e6, 1)} for _m, p, s in found[:limit]],
            "total": len(found),
            "conseil": "import_media puis add_music / assemble. Demande à l'utilisateur s'il "
                       "a une préférence avant de choisir une musique.",
        }})


__all__ = ["ClaudeStudio", "seconds"]
