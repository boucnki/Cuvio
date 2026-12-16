"""Finitions et publication par Claude (V0.18.6).

- ``add_card`` : cartes animées (intertitre « Pendant ce temps… », chapitre,
  liste qui apparaît ligne par ligne, compteur de chiffres, citation) sur fond
  flou, coloré ou transparent ;
- ``make_version`` : une autre version du montage (Short 9:16, carré, extrait
  court) dans une nouvelle séquence ;
- ``translate_subtitles`` : sous-titres traduits par Claude lui-même (ou par le
  moteur hors ligne de Cuvio), mêmes temps, nouvelle piste de langue ;
- ``publish_kit`` : titre, description, chapitres, hashtags, crédits et
  miniature, dans un fichier à côté du projet ;
- ``use_style`` : « Mes styles » (lister, appliquer, enregistrer) et le profil
  de montage de l'utilisateur appris sur ses projets récents ;
- ``fix_edit`` : les corrections automatiques de ce que review_edit et
  listen_audio trouvent (trous noirs, bandes noires, volumes, musique sous la
  voix, sous-titres cachés).
"""

from __future__ import annotations

import base64
import json
import statistics
import threading
from collections import Counter
from copy import deepcopy
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QImage, QLinearGradient, QPainter, QPainterPath, QPen

from cuvio.claude_connector.tools import Reply, micro, png_bytes, render_frame_at, seconds
from cuvio.claude_connector.web_visuals import project_credits, safe_name, visuals_folder

CARD_KINDS = ("intertitre", "chapitre", "liste", "compteur", "citation")
BACKGROUNDS = ("flou", "couleur", "sombre", "aucun")
FIX_ACTIONS = ("trous", "bandes_noires", "volumes", "musique_sous_voix", "sous_titres")


def _rgba(color: str, alpha: float = 1.0) -> tuple[float, float, float, float]:
    qc = QColor(str(color or "#ffffff"))
    if not qc.isValid():
        qc = QColor("#ffffff")
    return (qc.redF(), qc.greenF(), qc.blueF(), float(alpha))


class ClaudeFinishing:
    def __init__(self, editor, ears=None) -> None:
        self.editor = editor
        self.window = editor.window
        self.ears = ears
        editor.handlers.update({
            "add_card": self.add_card,
            "make_version": self.make_version,
            "translate_subtitles": self.translate_subtitles,
            "publish_kit": self.publish_kit,
            "use_style": self.use_style,
            "fix_edit": self.fix_edit,
        })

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

    def _folder(self, name: str) -> Path:
        folder = visuals_folder(self.controller.project_path).parent / name
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    # ==================================================================================
    # Cartes animées
    # ==================================================================================

    def _background_png(self, kind: str, color: str, accent: str) -> Path:
        settings = self.project.settings
        width, height = settings.width, settings.height
        image = QImage(width, height, QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        if kind == "couleur":
            gradient = QLinearGradient(QPointF(0, 0), QPointF(width * 0.3, height))
            top = QColor(color or "#14161c")
            gradient.setColorAt(0.0, top.lighter(125))
            gradient.setColorAt(1.0, top.darker(160))
            painter.fillRect(QRectF(0, 0, width, height), gradient)
            if accent:
                painter.fillRect(QRectF(width * 0.08, height * 0.5 + height * 0.11,
                                        width * 0.12, max(4.0, height * 0.008)), QColor(accent))
        else:
            # Voile sombre : image noire opaque posée à 45 % d'opacité (l'opacité du
            # clip est rendue partout ; la transparence d'un PNG ne l'est pas).
            painter.fillRect(QRectF(0, 0, width, height), QColor(0, 0, 0))
        painter.end()
        folder = self._folder("Cartes")
        name = f"carte2-{kind}-{safe_name(color or 'noir').replace(' ', '')}-{width}x{height}.png"
        path = folder / name
        if not path.is_file():
            image.save(str(path), "PNG")
        return path

    def _import_still(self, path: Path):
        project = self.project
        existing = next((m for m in project.media.values()
                         if Path(m.source_path) == path), None)
        if existing is not None:
            return existing
        known = set(project.media)
        self.controller.import_media([str(path)])
        media = next((m for k, m in project.media.items() if k not in known), None)
        if media is None:
            raise self._error("Le fond de la carte n'a pas pu être importé.")
        return media

    def _title_track(self, start: int, end: int, above: int) -> int:
        timeline = self.project.timeline
        order = list(timeline.video_track_ids)    # de bas en haut (ids 0, 1, -1, -2…)
        for track in order[order.index(above) + 1:]:
            clips = any(c.track == track and c.timeline_start_us < end and start < c.timeline_end_us
                        for c in timeline.clips)
            titles = any(t.track == track and t.timeline_start_us < end
                         and start < t.timeline_end_us for t in timeline.title_clips)
            if not clips and not titles:
                return track
        return self.engine.add_video_track()

    def _text(self, text: str, start: int, duration: int, *, size: float, y: float, above: int,
              color: str = "#ffffff", weight: int = 800, font: str = "Oswald",
              animation_in: str = "rise_settle", animation_out: str = "fade_out",
              case: str = "normal", box: str | None = None) -> str:
        from cuvio.core.models.title import TitleStyle

        values = {"font_family": font, "font_size_px": float(size), "font_weight": int(weight),
                  "fill_rgba": _rgba(color), "shadow_rgba": (0.0, 0.0, 0.0, 0.55),
                  "shadow_offset_y_px": size * 0.05, "shadow_blur_px": size * 0.12,
                  "maximum_width_percent": 84.0, "text_case": case}
        if box:
            values.update({"background_rgba": _rgba(box, 0.92),
                           "background_padding_x_px": size * 0.35,
                           "background_padding_y_px": size * 0.15,
                           "background_radius_px": size * 0.18})
        track = self._title_track(start, start + duration, above)
        title = self.engine.insert_title(text=text, timeline_start_us=start, duration_us=duration,
                                         track=track, style=TitleStyle.from_dict(values))
        title.position_y = float(y)
        title.clamp()
        fps = self.project.settings.fps_numerator / max(1, self.project.settings.fps_denominator)
        if animation_in:
            self.controller.set_title_animation(title.id, "entry", animation_in, max(1, round(fps * 0.45)))
        if animation_out:
            self.controller.set_title_animation(title.id, "exit", animation_out, max(1, round(fps * 0.3)))
        return title.id

    def add_card(self, params: dict, reply: Reply) -> None:
        kind = str(params.get("kind") or "intertitre")
        if kind not in CARD_KINDS:
            raise self._error("kind : " + ", ".join(CARD_KINDS))
        start = micro(params.get("time"))
        if start is None:
            raise self._error("time : moment de la timeline (s).")
        lines = [str(line) for line in params.get("lines") or []]
        default = {"intertitre": 2.2, "chapitre": 2.5, "liste": 1.2 + 1.0 * max(1, len(lines)),
                   "compteur": 2.5, "citation": 4.0}[kind]
        duration = micro(params.get("duration") or default)
        settings = self.project.settings
        height = settings.height
        vertical = settings.height > settings.width
        unit = (settings.width if vertical else height) / 1080
        background = str(params.get("background") or ("couleur" if kind in ("chapitre", "citation")
                                                      else "flou"))
        if background not in BACKGROUNDS:
            raise self._error("background : " + ", ".join(BACKGROUNDS))
        color = str(params.get("color") or "#14161c")
        accent = str(params.get("accent") or "#ffcc00")
        text = str(params.get("text") or "")
        if kind in ("intertitre", "chapitre", "citation") and not text:
            raise self._error("text : le texte de la carte.")
        timeline = self.project.timeline
        base = timeline.video_track_ids[0]
        end = start + duration
        made = {"titres": [], "clips": []}
        with self.editor.transaction(f"Carte {kind}"):
            above = base
            if background == "flou":
                under = [c for c in timeline.clips if timeline.is_video_track(c.track)
                         and c.timeline_start_us < end and start < c.timeline_end_us]
                if not under:
                    background = "couleur"
                for clip in under:
                    self._blur_in(clip, start, end)
            if background != "aucun":
                png = self._background_png("couleur" if background == "couleur" else "voile",
                                           color, accent if kind == "chapitre" else "")
                media = self._import_still(png)
                order = list(timeline.video_track_ids)
                used = [order.index(c.track) for c in timeline.clips
                        if timeline.is_video_track(c.track)
                        and c.timeline_start_us < end and start < c.timeline_end_us]
                track = self._title_track(start, end, order[max(used, default=0)])
                clip = self.engine.insert_media(media, timeline_start_us=start,
                                                ripple_on_collision=False, track=track,
                                                clip_duration_us=duration)
                fade = 150_000 if background == "couleur" else 250_000
                clip.video_fade_in_us = clip.video_fade_out_us = fade
                if background != "couleur":
                    clip.opacity_percent = 45.0 if background == "flou" else 60.0
                self.engine.validate()
                made["clips"].append(clip.id)
                above = track
            big = 110 * unit
            if kind == "intertitre":
                made["titres"].append(self._text(text, start, duration, size=big, y=0, above=above,
                                                 color=str(params.get("text_color") or "#ffffff"),
                                                 animation_in=str(params.get("animation_in") or "blur_in")))
                if params.get("subtitle"):
                    made["titres"].append(self._text(str(params["subtitle"]), start + 250_000,
                                                     duration - 250_000, size=big * 0.42,
                                                     y=big * 0.95, above=above, color=accent,
                                                     weight=600, font="Inter",
                                                     animation_in="fade_in"))
            elif kind == "chapitre":
                number = params.get("number")
                label = str(params.get("label") or (f"PARTIE {number}" if number else "CHAPITRE"))
                made["titres"].append(self._text(label, start, duration, size=big * 0.38,
                                                 y=-big * 0.75, above=above, color=accent,
                                                 weight=700, font="Inter", case="upper",
                                                 animation_in="slide_in"))
                made["titres"].append(self._text(text, start + 150_000, duration - 150_000,
                                                 size=big, y=big * 0.1, above=above,
                                                 animation_in="rise_settle"))
                self.controller.add_marker(start, text[:60])
            elif kind == "citation":
                made["titres"].append(self._text(f"« {text} »", start, duration, size=big * 0.62,
                                                 y=-big * 0.2, above=above, weight=500,
                                                 font="Playfair Display",
                                                 animation_in="letter_fade"))
                if params.get("author"):
                    made["titres"].append(self._text(f"— {params['author']}", start + 600_000,
                                                     duration - 600_000, size=big * 0.36,
                                                     y=big * 0.9, above=above, color=accent,
                                                     weight=600, font="Inter",
                                                     animation_in="fade_in"))
            elif kind == "liste":
                if not lines:
                    raise self._error("lines : les lignes de la liste (2 à 6).")
                lines = lines[:6]
                size = big * (0.55 if len(lines) > 3 else 0.65)
                gap = size * 1.45
                top = -gap * (len(lines) - (0 if text else 1)) / 2
                if text:
                    made["titres"].append(self._text(text, start, duration, size=size * 1.25,
                                                     y=top - gap * 0.4, above=above, color=accent,
                                                     animation_in="slide_in"))
                step = (duration - 900_000) / max(1, len(lines))
                for index, line in enumerate(lines):
                    at = int(start + 400_000 + index * step)
                    made["titres"].append(self._text(
                        f"{params.get('bullet') or ''} {line}".strip(), at, end - at, size=size,
                        y=top + gap * (index + (1 if text else 0)), above=above, weight=600,
                        font="Inter", animation_in="slide_in"))
            elif kind == "compteur":
                made["titres"] += self._counter(params, start, duration, big, above, accent)
            sound = params.get("sound_id")
            if sound:
                self.editor._one_sound({"sound_id": sound, "time": start / 1e6})  # noqa: SLF001
        self.editor._done(reply, f"Carte « {kind} » posée de {seconds(start)} à {seconds(end)} s : "  # noqa: SLF001
                          "vérifie avec get_frame.", **made)

    def _blur_in(self, clip, start: int, end: int) -> None:
        """Flou du plan sous la carte : monte en 0,25 s, redescend à la fin."""

        effect = next((e for e in clip.effects if e.kind == "flou"), None)
        if effect is None:
            effect = self.engine.add_clip_effect(clip.id, "flou")
            self.engine.update_clip_effect(clip.id, effect.id, amount=0.0)
        name = effect.property_name
        ramp = 250_000
        for at, value in ((start - ramp, 0.0), (start, 85.0), (end - ramp, 85.0), (end, 0.0)):
            absolute = max(clip.timeline_start_us, min(clip.timeline_end_us - 1, at))
            relative = self.controller._clip_relative_frame_time(clip, absolute)  # noqa: SLF001
            self.engine.set_property_keyframe(clip.id, name, relative, value, "smooth")

    def _counter(self, params, start: int, duration: int, big: float, above: int, accent: str):
        low = float(params.get("from") or 0)
        high = float(params.get("to") if params.get("to") is not None else 100)
        decimals = int(params.get("decimals") or 0)
        prefix, suffix = str(params.get("prefix") or ""), str(params.get("suffix") or "")
        count_time = min(duration * 0.6, 1_600_000)
        steps = 16
        ids = []
        step_us = int(count_time / steps)
        for index in range(steps + 1):
            fraction = index / steps
            eased = 1 - (1 - fraction) ** 3                  # ralentit sur la fin
            value = low + (high - low) * eased
            shown = f"{value:,.{decimals}f}".replace(",", " ")
            at = start + index * step_us
            length = step_us if index < steps else max(step_us, start + duration - at)
            ids.append(self._text(f"{prefix}{shown}{suffix}", at, length, size=big * 1.3, y=0,
                                  above=above, color=str(params.get("text_color") or "#ffffff"),
                                  animation_in="pop" if index == 0 else "",
                                  animation_out="fade_out" if index == steps else ""))
        if params.get("text"):
            ids.append(self._text(str(params["text"]), start + 200_000, duration - 200_000,
                                  size=big * 0.42, y=big * 1.1, above=above, color=accent,
                                  weight=600, font="Inter", animation_in="fade_in"))
        return ids

    # ==================================================================================
    # Versions
    # ==================================================================================

    def make_version(self, params: dict, reply: Reply) -> None:
        from cuvio.claude_connector.review import letterboxed

        wanted = str(params.get("format") or "9:16").replace("x", ":")
        if wanted not in self.controller.SEQUENCE_FORMATS:
            raise self._error("format : " + ", ".join(self.controller.SEQUENCE_FORMATS))
        keep = params.get("keep")
        source = self.editor.find_sequence(params["sequence"]) if params.get("sequence") \
            else self.project.active_sequence
        source_name = source.name
        name = str(params.get("name") or f"{source_name} — {wanted}")
        with self.editor.transaction(f"Version {wanted}"):
            slot_id = self.controller.duplicate_sequence(source.id)
            if not slot_id:
                raise self._error("Séquence non dupliquée.")
            slot = self.project.sequence(slot_id)
            slot.name = name[:80]
            if keep:
                a, b = micro(keep[0]), micro(keep[1])
                total = self.project.timeline.duration_us
                if b <= a:
                    raise self._error("keep : [début, fin] avec fin > début.")
                ranges = [(r0, r1) for r0, r1 in ((b, total), (0, a)) if r1 - r0 > 40_000]
                if ranges:
                    self.controller.remove_spoken_ranges(ranges)
            self.controller.frame_sequence(wanted, fill=True)
            settings = self.project.settings
            if settings.height > settings.width and self.project.subtitles:
                self.controller.set_subtitle_track_settings({"position_y_percent": 64.0})
        settings = self.project.settings
        timeline = self.project.timeline
        bars = [c.id for c in timeline.clips if c.track == timeline.video_track_ids[0]
                and letterboxed(c, self.project.media.get(c.media_id), settings.width,
                                settings.height)]
        advice = ["chaque plan est agrandi au centre : vérifie avec get_frame que les visages "
                  "restent dans l'image, sinon reframe_subject (suit la personne)"]
        if settings.height > settings.width:
            advice += ["titres : un Short se lit en haut et au centre (position_y), pas sur les "
                       "côtés", "sous-titres : edit_subtitles regroup max_words=3 et un style gros "
                       "(hormozi)", "accroche : la meilleure seconde au début (les 2 premières "
                       "secondes décident)"]
        self.editor._done(reply, f"Version « {name} » créée ({settings.width}×{settings.height}, "  # noqa: SLF001
                          f"{seconds(timeline.duration_us)} s) et ouverte. L'original est intact.",
                          copie_de=source_name,
                          sequence_id=self.project.active_sequence_id,
                          bandes_noires=bars or None, a_faire=advice)

    # ==================================================================================
    # Traduction
    # ==================================================================================

    def translate_subtitles(self, params: dict, reply: Reply) -> None:
        from cuvio.core.models import SubtitleCue
        from cuvio.core.subtitle_languages import LANGUAGES
        from cuvio.services.translation_service import spread_words

        target = str(params.get("language") or "").strip().lower()
        codes = {code for code, _name, _native in LANGUAGES}
        if target not in codes:
            raise self._error("language : " + ", ".join(sorted(codes)))
        project = self.project
        cues = sorted(project.subtitles, key=lambda c: c.start_us)
        if not cues:
            raise self._error("Pas de sous-titres à traduire : make_subtitles d'abord.")
        source = str(params.get("source") or project.subtitle_language or "fr").lower()
        if source == target:
            raise self._error("La langue cible est déjà celle des sous-titres.")
        texts = params.get("texts")
        if not texts:
            self._translate_offline(cues, source, target, reply)
            return
        wanted = {str(item.get("id")): str(item.get("text") or "") for item in texts}
        missing = [c.id for c in cues if not wanted.get(c.id, "").strip()]
        if missing and not params.get("partial"):
            raise self._error(f"{len(missing)} sous-titre(s) sans traduction (ids : "
                              + ", ".join(missing[:10]) + "…). Envoie-les tous, ou partial=true "
                              "(ils gardent leur texte d'origine).")
        new = []
        for cue in cues:
            text = wanted.get(cue.id, "").strip() or cue.text
            new.append(SubtitleCue(start_us=cue.start_us, end_us=cue.end_us, text=text,
                                   words=spread_words(text, cue.start_us, cue.end_us, target),
                                   look=deepcopy(cue.look), speaker=cue.speaker))
        with self.editor.transaction(f"Sous-titres traduits ({target})"):
            self.controller.add_translated_subtitles(target, new, source)
        self.editor._done(reply, f"{len(new)} sous-titre(s) en {target} : nouvelle piste de langue "  # noqa: SLF001
                          "affichée (Sous-titres › Langue pour revenir à l'original). Export : "
                          "une langue gravée, les autres en fichiers .srt.")

    def _translate_offline(self, cues, source: str, target: str, reply: Reply) -> None:
        from cuvio.services.translation_service import PHRASES, shared_translation_service

        service = shared_translation_service()
        if not service.available():
            raise self._error("Moteur hors ligne absent : traduis toi-même (texts=[{id, text}], "
                              "get_transcript donne les id).")
        max_lines = self.project.subtitle_track.max_lines

        def work(job) -> dict:
            translated = service.translate_cues(
                cues, source, target, mode=PHRASES, max_lines=max_lines,
                progress=lambda percent, message: setattr(job, "progress", int(percent)) or
                setattr(job, "message", message), cancel_event=job.cancel)
            done = threading.Event()
            outcome = {}

            def apply() -> None:
                try:
                    with self.editor.quiet_errors(), self.editor.transaction(
                            f"Sous-titres traduits ({target})"):
                        self.controller.add_translated_subtitles(target, translated, source)
                except Exception as exc:  # noqa: BLE001
                    outcome["error"] = str(exc)
                finally:
                    done.set()

            QTimer.singleShot(0, self.window, apply)
            done.wait(60)
            if "error" in outcome:
                raise RuntimeError(outcome["error"])
            return {"sous_titres": len(translated), "langue": target,
                    "conseil": "relis avec get_transcript : corrige les noms propres avec "
                               "edit_subtitles."}

        job = self.editor.jobs.start("traduction", f"Traduction en {target}", work)
        self.editor.get_job({"job_id": job.id, "wait": 40}, reply)

    # ==================================================================================
    # Publication
    # ==================================================================================

    def publish_kit(self, params: dict, reply: Reply) -> None:
        from cuvio.services.youtube_chapters import youtube_chapters

        sequence = self.editor.use_sequence(params)
        project = self.project
        chapters_in = params.get("chapters") or []
        skipped = []
        if chapters_in:
            # V0.18.8 : pas de chapitre en double (même nom, ou un marqueur à moins d'1 s).
            with self.editor.transaction(f"Chapitres ({len(chapters_in)})"):
                for item in chapters_in:
                    at = micro(item[0] if isinstance(item, (list, tuple)) else item.get("time"))
                    name = str(item[1] if isinstance(item, (list, tuple)) else item.get("name", ""))
                    if at is None:
                        continue
                    twin = next((m for m in project.markers if abs(m.time_us - at) < 1_000_000
                                 or (name and str(getattr(m, "name", "")).strip().casefold()
                                     == name.strip().casefold())), None)
                    if twin is not None:
                        skipped.append(f"{name or at / 1e6} (déjà là à "
                                       f"{twin.time_us / 1e6:.1f} s)")
                        continue
                    self.controller.add_marker(at, name[:60])
        chapters = youtube_chapters(project)
        credits = project_credits(project)
        timeline = project.timeline
        music = sorted({project.media[c.media_id].filename for c in timeline.clips
                        if c.media_id in project.media and not project.media[c.media_id].has_video
                        and c.duration_us >= 15_000_000})
        title = str(params.get("title") or project.name)
        lines = [title, "", str(params.get("description") or "").strip(), ""]
        if chapters.lines:
            lines += ["Chapitres :", chapters.text, ""]
        tags = [t if str(t).startswith("#") else f"#{t}" for t in params.get("hashtags") or []]
        if tags:
            lines += [" ".join(str(t).replace(" ", "") for t in tags), ""]
        if credits or music:
            lines.append("Crédits :")
            lines += [f"- {line}" for line in credits]
            lines += [f"- Musique : {name} (vérifie que sa licence permet la publication)"
                      for name in music]
        folder = self._folder("Publication")
        base = safe_name(title) or "video"
        text_path = folder / f"{base} - publication.txt"
        text_path.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")
        data = {"sequence": sequence.name if sequence else None,
                "fichier": str(text_path), "chapitres": chapters.lines,
                "chapitres_deja_la": skipped or None,
                "avertissements_chapitres": chapters.warnings or None,
                "credits": credits or None, "musiques_a_verifier": music or None,
                "conseil": "Donne le titre et la description à l'utilisateur dans ta réponse ; "
                           "titre < 70 caractères, les 2 premières lignes de la description "
                           "sont celles qu'on voit."}
        thumb = params.get("thumbnail")
        if not thumb:
            reply({"ok": True, "data": data})
            return
        self._thumbnail(dict(thumb), folder / f"{base} - miniature.png", data, reply)

    def _thumbnail(self, options: dict, path: Path, data: dict, reply: Reply) -> None:
        settings = self.project.settings
        vertical = settings.height > settings.width
        width, height = (1080, 1920) if vertical else (1280, 720)
        target = micro(options.get("time"))
        if target is None:
            raise self._error("thumbnail.time : l'image du montage à prendre (s).")

        def finish(image, error) -> None:
            try:
                if error:
                    reply({"ok": False, "error": f"Miniature : {error}"})
                    return
                image = image.convertToFormat(QImage.Format.Format_RGB32)
                if options.get("boost", True) is not False:
                    image = _boost(image)
                _draw_thumbnail_text(image, str(options.get("text") or ""),
                                     color=str(options.get("text_color") or "#ffd400"),
                                     where=str(options.get("position") or "bas"),
                                     box=options.get("box_color"))
                image.save(str(path), "PNG")
                data["miniature"] = str(path)
                reply({"ok": True, "content": [
                    {"type": "text", "text": json.dumps(data, ensure_ascii=False)},
                    {"type": "image", "mimeType": "image/png",
                     "data": base64.b64encode(png_bytes(image.scaledToWidth(
                         640 if not vertical else 405,
                         Qt.TransformationMode.SmoothTransformation))).decode("ascii")}]})
            except Exception as exc:  # noqa: BLE001
                reply({"ok": False, "error": f"Miniature non créée : {exc}"})

        render_frame_at(self.window, target, width, height, finish, with_titles=False)

    # ==================================================================================
    # Mes styles et profil de montage
    # ==================================================================================

    def use_style(self, params: dict, reply: Reply) -> None:
        from cuvio.services import my_styles, user_styles

        action = str(params.get("action") or "list")
        name = str(params.get("name") or "").strip()
        if action == "list":
            reply({"ok": True, "data": {
                "mes_styles": [{"nom": b.get("name"), "contient": my_styles.bundle_summary(b)}
                               for b in my_styles.load_bundles()],
                "styles_de_sous_titres": [s.get("name") for s in user_styles.load_user_styles()],
                "conseil": "apply name=… pour habiller comme l'utilisateur ; learn pour son "
                           "profil de montage (rythme, effets, sous-titres de ses projets)."}})
            return
        if action == "learn":
            self._learn(reply)
            return
        if not name:
            raise self._error("name : nom du style.")
        if action == "save":
            bundle = self.controller.capture_style_bundle(name, title_id=params.get("title_id"),
                                                          clip_id=params.get("clip_id"))
            my_styles.save_bundle(bundle)
            reply({"ok": True, "data": {"message": f"Style « {name} » enregistré : "
                                        + my_styles.bundle_summary(bundle)}})
            return
        if action != "apply":
            raise self._error("action : list, apply, save, learn.")
        bundle = my_styles.bundle(name)
        with self.editor.transaction(f"Style « {name} »"):
            if bundle is not None:
                touched = self.controller.apply_style_bundle(
                    bundle, title_ids=params.get("title_ids"), clip_ids=params.get("clip_ids"))
            else:
                look = user_styles.user_style(name)
                if look is None:
                    raise self._error(f"Style inconnu : {name} (action=list).")
                self.controller.set_subtitle_track_settings(dict(look))
                touched = {"subtitles": 1}
        self.editor._done(reply, f"Style « {name} » appliqué : "  # noqa: SLF001
                          + ", ".join(f"{k} {v}" for k, v in touched.items() if v))

    def _learn(self, reply: Reply) -> None:
        from cuvio.services.project_manager import ProjectManager
        from cuvio.services.recent_projects import recent_projects

        paths = [p for p in recent_projects()][:10]
        current_path = self.controller.project_path

        def work(job) -> dict:
            manager = ProjectManager()
            profiles = []
            for index, path in enumerate(paths):
                if job.cancel.is_set():
                    break
                job.message = f"Projet {index + 1}/{len(paths)} : {Path(path).name}"
                try:
                    project = manager.load(path)
                except Exception:  # noqa: BLE001
                    continue
                profile = project_profile(project)
                if profile:
                    profile["projet"] = Path(path).stem
                    profiles.append(profile)
            if not profiles:
                return {"note": "Aucun projet récent lisible : demande à l'utilisateur comment "
                                "il aime monter (rythme, effets, sous-titres)."}
            return summarize_profiles(profiles, current=str(current_path or ""))

        job = self.editor.jobs.start("profil", "Profil de montage", work)
        self.editor.get_job({"job_id": job.id, "wait": 40}, reply)

    # ==================================================================================
    # Corrections automatiques
    # ==================================================================================

    def fix_edit(self, params: dict, reply: Reply) -> None:
        from cuvio.claude_connector.review import letterboxed

        actions = [str(a) for a in params.get("actions") or FIX_ACTIONS]
        unknown = [a for a in actions if a not in FIX_ACTIONS]
        if unknown:
            raise self._error("actions : " + ", ".join(FIX_ACTIONS))
        project = self.project
        timeline = project.timeline
        settings = project.settings
        done, skipped = [], []
        duck_later = False
        with self.editor.transaction("Corrections automatiques"):
            if "trous" in actions:
                gaps = black_gaps(timeline)
                if gaps:
                    # Les bords des trous sont déjà ceux des clips : pas d'arrondi à
                    # l'image (remove_spoken_ranges arrondit et refusait le collage).
                    before = self.controller._snapshot()  # noqa: SLF001
                    self.engine.remove_time_ranges(gaps)
                    self.controller._follow_edit_with_subtitles(before, "Trous refermés")  # noqa: SLF001
                    done.append(f"{len(gaps)} trou(s) noir(s) refermé(s) "
                                f"({sum(b - a for a, b in gaps) / 1e6:.1f} s)")
            if "bandes_noires" in actions:
                base = timeline.video_track_ids[0]
                bars = [c.id for c in timeline.clips if c.track == base and letterboxed(
                    c, project.media.get(c.media_id), settings.width, settings.height)]
                if bars:
                    if str(params.get("bars") or "remplir") == "fond_flou":
                        self.controller.apply_background_blur(bars)
                    else:
                        for clip_id in bars:
                            self.controller.fit_clip_to_frame(clip_id, fill=True)
                    done.append(f"bandes noires retirées sur {len(bars)} plan(s)")
            if "sous_titres" in actions and project.subtitles and not project.subtitle_track.burn_in:
                self.controller.set_subtitle_track_settings({"visible": True, "burn_in": True})
                done.append("sous-titres affichés")
            if "volumes" in actions:
                measured = getattr(self.ears, "last", None)
                if not measured or measured.get("etat") != timeline.duration_us:
                    skipped.append("volumes : lance listen_audio d'abord (mesure à jour)")
                else:
                    done += self._fix_volumes(measured)
                    self.ears.last = None
            if "musique_sous_voix" in actions:
                music = [c for c in timeline.clips if not timeline.is_video_track(c.track)
                         and c.duration_us >= 15_000_000]
                if music and not any(c.ducked_under_voice for c in music):
                    duck_later = True
        if duck_later:
            registry = self.window.commands.registry
            command = registry.get("audio.duck")
            reason = self.window.commands.availability(command) if command else "commande absente"
            if reason:
                skipped.append(f"musique sous la voix : {reason}")
            else:
                QTimer.singleShot(0, lambda: self.window.commands.trigger("audio.duck"))
                done.append("musique baissée sous la voix (étape d'annulation à part)")
        self.editor._done(reply, ("Corrigé : " + " ; ".join(done)) if done else  # noqa: SLF001
                          "Rien à corriger automatiquement.", pas_fait=skipped or None,
                          suite="relance review_edit (et listen_audio si tu as touché au son)")

    def _fix_volumes(self, measured: dict) -> list[str]:
        from cuvio.claude_connector.ears import MUSIC_ALONE_DB, MUSIC_GAP_DB, VOICE_TARGET_DB
        from cuvio.core.audio import clamp_volume_db

        from cuvio.core.audio import MAX_VOLUME_DB
        from cuvio.core.audio_enhancement import normalized_voice_settings

        done = []
        changed = 0
        boosted, stuck = [], []
        for clip_id, level in (measured.get("voix") or {}).items():
            clip = self._clip_or_none(clip_id)
            if clip is None or level is None:
                continue
            delta = max(-12.0, min(24.0, VOICE_TARGET_DB - float(level)))
            if abs(delta) < 1.5:
                continue
            wanted = clip.volume_db + delta
            volume = clamp_volume_db(wanted)
            self.controller.set_clip_volume(clip.id, volume)
            changed += 1
            extra = round(wanted - volume, 1)
            if extra > 0.5:
                # V0.18.8 : le volume d'un clip s'arrête à +6 dB ; le reste passe par le
                # gain de la voix (jusqu'à +24 dB, avec limiteur : pas de saturation).
                settings = normalized_voice_settings(clip.voice_settings)
                if not clip.voice_enhancement_enabled:
                    settings.update({k: False for k in ("denoise", "hum", "eq", "expander",
                                                       "compressor", "deesser")})
                before_gain = float(settings.get("gain_db") or 0.0)
                settings["gain_db"] = round(min(24.0, before_gain + extra), 1)
                clip.voice_settings = settings
                clip.voice_enhancement_enabled = True
                added = settings["gain_db"] - before_gain
                boosted.append(f"{clip.id[:8]} +{MAX_VOLUME_DB:.0f} dB clip et "
                               f"+{added:.1f} dB de gain de voix")
                if extra - added > 1.0:
                    stuck.append(f"{clip.id[:8]} (il manque {extra - added:.0f} dB)")
        if changed:
            done.append(f"voix égalisée sur {changed} plan(s) (visé {VOICE_TARGET_DB:.0f} dBFS)")
        if boosted:
            done.append("au-delà de la limite de +6 dB du clip : " + ", ".join(boosted))
        if stuck:
            done.append("limite atteinte malgré tout, voix trop faible : " + ", ".join(stuck)
                        + " → voix off, sous-titres ou autre prise")
        voice = measured.get("voix_moyenne")
        moved = 0
        for clip_id, level in (measured.get("musique") or {}).items():
            clip = self._clip_or_none(clip_id)
            if clip is None or level is None:
                continue
            ducked = bool(clip.ducked_under_voice)
            if voice is not None and not ducked:
                wanted = VOICE_TARGET_DB - MUSIC_GAP_DB        # la musique reste sous la voix
            else:
                wanted = MUSIC_ALONE_DB                        # baissée sous la voix : niveau plein
            delta = max(-18.0, min(10.0, wanted - float(level)))
            if abs(delta) < 1.5:
                continue
            new = clamp_volume_db(clip.volume_db + delta)
            for key in clip.keyframes_for("volume_db"):
                key.value = clamp_volume_db(float(key.value) + delta)
            self.controller.set_clip_volume(clip.id, new)
            moved += 1
        if moved:
            done.append(f"musique réglée sur {moved} clip(s)")
        return done or ["volumes déjà corrects"]

    def _clip_or_none(self, clip_id: str):
        index = self.project.timeline.clip_index(str(clip_id))
        return self.project.timeline.clips[index] if index >= 0 else None


# -- utilitaires sans Qt ---------------------------------------------------------------------


def black_gaps(timeline, minimum_us: int = 80_000) -> list[tuple[int, int]]:
    """Passages où rien ne couvre l'image (aucun clip vidéo sur aucune piste)."""

    spans = sorted((c.timeline_start_us, c.timeline_end_us) for c in timeline.clips
                   if timeline.is_video_track(c.track))
    gaps, cursor = [], 0
    for start, end in spans:
        if start - cursor >= minimum_us:
            gaps.append((cursor, start))
        cursor = max(cursor, end)
    return gaps


def project_profile(project) -> dict | None:
    timeline = project.timeline
    media = project.media
    base = timeline.video_track_ids[0] if timeline.video_track_ids else None
    main = [c for c in timeline.clips if c.track == base and c.media_id in media]
    duration = timeline.duration_us / 1e6
    if len(main) < 2 or duration < 8:
        return None
    minutes = max(0.25, duration / 60)
    audio = [c for c in timeline.clips if not timeline.is_video_track(c.track)]
    track = project.subtitle_track
    settings = project.settings
    return {
        "duree_s": round(duration), "format": f"{settings.width}x{settings.height}",
        "plan_moyen_s": round(statistics.mean(c.duration_us / 1e6 for c in main), 2),
        "coupes_par_minute": round(len(main) / minutes, 1),
        "effets": Counter(r for c in timeline.clips for r in c.applied_recipes),
        "effets_pile": Counter(e.kind for c in timeline.clips for e in c.effects),
        "transitions": Counter(t.kind for t in timeline.transitions),
        "titres_par_minute": round(len(timeline.title_clips) / minutes, 1),
        "polices": Counter(t.style.font_family for t in timeline.title_clips),
        "sons_par_minute": round(len([c for c in audio if c.duration_us < 15_000_000]) / minutes, 1),
        "musique": any(c.duration_us >= 15_000_000 for c in audio),
        "sous_titres": ({"style": track.style_id, "mots": track.max_words,
                         "effet": track.word_effect, "position": track.position_y_percent}
                        if project.subtitles else None),
        "vitesse": sum(1 for c in main if abs(c.speed_percent - 100) > 1),
        "couleur": round(statistics.mean(float(c.exposure_ev) for c in main), 2),
        "luts": Counter(Path(c.lut_path).stem for c in main if c.lut_path),
    }


def summarize_profiles(profiles: list[dict], *, current: str = "") -> dict:
    def total(key):
        counter = Counter()
        for p in profiles:
            counter.update(p[key])
        return [k for k, _ in counter.most_common(8)]

    subs = Counter(json.dumps(p["sous_titres"], sort_keys=True) for p in profiles if p["sous_titres"])
    return {
        "projets_lus": [p["projet"] for p in profiles],
        "profil": {
            "plan_moyen_s": round(statistics.median(p["plan_moyen_s"] for p in profiles), 2),
            "coupes_par_minute": round(statistics.median(p["coupes_par_minute"] for p in profiles), 1),
            "titres_par_minute": round(statistics.median(p["titres_par_minute"] for p in profiles), 1),
            "sons_par_minute": round(statistics.median(p["sons_par_minute"] for p in profiles), 1),
            "musique": f"{sum(p['musique'] for p in profiles)}/{len(profiles)} projets",
            "effets_preferes": total("effets"), "effets_de_pile_preferes": total("effets_pile"),
            "transitions_preferees": total("transitions"), "polices": total("polices"),
            "luts": total("luts"),
            "sous_titres_habituels": json.loads(subs.most_common(1)[0][0]) if subs else None,
            "exposition_moyenne_ev": round(statistics.mean(p["couleur"] for p in profiles), 2),
            "formats": Counter(p["format"] for p in profiles).most_common(3),
        },
        "detail": [{k: (dict(v.most_common(5)) if isinstance(v, Counter) else v)
                    for k, v in p.items()} for p in profiles],
        "conseil": "Monte dans CE style (rythme, effets, sous-titres) sauf si l'utilisateur "
                   "demande autre chose ; varie quand même les effets.",
    }


def _boost(image: QImage) -> QImage:
    """Miniature : un peu plus de contraste et de couleur (ça se voit en petit)."""

    import numpy as np

    width, height = image.width(), image.height()
    ptr = image.constBits()
    array = np.frombuffer(ptr, np.uint8, count=image.sizeInBytes()).reshape(
        height, image.bytesPerLine() // 4, 4)[:, :width, :3].astype(np.float32) / 255.0
    gray = array.mean(axis=2, keepdims=True)
    array = gray + (array - gray) * 1.25
    array = (array - 0.5) * 1.12 + 0.5
    out = (np.clip(array, 0, 1) * 255).astype(np.uint8)
    rgba = np.concatenate([out, np.full((height, width, 1), 255, np.uint8)], axis=2)
    result = QImage(rgba.tobytes(), width, height, width * 4, QImage.Format.Format_RGB32)
    return result.copy()


def _draw_thumbnail_text(image: QImage, text: str, *, color: str, where: str, box) -> None:
    text = " ".join(text.split())
    if not text:
        return
    width, height = image.width(), image.height()
    words = text.upper().split()
    # Deux lignes au plus, équilibrées.
    if len(words) > 2:
        best = min(range(1, len(words)), key=lambda i: abs(len(" ".join(words[:i]))
                                                          - len(" ".join(words[i:]))))
        lines = [" ".join(words[:best]), " ".join(words[best:])]
    else:
        lines = [" ".join(words)]
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    font = QFont("Oswald")
    font.setWeight(QFont.Weight.Black)
    size = height * (0.17 if len(lines) == 1 else 0.14) if width > height else width * 0.13
    font.setPixelSize(int(size))
    from PySide6.QtGui import QFontMetricsF

    while True:
        metrics = QFontMetricsF(font)
        widest = max(metrics.horizontalAdvance(line) for line in lines)
        if widest <= width * 0.9 or font.pixelSize() < 30:
            break
        font.setPixelSize(int(font.pixelSize() * 0.92))
    metrics = QFontMetricsF(font)
    line_height = metrics.height() * 0.95
    block = line_height * len(lines)
    if where == "haut":
        top = height * 0.06
    elif where == "centre":
        top = (height - block) / 2
    else:
        top = height - block - height * 0.07
    for index, line in enumerate(lines):
        advance = metrics.horizontalAdvance(line)
        x = (width - advance) / 2
        y = top + metrics.ascent() + index * line_height
        if box:
            pad = font.pixelSize() * 0.18
            painter.fillRect(QRectF(x - pad, y - metrics.ascent() - pad * 0.4, advance + 2 * pad,
                                    metrics.height() + pad * 0.6), QColor(str(box)))
        path = QPainterPath()
        path.addText(QPointF(x, y), font, line)
        painter.setPen(QPen(QColor(0, 0, 0), font.pixelSize() * 0.12, Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.drawPath(path)
        painter.fillPath(path, QColor(color))
    painter.end()


__all__ = ["ClaudeFinishing", "black_gaps", "project_profile", "summarize_profiles"]
