"""Aperçu en mouvement et résumé en réel (V0.18.8).

Retours de Claude après son test de la V0.18.7 :

- « un aperçu vidéo de quelques secondes plutôt que des images fixes » :
  ``preview_range`` rend une bande d'images serrées (jusqu'à 12 par passage,
  temps écrit sur chacune) et la liste de ce qui se passe dans ce passage
  (coupes, effets, titres, sons, sous-titres) : Claude voit le mouvement, le
  rythme et ce qui apparaît ;
- « un résumé automatique en réel (choisir les meilleurs moments d'une
  séquence) : c'est la partie que j'ai dû faire à la main » :
  ``make_highlights`` note chaque phrase du montage (réactions, rires, ce que
  Claude a déjà souligné avec un effet, un son ou un titre, intérêt de l'image
  quand les rushs sont analysés), garde les meilleures jusqu'à la durée
  voulue, dans l'ordre, et en fait une NOUVELLE séquence au format du réel.
  Claude peut aussi donner ses propres passages (``ranges``).
"""

from __future__ import annotations

import base64
import json
import re

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter

from cuvio.claude_connector.tools import Reply, micro, png_bytes, render_frame_at, seconds

STRONG_WORDS = re.compile(
    r"\b(waouh|wow|ouah|incroyable|énorme|enorme|jamais|trop|grave|mdr|ptdr|quoi\s*\?|"
    r"pourquoi|non+|oh|ah|putain|dingue|fou|génial|genial|nul|horrible|surprise|j'adore|"
    r"je déteste|sérieux|serieux|attends?|regarde)\b", re.IGNORECASE)


def _jpeg_bytes(image: QImage, quality: int = 78) -> bytes:
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice

    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "JPG", quality)
    buffer.close()
    return bytes(data)


def strip_sheet(frames: list[tuple[float, QImage]], columns: int) -> QImage:
    width = frames[0][1].width()
    height = frames[0][1].height()
    rows = (len(frames) + columns - 1) // columns
    sheet = QImage(width * columns, height * rows, QImage.Format.Format_RGB32)
    sheet.fill(QColor("#101014"))
    painter = QPainter(sheet)
    font = QFont("Arial")
    font.setPixelSize(max(11, height // 14))
    font.setBold(True)
    painter.setFont(font)
    for index, (at, image) in enumerate(frames):
        x, y = (index % columns) * width, (index // columns) * height
        painter.drawImage(x, y, image)
        label = f"{at:.2f} s"
        box = QRectF(x + 4, y + 4, font.pixelSize() * 4.6, font.pixelSize() * 1.5)
        painter.fillRect(box, QColor(0, 0, 0, 170))
        painter.setPen(QColor("#ffd400"))
        painter.drawText(box, Qt.AlignmentFlag.AlignCenter, label)
    painter.end()
    return sheet


class ClaudeHighlights:
    def __init__(self, editor) -> None:
        self.editor = editor
        self.window = editor.window
        editor.handlers.update({"preview_range": self.preview_range,
                                "make_highlights": self.make_highlights})

    @property
    def controller(self):
        return self.window.controller

    @property
    def project(self):
        return self.window.controller.project

    def _error(self, message: str):
        from cuvio.claude_connector.editing import ToolError

        return ToolError(message)

    # ==================================================================================
    # Aperçu en mouvement
    # ==================================================================================

    def events(self, start_us: int, end_us: int) -> list[str]:
        """Ce qui se passe entre start et end (lu dans la timeline)."""

        project = self.project
        timeline = project.timeline
        media = project.media
        found: list[tuple[int, str]] = []
        for clip in timeline.clips:
            if clip.timeline_end_us <= start_us or clip.timeline_start_us >= end_us:
                continue
            name = media[clip.media_id].filename if clip.media_id in media else "?"
            label = timeline.track_label(clip.track)
            if start_us <= clip.timeline_start_us < end_us:
                kind = "plan" if timeline.is_video_track(clip.track) else "son"
                found.append((clip.timeline_start_us, f"{kind} {label} « {name[:40]} » commence"))
            for recipe in clip.applied_recipes:
                found.append((max(start_us, clip.timeline_start_us), f"effet {recipe} ({label})"))
            for prop, keys in clip.property_keyframes.items():
                inside = [k for k in keys
                          if start_us <= clip.timeline_start_us + int(k.time_us) < end_us]
                if inside and prop in ("scale_percent", "position_x", "position_y",
                                       "rotation_degrees", "opacity_percent"):
                    found.append((clip.timeline_start_us + int(inside[0].time_us),
                                  f"animation {prop} ({len(inside)} image(s)-clé(s), {label})"))
            if clip.speed_percent != 100:
                found.append((max(start_us, clip.timeline_start_us),
                              f"vitesse {clip.speed_percent:.0f} % ({label})"))
        for title in timeline.title_clips:
            if title.timeline_start_us < end_us and start_us < title.timeline_end_us:
                found.append((max(start_us, title.timeline_start_us),
                              f"titre « {str(getattr(title, 'text', ''))[:40]} »"))
        for cue in project.subtitles:
            if cue.start_us < end_us and start_us < cue.end_us:
                found.append((max(start_us, cue.start_us), f"dit : « {cue.text[:70]} »"))
        found.sort(key=lambda item: item[0])
        return [f"{at / 1e6:.2f} s : {text}" for at, text in found[:40]]

    def preview_range(self, params: dict, reply: Reply) -> None:
        self.editor.use_sequence(params)
        start = micro(params.get("start"))
        if start is None:
            raise self._error("start : début du passage (s, timeline).")
        total = self.project.timeline.duration_us
        length = micro(min(8.0, max(0.5, float(params.get("duration") or 3.0))))
        end = min(total, start + length)
        if end - start < 200_000:
            raise self._error(f"Le montage dure {seconds(total)} s.")
        count = max(3, min(12, int(params.get("frames") or 8)))
        settings = self.project.settings
        vertical = settings.height > settings.width
        width = int(params.get("width") or (180 if vertical else 300))
        width = max(120, min(480, width))
        height = max(68, round(width * settings.height / max(1, settings.width)))
        step = (end - start) / max(1, count - 1)
        times = [int(start + i * step) for i in range(count)]
        times[-1] = min(times[-1], end - 1)
        frames: list[tuple[float, QImage]] = []
        columns = min(count, 6 if vertical else 4)

        def next_frame(index: int) -> None:
            if index >= len(times):
                sheet = strip_sheet(frames, columns)
                text = {"passage": [seconds(start), seconds(end)], "images": len(frames),
                        "ecart_entre_images_s": round(step / 1e6, 3),
                        "lecture": "de gauche à droite, ligne par ligne",
                        "ce_qui_se_passe": self.events(start, end) or ["rien de nouveau"],
                        "conseil": "un zoom ou un mouvement se voit d'une image à l'autre ; "
                                   "l'audio n'est pas dans l'aperçu : listen_audio pour le son."}
                reply({"ok": True, "content": [
                    {"type": "text", "text": json.dumps(text, ensure_ascii=False)},
                    {"type": "image", "mimeType": "image/jpeg",
                     "data": base64.b64encode(_jpeg_bytes(sheet)).decode("ascii")}]})
                return

            def got(image, error) -> None:
                if error:
                    reply({"ok": False, "error": error})
                    return
                frames.append((times[index] / 1e6, image.convertToFormat(
                    QImage.Format.Format_RGB32)))
                next_frame(index + 1)

            render_frame_at(self.window, times[index], width, height, got)

        next_frame(0)

    # ==================================================================================
    # Résumé en réel
    # ==================================================================================

    def candidates(self) -> list[dict]:
        """Passages du montage, une phrase (ou un plan) chacun, avec une note."""

        project = self.project
        timeline = project.timeline
        cues = sorted(project.subtitles, key=lambda c: c.start_us)
        windows: list[list] = []
        for cue in cues:
            if windows and cue.start_us - windows[-1][1] < 350_000 \
                    and cue.end_us - windows[-1][0] <= 7_000_000 \
                    and not re.search(r"[.!?…]\s*$", windows[-1][2]):
                windows[-1][1] = cue.end_us
                windows[-1][2] += " " + cue.text
            else:
                windows.append([cue.start_us, cue.end_us, cue.text])
        if not windows:
            base = timeline.video_track_ids[0]
            for clip in timeline.sorted_clips():
                if clip.track == base:
                    windows.append([clip.timeline_start_us, clip.timeline_end_us, ""])
        events: list[int] = []
        for clip in timeline.clips:
            if clip.applied_recipes:
                events.append(clip.timeline_start_us)
            if not timeline.is_video_track(clip.track) and clip.duration_us < 15_000_000:
                events.append(clip.timeline_start_us)
            if timeline.is_video_track(clip.track) and clip.track != timeline.video_track_ids[0]:
                events.append(clip.timeline_start_us)
        events += [t.timeline_start_us for t in timeline.title_clips]
        result = []
        for start, end, text in windows:
            start = max(0, start - 150_000)
            end = min(timeline.duration_us, end + 250_000)
            length = (end - start) / 1e6
            if length < 0.8:
                continue
            score = 0.0
            reasons = []
            strong = len(STRONG_WORDS.findall(text))
            if strong:
                score += 1.2 * min(3, strong)
                reasons.append("réaction")
            if "!" in text or "?" in text:
                score += 0.8
                reasons.append("exclamation / question")
            marked = sum(1 for at in events if start <= at < end)
            if marked:
                score += 1.0 * min(3, marked)
                reasons.append("déjà souligné (effet, son, titre)")
            picture = self._picture_score(start, end)
            if picture is not None:
                score += picture * 2.0
                if picture > 0.6:
                    reasons.append("image forte / rires")
            if length > 6:
                score -= (length - 6) * 0.3
            words = len(text.split())
            if words and words / max(0.5, length) > 1.5:
                score += 0.4
            result.append({"start": start, "end": end, "text": text, "score": round(score, 2),
                           "raisons": reasons})
        return result

    def _picture_score(self, start: int, end: int) -> float | None:
        reports = getattr(self.editor, "_reports", {}) or {}
        timeline = self.project.timeline
        base = timeline.video_track_ids[0]
        values = []
        for clip in timeline.clips:
            if clip.track != base or clip.timeline_end_us <= start or clip.timeline_start_us >= end:
                continue
            report = reports.get(clip.media_id)
            if report is None:
                continue
            a = max(start, clip.timeline_start_us)
            b = min(end, clip.timeline_end_us)
            speed = (clip.speed_percent or 100) / 100
            src_a = (clip.source_in_us + (a - clip.timeline_start_us) * speed) / 1e6
            src_b = (clip.source_in_us + (b - clip.timeline_start_us) * speed) / 1e6
            for second in range(int(src_a), max(int(src_a) + 1, int(src_b))):
                parts = []
                for series in (report.interest, report.faces, report.loudness):
                    if series and second < len(series):
                        parts.append(float(series[second]))
                if parts:
                    values.append(sum(parts) / len(parts))
        if not values:
            return None
        top = max(values)
        return min(1.0, top if top <= 1.0 else top / 9.0)

    def make_highlights(self, params: dict, reply: Reply) -> None:
        editor = self.editor
        source = editor.find_sequence(params["sequence"]) if params.get("sequence") \
            else self.project.active_sequence
        if source.id != self.project.active_sequence_id:
            self.controller.activate_sequence(source.id)
        wanted = str(params.get("format") or "9:16").replace("x", ":")
        if wanted not in self.controller.SEQUENCE_FORMATS and wanted != "garder":
            raise self._error("format : garder, " + ", ".join(self.controller.SEQUENCE_FORMATS))
        target = float(params.get("duration") or 30.0)
        total = self.project.timeline.duration_us
        if not total:
            raise self._error("La séquence est vide.")
        if params.get("ranges"):
            chosen = []
            for pair in params["ranges"]:
                a, b = micro(pair[0]), micro(pair[1])
                if b is None or a is None or b <= a:
                    raise self._error("ranges : [[début, fin], …] avec fin > début.")
                chosen.append({"start": a, "end": min(total, b), "text": "", "score": None,
                               "raisons": ["choisi par Claude"]})
            chosen.sort(key=lambda c: c["start"])
            picked_by = "toi"
        else:
            options = self.candidates()
            if not options:
                raise self._error("Rien à noter : sous-titre d'abord (make_subtitles) ou donne "
                                  "ranges=[[début, fin], …].")
            ranked = sorted(options, key=lambda c: -c["score"])
            chosen, used = [], 0.0
            for item in ranked:
                length = (item["end"] - item["start"]) / 1e6
                if used + length > target + 2.0:
                    continue
                chosen.append(item)
                used += length
                if used >= target - 1.0:
                    break
            chosen.sort(key=lambda c: c["start"])
            picked_by = "Cuvio"
        merged: list[list[int]] = []
        for item in sorted(chosen, key=lambda c: c["start"]):
            if merged and item["start"] <= merged[-1][1] + 80_000:
                merged[-1][1] = max(merged[-1][1], item["end"])
            else:
                merged.append([item["start"], item["end"]])
        cuts, cursor = [], 0
        for a, b in merged:
            if a - cursor > 40_000:
                cuts.append((cursor, a))
            cursor = b
        if total - cursor > 40_000:
            cuts.append((cursor, total))
        name = str(params.get("name") or f"{source.name} — réel")
        with editor.transaction(f"Réel « {name[:30]} »"):
            slot_id = self.controller.duplicate_sequence(source.id)
            if not slot_id:
                raise self._error("Séquence non copiée.")
            self.controller.rename_sequence(slot_id, name[:80])
            if cuts:
                editor._remove_ranges(cuts)  # noqa: SLF001
            if wanted != "garder":
                self.controller.frame_sequence(wanted, fill=True)
                settings = self.project.settings
                if settings.height > settings.width and self.project.subtitles:
                    self.controller.set_subtitle_track_settings({"position_y_percent": 64.0})
        timeline = self.project.timeline
        best = max((c for c in chosen if c["score"] is not None), key=lambda c: c["score"],
                   default=None)
        moments = [{"debut_original": seconds(c["start"]), "fin_original": seconds(c["end"]),
                    "dit": c["text"][:120] or None, "note": c["score"],
                    "pourquoi": ", ".join(c["raisons"]) or None} for c in chosen]
        editor._done(reply, f"Réel « {name} » créé ({seconds(timeline.duration_us)} s, "  # noqa: SLF001
                     f"{len(merged)} passage(s) choisis par {picked_by}) et ouvert ; l'original "
                     "est intact.", copie_de=source.name, moments=moments,
                     meilleur_moment=None if best is None else
                     f"{best['text'][:80]} (à {seconds(best['start'])} s dans l'original)",
                     a_faire=["preview_range sur le début : l'accroche tient-elle en 2 s ?",
                              "accroche : si le meilleur moment n'est pas au début, déplace-le "
                              "(edit_clips start) ou ajoute un titre-question à 0 s",
                              "reframe_subject si une personne sort du cadre 9:16",
                              "relis : review_edit style=short_viral"])
