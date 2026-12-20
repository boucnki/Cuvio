"""V1.12.0 : corrections de la carte d'ennui et montage « dans le style de… ».

Fonctions du contrôleur rangées à part (``AppController`` délègue) : chaque
action est UNE étape d'annulation.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from cuvio.core.exceptions import TimelineError
from cuvio.core.timecode import frame_duration_us
from cuvio.services.diagnostic_service import diagnostic_log

if TYPE_CHECKING:  # pragma: no cover
    from cuvio.controllers.app_controller import AppController
    from cuvio.services.attention_map import AttentionZone
    from cuvio.services.style_copy import StylePlan


def _frame(controller) -> int:
    settings = controller.project.settings
    return frame_duration_us(settings.fps_numerator, settings.fps_denominator)


def _snap(controller, value: int) -> int:
    frame = _frame(controller)
    return int(round(round(int(value) / frame) * frame))


def visible_clip(timeline, at_us: int):
    """Le plan vidéo qu'on voit à cet instant (pistes du haut d'abord ; les
    incrustations réduites ou transparentes ne comptent pas)."""

    for track in reversed(timeline.video_track_ids):
        state = timeline.track_state(track)
        if not getattr(state, "visible", True) or getattr(state, "locked", False):
            continue
        for clip in timeline.clips:
            if clip.track != track or not (clip.timeline_start_us <= at_us < clip.timeline_end_us):
                continue
            if clip.opacity_percent < 99 or clip.scale_percent < 90:
                continue
            return clip
    return None


def _zoomable(clip) -> bool:
    return not (clip.auto_reframe or clip.has_property_animation("scale_percent")
                or getattr(clip, "subject_mode", ""))


def _split_and_zoom(controller, at_us: int, factor: float) -> bool:
    engine = controller.timeline_engine
    clip = visible_clip(controller.project.timeline, at_us)
    if clip is None or not _zoomable(clip):
        return False
    at_us = _snap(controller, at_us)
    margin = engine.MIN_CLIP_DURATION_US
    if at_us - clip.timeline_start_us < margin or clip.timeline_end_us - at_us < margin:
        return False
    base = float(clip.scale_percent)
    try:
        _left, right = engine.split_clip(clip.id, at_us)
        if factor != 1.0:
            engine.set_clip_transform(right.id, scale_percent=round(min(400.0, base * factor), 2))
    except TimelineError:
        return False
    return True


def _slow_zoom(controller, start_us: int, end_us: int, factor: float) -> bool:
    engine = controller.timeline_engine
    clip = visible_clip(controller.project.timeline, start_us)
    if clip is None or not _zoomable(clip):
        return False
    a = max(0, start_us - clip.timeline_start_us)
    b = min(clip.duration_us, end_us - clip.timeline_start_us)
    if b - a < 1_000_000:
        return False
    base = float(clip.scale_percent)
    try:
        engine.set_property_keyframe(clip.id, "scale_percent", a, base, "smooth")
        engine.set_property_keyframe(clip.id, "scale_percent", b,
                                     round(min(400.0, base * factor), 2), "smooth")
    except TimelineError:
        return False
    return True


# -- carte d'ennui ---------------------------------------------------------------------------


def apply_attention_fixes(controller: "AppController", zones: list["AttentionZone"],
                          all_zones: list["AttentionZone"] | None = None) -> dict:
    """Corrige ``zones`` (de la fin vers le début) en une étape d'annulation.
    Les zones de ``all_zones`` non corrigées remontent après chaque coupe."""

    from cuvio.services import attention_map as am

    ops = am.operations(zones)
    if not ops:
        controller.statusMessage.emit("Rien à corriger automatiquement ici.")
        return {"cut": 0, "zoom": 0, "slow": 0, "removed_us": 0}
    before = controller._snapshot()  # noqa: SLF001
    done = {"cut": 0, "zoom": 0, "slow": 0, "removed_us": 0}
    cuts: list[tuple[int, int]] = []
    fixed: set[int] = set()
    try:
        for _at, kind, zone, args in ops:
            if kind == "couper":
                a, b = (_snap(controller, v) for v in args)
                if b - a < _frame(controller):
                    continue
                removed = controller.timeline_engine.remove_time_ranges([(a, b)])
                if removed:
                    cuts.append((a, int(removed)))
                    done["cut"] += 1
                    done["removed_us"] += int(removed)
                    fixed.add(id(zone))
            elif kind == "zoom":
                if _split_and_zoom(controller, args[0], am.ZOOM_FACTOR if args[1] else 1.0):
                    done["zoom"] += 1
                    fixed.add(id(zone))
            elif kind == "zoom_lent":
                if _slow_zoom(controller, args[0], args[1], am.SLOW_ZOOM_FACTOR):
                    done["slow"] += 1
                    fixed.add(id(zone))
    except TimelineError as exc:
        controller._restore_snapshot(before)  # noqa: SLF001
        controller.errorOccurred.emit(f"Correction impossible : {exc}")
        return {"cut": 0, "zoom": 0, "slow": 0, "removed_us": 0}
    for zone in zones:
        if id(zone) in fixed:
            zone.fixed = True
    others = [z for z in (all_zones or []) if not z.fixed]
    for at, removed in sorted(cuts, key=lambda c: -c[0]):
        am.shift_after(others, at, removed)
    parts = []
    if done["cut"]:
        parts.append(f"{done['cut']} passage(s) coupé(s) ({done['removed_us'] / 1e6:.1f} s)")
    if done["zoom"]:
        parts.append(f"{done['zoom']} faux changement(s) de plan")
    if done["slow"]:
        parts.append(f"{done['slow']} zoom(s) lent(s)")
    if not parts:
        controller.errorOccurred.emit(
            "Ces passages n'ont pas pu être corrigés (plans déjà animés, verrouillés ou "
            "trop courts).")
        return done
    first = min((zone.start_us for zone in zones), default=0)
    controller._timeline_mutated(  # noqa: SLF001
        "Carte d'ennui : " + ", ".join(parts) + ". Ctrl+Z pour revenir.",
        history_label="Carte d'ennui", before=before,
        seek_position=max(0, min(first, controller.project.timeline.duration_us)))
    diagnostic_log("attention_fixed", **{k: v for k, v in done.items()}, zones=len(zones))
    return done


# -- copier le style d'une vidéo -------------------------------------------------------------


def _apply_captions(controller, captions: dict) -> bool:
    from cuvio.core.models.subtitle import SubtitleTrackSettings

    project = controller.project
    current = project.subtitle_track.to_dict()
    height = project.settings.height
    style = dict(current["style"])
    colour = captions.get("color") or "#ffffff"
    rgba = [int(colour[i:i + 2], 16) / 255.0 for i in (1, 3, 5)] + [1.0]
    style["fill_rgba"] = rgba
    lines = int(captions.get("max_lines") or 2)
    size = float(captions.get("height_percent") or 0) / 100.0 * height / 1.25
    if size > 0:
        style["font_size_px"] = round(max(0.03 * height, min(0.11 * height, size)), 1)
    if float(style.get("outline_width_px") or 0) <= 0 and float(
            (style.get("background_rgba") or [0, 0, 0, 0])[3]) <= 0.05:
        style["outline_rgba"] = [0.0, 0.0, 0.0, 1.0]
        style["outline_width_px"] = round(max(3.0, 0.004 * height), 1)
    merged = {**current, "style": style, "burn_in": True,
              "position_y_percent": float(captions.get("position_y_percent") or 80.0),
              "max_words": int(captions.get("max_words") or 0), "max_lines": lines}
    if captions.get("word_by_word") and current.get("entry_animation", "none") == "none" \
            and "pop" in _entry_animations():
        merged["entry_animation"] = "pop"
    updated = SubtitleTrackSettings.from_dict(merged)
    if updated.to_dict() == current or project.subtitle_track.locked:
        return False
    project.subtitle_track = updated
    if updated.max_words != int(current.get("max_words", 0) or 0) and any(
            cue.words for cue in project.subtitles):
        from cuvio.services.transcription_service import regroup_subtitle_cues

        duration = max(project.timeline.duration_us,
                       max((cue.end_us for cue in project.subtitles), default=0))
        project.subtitles = regroup_subtitle_cues(project.subtitles, duration_us=duration,
                                                  max_words=updated.max_words,
                                                  max_lines=updated.max_lines)
    return True


def _entry_animations() -> set[str]:
    try:
        from cuvio.core.models.subtitle import SUBTITLE_ENTRY_ANIMATIONS

        return set(SUBTITLE_ENTRY_ANIMATIONS)
    except ImportError:  # pragma: no cover
        return set()


def make_styled_sequence(controller: "AppController", plan: "StylePlan", name: str) -> dict | None:
    """Nouvelle séquence au style de la référence (une étape d'annulation)."""

    from cuvio.services.attention_map import ZOOM_FACTOR

    report = {"splits": 0, "transitions": 0, "colors": 0, "captions": False}

    def extra() -> None:
        engine = controller.timeline_engine
        timeline = controller.project.timeline
        # 1. plans recoupés comme la référence, un sur deux resserré
        alternate = True
        for at in sorted(plan.splits_us, reverse=True):
            clip = visible_clip(timeline, at)
            if clip is None:
                continue
            at_snapped = _snap(controller, at)
            margin = engine.MIN_CLIP_DURATION_US
            if at_snapped - clip.timeline_start_us < margin \
                    or clip.timeline_end_us - at_snapped < margin:
                continue
            try:
                _left, right = engine.split_clip(clip.id, at_snapped)
            except TimelineError:
                continue
            report["splits"] += 1
            if plan.zoom_splits and alternate and _zoomable(right):
                try:
                    engine.set_clip_transform(
                        right.id, scale_percent=round(min(400.0, right.scale_percent * ZOOM_FACTOR), 2))
                except TimelineError:
                    pass
            alternate = not alternate
        # 2. transitions
        tolerance = max(_frame(controller) * 2, 40_000)
        for at, kind in plan.transitions:
            pair = None
            for outgoing, incoming in _adjacent(timeline):
                if abs(incoming.timeline_start_us - at) <= tolerance:
                    pair = (outgoing, incoming)
                    break
            if pair is None:
                continue
            room = min(pair[0].duration_us, pair[1].duration_us) // 2
            duration = max(_frame(controller) * 3, min(plan.transition_us, room))
            try:
                engine.add_transition(controller.project, kind, pair[0].id, pair[1].id, duration)
                report["transitions"] += 1
            except (TimelineError, ValueError):
                continue
        # 3. couleurs
        for clip in timeline.clips:
            match = plan.colors.get(clip.media_id)
            if match is None or not timeline.is_video_track(clip.track):
                continue
            for prop in ("exposure_ev", "saturation_percent", "temperature_percent"):
                clip.property_keyframes.pop(prop, None)
            clip.exposure_ev = match.exposure_ev
            clip.saturation_percent = match.saturation_percent
            clip.temperature_percent = match.temperature_percent
            clip.color_correction_enabled = True
            report["colors"] += 1
        # 4. sous-titres
        if plan.captions:
            report["captions"] = _apply_captions(controller, plan.captions)

    slot = controller.make_highlight_sequence(plan.remove_ranges, name,
                                              format_key=plan.format_key, extra=extra,
                                              history_label="Style copié")
    if not slot:
        return None
    diagnostic_log("style_copied", removed=len(plan.remove_ranges), **report)
    return {**report, "sequence_id": slot}


def _adjacent(timeline):
    by_track: dict[int, list] = {}
    for clip in timeline.clips:
        if timeline.is_video_track(clip.track):
            by_track.setdefault(clip.track, []).append(clip)
    for track in timeline.video_track_ids:
        clips = sorted(by_track.get(track, []), key=lambda c: c.timeline_start_us)
        for a, b in zip(clips, clips[1:]):
            if abs(b.timeline_start_us - a.timeline_end_us) <= 2_000:
                yield a, b


__all__ = ["apply_attention_fixes", "make_styled_sequence", "visible_clip"]
