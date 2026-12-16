"""Export en morceaux calculés en parallèle (V0.12.6).

FFmpeg calcule le graphe de filtres d'un export dans UN seul fil : sur un
processeur à 8 fils, la plupart restent inoccupés pendant qu'un zoom, un
détourage ou une pile d'effets tourne. Ici, la vidéo est découpée en 2 ou 3
morceaux (aux images près), chacun calculé par son propre FFmpeg en même
temps ; le son est calculé une fois, sur tout le montage ; puis les morceaux
sont recollés sans réencodage.

Les coupures ne tombent jamais dans un titre, un sous-titre incrusté, un
fondu ou une transition (rien de ce qui dépend du début d'un élément n'est
coupé) : un clip coupé reprend simplement plus loin dans sa source, avec ses
images-clés décalées, comme la lecture le fait depuis V0.9.1.
"""

from __future__ import annotations

import os

from cuvio.core.keyframes import PropertyKeyframe, normalized_property_keyframes
from cuvio.core.models import Project

MIN_SEGMENT_US = 3_000_000
CLIPS_PER_SEGMENT = 6
# V0.16.2 : originaux lourds (1080p et plus) : 3 plans par morceau. Chaque plan
# ouvre un décodeur ; 7 décodeurs 4K par FFmpeg, 3 FFmpeg à la fois, saturaient
# la mémoire (vive et vidéo) chez Clément : 16 min pour 3 min.
HEAVY_CLIPS_PER_SEGMENT = 3
HEAVY_MIN_SEGMENT_US = 2_000_000
MAX_SEGMENTS = 120
SUPPORTED_CODECS = ("h264", "hevc")
SUPPORTED_CONTAINERS = ("mp4", "mov", "mkv")


def parallel_workers() -> int:
    """FFmpeg lancés en même temps : la moitié des fils (2 à 6) ; variable
    d'environnement ``CUVIO_EXPORT_MORCEAUX`` pour forcer."""

    forced = os.environ.get("CUVIO_EXPORT_MORCEAUX", "").strip()
    if forced.isdigit():
        return max(1, min(8, int(forced)))
    count = os.cpu_count() or 2
    # V0.15.1 : toutes les ressources (Clément : 38 min pour 3 min sur 8 fils
    # avec 2 morceaux seulement). Moitié des fils, de 2 à 6 FFmpeg à la fois.
    if count < 4:
        return 1
    return max(2, min(6, count // 2))


def _frame_us(index: int, fps_num: int, fps_den: int) -> int:
    return int(round(index * 1_000_000 * fps_den / fps_num))


def _frame_index(value_us: int, fps_num: int, fps_den: int) -> int:
    return int(round(int(value_us) * fps_num / (1_000_000 * fps_den)))


def _forbidden_spans(project: Project) -> list[tuple[int, int]]:
    """Intervalles ouverts où une coupure est interdite."""

    timeline = project.timeline
    spans: list[tuple[int, int]] = []
    for title in timeline.title_clips:
        spans.append((int(title.timeline_start_us), int(title.timeline_start_us) + int(title.duration_us)))
    track = project.subtitle_track
    if project.subtitles and track.burn_in and track.visible:
        spans += [(int(c.start_us), int(c.end_us)) for c in project.subtitles]
    by_id = {clip.id: clip for clip in timeline.clips}
    for transition in timeline.transitions:
        # V0.15.2 : une transition reste d'un seul morceau (pas de coupure
        # entre le début de la sortie et la fin de l'entrée, marge comprise).
        out, inc = by_id.get(transition.outgoing_clip_id), by_id.get(transition.incoming_clip_id)
        if out is None or inc is None:
            continue
        margin = int(transition.duration_us)
        spans.append((int(out.timeline_end_us) - margin, int(inc.timeline_start_us) + margin))
    for clip in timeline.clips:
        start, end = int(clip.timeline_start_us), int(clip.timeline_end_us)
        if clip.video_fade_in_us > 0 or clip.audio_fade_in_us > 0:
            spans.append((start, start + max(clip.video_fade_in_us, clip.audio_fade_in_us)))
        if clip.video_fade_out_us > 0 or clip.audio_fade_out_us > 0:
            spans.append((end - max(clip.video_fade_out_us, clip.audio_fade_out_us), end))
    return spans


def plan_segments(project: Project, settings, workers: int) -> list[tuple[int, int]] | None:
    """Coupures [(début, fin)] dans le temps de la timeline, ou None."""

    if workers < 1:
        return None
    if settings.audio_only or settings.video_only:
        return None
    if settings.video_codec not in SUPPORTED_CODECS or settings.container not in SUPPORTED_CONTAINERS:
        return None
    if settings.key == "composite_preview" or settings.fit_mode == "follow":
        return None
    if not project.timeline.clips:
        return None
    fps_num = max(1, int(settings.fps_numerator))
    fps_den = max(1, int(settings.fps_denominator))
    if settings.has_range:
        start, end = int(settings.range_start_us), int(settings.range_end_us)
    else:
        start, end = 0, int(project.timeline.duration_us)
    first, last = _frame_index(start, fps_num, fps_den), _frame_index(end, fps_num, fps_den)
    if _frame_us(first, fps_num, fps_den) != start and abs(_frame_us(first, fps_num, fps_den) - start) > 5:
        return None
    total = last - first
    one_frame = _frame_us(1, fps_num, fps_den)
    # V0.15.1 : beaucoup de plans courts (montage musique) = beaucoup de
    # sources par morceau ; FFmpeg ouvre alors des dizaines de décodeurs et
    # regroupe les passages (jusqu'à 3× plus d'images décodées que montrées).
    # On fait plus de morceaux, courts, que ``run_parallel`` enchaîne
    # ``workers`` par ``workers``.
    video_clips = [c for c in project.timeline.clips
                   if project.timeline.is_video_track(c.track)
                   and c.timeline_end_us > start and c.timeline_start_us < end]
    heavy = sum(
        1 for c in video_clips
        if (m := project.media.get(c.media_id)) is not None and not m.is_image
        and m.width * m.height >= 1920 * 1080)
    mostly_heavy = heavy * 2 >= max(1, len(video_clips))
    per_segment = HEAVY_CLIPS_PER_SEGMENT if mostly_heavy else CLIPS_PER_SEGMENT
    min_segment = HEAVY_MIN_SEGMENT_US if mostly_heavy else MIN_SEGMENT_US
    wanted = max(workers, -(-len(video_clips) // per_segment))
    count = min(wanted, int((end - start) // min_segment), MAX_SEGMENTS)
    if count < 2:
        return None
    boundaries = sorted({
        _frame_index(c.timeline_start_us, fps_num, fps_den) for c in video_clips
        if abs(_frame_us(_frame_index(c.timeline_start_us, fps_num, fps_den), fps_num, fps_den)
               - int(c.timeline_start_us)) <= 1
    })
    forbidden = _forbidden_spans(project)

    # V0.16.4 : fréquence inhabituelle (27,35 i/s d'un téléphone) : aucune
    # image ne tombe pile sur une microseconde. Plutôt que d'abandonner les
    # morceaux (export d'un bloc : 94 décodeurs HEVC, échec chez Clément), on
    # accepte les images à moins d'une microseconde.
    probe = range(first, min(last, first + 4 * max(1, fps_num)))
    exact_exists = any((i * 1_000_000 * fps_den) % fps_num == 0 for i in probe if i > first)

    def allowed(index: int) -> bool:
        # Temps exact en microsecondes (30 i/s : une image sur trois) : les
        # temps écrits au µs près dans le graphe tombent alors pile sur les
        # images ; sinon un arrondi au µs pouvait sauter une image.
        if exact_exists and (index * 1_000_000 * fps_den) % fps_num:
            return False
        at = _frame_us(index, fps_num, fps_den)
        # Une image de marge : rien qui commence ou finit juste à côté.
        return not any(a - one_frame < at < b + one_frame for a, b in forbidden)

    cuts = [first]
    for k in range(1, count):
        ideal = first + round(total * k / count)
        reach = max(1, total // (count * 3))
        chosen = None
        # D'abord une coupe entre deux clips (aucun clip coupé en deux).
        near = [b for b in boundaries if abs(b - ideal) <= reach
                and cuts[-1] < b < last and allowed(b)]
        if near:
            chosen = min(near, key=lambda b: abs(b - ideal))
        for delta in ([] if chosen is not None else range(0, reach + 1)):
            for candidate in (ideal - delta, ideal + delta):
                if cuts[-1] < candidate < last and allowed(candidate):
                    chosen = candidate
                    break
            if chosen is not None:
                break
        if chosen is None:
            continue
        if _frame_us(chosen - cuts[-1], fps_num, fps_den) < min_segment:
            continue
        cuts.append(chosen)
    if _frame_us(last - cuts[-1], fps_num, fps_den) < min_segment and len(cuts) > 1:
        cuts.pop()
    cuts.append(last)
    if len(cuts) < 3:
        return None
    return [
        (_frame_us(a, fps_num, fps_den), _frame_us(b, fps_num, fps_den))
        for a, b in zip(cuts, cuts[1:])
    ]


def segment_project(project: Project, start_us: int, end_us: int) -> Project:
    """Copie du montage limitée à [start, end[, recalée à 0.

    Les titres et sous-titres qui chevauchent une coupure sont interdits par
    ``plan_segments`` ; les clips coupés reprennent plus loin dans leur source.
    """

    start, end = int(start_us), int(end_us)
    copy = Project.from_dict(project.to_dict(include_sequences=False))
    timeline = copy.timeline
    clips = []
    trimmed_head: set[str] = set()
    trimmed_tail: set[str] = set()
    for clip in timeline.clips:
        clip_start, clip_end = int(clip.timeline_start_us), int(clip.timeline_end_us)
        overlap_start, overlap_end = max(start, clip_start), min(end, clip_end)
        if overlap_end <= overlap_start:
            continue
        head = overlap_start - clip_start
        if head:
            trimmed_head.add(clip.id)
        if overlap_end < clip_end:
            trimmed_tail.add(clip.id)
        if clip.is_freeze_frame:
            clip.freeze_duration_us = overlap_end - overlap_start
        else:
            source_in = int(clip.source_in_us) + clip.timeline_to_source_offset_us(head)
            clip.source_in_us = source_in
            clip.source_out_us = source_in + clip.timeline_to_source_offset_us(
                overlap_end - overlap_start)
        if head:
            clip.property_keyframes = {
                name: values
                for name, keyframes in clip.property_keyframes.items()
                if (values := normalized_property_keyframes(
                    name,
                    [PropertyKeyframe(int(k.time_us) - head, float(k.value), k.interpolation)
                     for k in keyframes],
                    overlap_end - overlap_start,
                ))
            }
            clip.keyframe_reserve = {}
            clip.video_fade_in_us = 0
            clip.audio_fade_in_us = 0
        if overlap_end < clip_end:
            clip.video_fade_out_us = 0
            clip.audio_fade_out_us = 0
        clip.timeline_start_us = overlap_start - start
        clip.clamp_fades()
        clips.append(clip)
    timeline.clips = clips
    kept = {clip.id for clip in clips}
    timeline.transitions = [
        t for t in timeline.transitions
        if t.outgoing_clip_id in kept and t.incoming_clip_id in kept
        and t.outgoing_clip_id not in trimmed_tail and t.incoming_clip_id not in trimmed_head
    ]
    titles = []
    for title in timeline.title_clips:
        title_end = int(title.timeline_start_us) + int(title.duration_us)
        if title_end <= start or title.timeline_start_us >= end:
            continue
        title.timeline_start_us = int(title.timeline_start_us) - start
        titles.append(title)
    timeline.title_clips = titles
    cues = [c for c in copy.subtitles if c.end_us > start and c.start_us < end]
    for cue in cues:
        cue.start_us -= start
        cue.end_us -= start
        for word in getattr(cue, "words", None) or []:
            word.start_us = int(word.start_us) - start
            word.end_us = int(word.end_us) - start
    copy.subtitles = cues
    timeline.work_start_us = None
    timeline.work_end_us = None
    return copy


__all__ = ["parallel_workers", "plan_segments", "segment_project"]
