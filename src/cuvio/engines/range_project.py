"""Export d'une plage : le montage est recalé près du début de la plage (V0.9.3.2).

Jusqu'ici, exporter l'espace de travail calculait tout le montage depuis le
début puis coupait : exporter 30 s situées à 7 minutes d'un montage 4K
calculait d'abord 7 minutes d'images (plusieurs minutes de travail).

On retire maintenant tout ce qui se termine avant la plage et on décale le
reste.  Rien n'est coupé : le décalage s'arrête au début du clip (titre,
sous-titre, transition) qui chevauche le début de la plage, et la coupe exacte
se fait comme avant, à la fin du graphe.  Les images sont donc identiques —
seul le travail inutile disparaît.  Le décalage reste sur la grille d'images.
"""

from __future__ import annotations

from dataclasses import replace

from cuvio.core.models import Project


def _spans(project: Project) -> list[tuple[int, int]]:
    timeline = project.timeline
    spans = [(int(c.timeline_start_us), int(c.timeline_end_us)) for c in timeline.clips]
    spans += [
        (int(t.timeline_start_us), int(t.timeline_start_us) + int(t.duration_us))
        for t in timeline.title_clips
    ]
    spans += [(int(c.start_us), int(c.end_us)) for c in project.subtitles]
    clips = {c.id: c for c in timeline.clips}
    for transition in timeline.transitions:
        ids = [transition.outgoing_clip_id, transition.incoming_clip_id]
        members = [clips[i] for i in ids if i in clips]
        if members:
            spans.append((
                min(int(c.timeline_start_us) for c in members),
                max(int(c.timeline_end_us) for c in members),
            ))
    return spans


def window_start_us(project: Project, start_us: int) -> int:
    """Début de fenêtre ≤ start : rien ne chevauche ce point."""

    window = int(start_us)
    spans = _spans(project)
    changed = True
    while changed and window > 0:
        changed = False
        for begin, end in spans:
            if begin < window < end:
                window = begin
                changed = True
    return max(0, window)


def range_window_project(project: Project, start_us: int, end_us: int) -> tuple[Project, int] | None:
    """(copie décalée, décalage) pour exporter [start, end[, ou None."""

    if int(end_us) <= int(start_us):
        return None
    shift = window_start_us(project, start_us)
    fps_num = max(1, int(project.settings.fps_numerator))
    fps_den = max(1, int(project.settings.fps_denominator))
    frame = round(shift * fps_num / (1_000_000 * fps_den))
    if abs(round(frame * 1_000_000 * fps_den / fps_num) - shift) > 5:
        return None  # décalage hors grille : on garde l'ancienne méthode
    if shift <= 0:
        return None
    copy = Project.from_dict(project.to_dict(include_sequences=False))
    timeline = copy.timeline
    removed = {c.id for c in timeline.clips if c.timeline_end_us <= shift}
    timeline.clips = [c for c in timeline.clips if c.id not in removed]
    if not timeline.clips:
        return None
    for clip in timeline.clips:
        clip.timeline_start_us -= shift
    timeline.transitions = [
        t for t in timeline.transitions
        if t.outgoing_clip_id not in removed and t.incoming_clip_id not in removed
    ]
    timeline.title_clips = [
        t for t in timeline.title_clips if t.timeline_start_us + t.duration_us > shift
    ]
    for title in timeline.title_clips:
        title.timeline_start_us -= shift
    cues = [c for c in copy.subtitles if c.end_us > shift]
    for cue in cues:
        cue.start_us -= shift
        cue.end_us -= shift
        for word in getattr(cue, "words", None) or []:
            word.start_us = max(0, int(word.start_us) - shift)
            word.end_us = max(word.start_us + 1_000, int(word.end_us) - shift)
    copy.subtitles = cues
    timeline.work_start_us = None
    timeline.work_end_us = None
    return copy, shift


def range_window(project: Project, settings):
    """(projet, réglages) à exporter pour une plage, sinon les originaux."""

    if not getattr(settings, "has_range", False):
        return project, settings
    if getattr(settings, "fit_mode", "") == "follow":
        return project, settings
    result = range_window_project(project, settings.range_start_us, settings.range_end_us)
    if result is None:
        return project, settings
    window, shift = result
    return window, replace(
        settings,
        range_start_us=int(settings.range_start_us) - shift,
        range_end_us=int(settings.range_end_us) - shift,
    )


__all__ = ["range_window", "range_window_project", "window_start_us"]
