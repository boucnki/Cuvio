"""V0.23.2 : réparer une timeline dont des plans se chevauchent.

Un montage importé (XML de Premiere, de Resolve…) peut arriver avec des plans
qui se marchent dessus : arrondis d'un micro-seconde quand la vitesse n'est pas
100 %, vitesse plus lente que ce que Cuvio accepte, ou vrai chevauchement.
Cuvio refusait alors d'ouvrir la séquence (« Deux clips se chevauchent »),
à chaque clic sur son onglet.

Réparation, piste par piste :
- petit chevauchement (jusqu'à 2 images, ou un quart du plan) : la fin du plan
  d'avant est raccourcie ;
- grand chevauchement : le plan passe sur une piste du même type qui est libre à
  cet endroit (créée au besoin) ;
- sinon : il est décalé juste après le plan d'avant.
"""

from __future__ import annotations

from cuvio.core.models.timeline import (
    AUDIO_TRACK_FIRST,
    MAX_AUDIO_TRACKS,
    MAX_VIDEO_TRACKS,
    video_track_id,
)

MIN_CLIP_US = 40_000


def _speed(clip) -> float:
    if clip.is_freeze_frame:
        return 1.0
    return max(25.0, float(clip.speed_percent or 100.0)) / 100.0


def _shorten_end(clip, amount_us: int) -> bool:
    """Raccourcit la fin de ``clip`` d'au moins ``amount_us`` sur la timeline."""

    if amount_us <= 0:
        return True
    target = clip.duration_us - amount_us
    if target < MIN_CLIP_US:
        return False
    if clip.is_freeze_frame:
        clip.freeze_duration_us = int(target)
    else:
        speed = _speed(clip)
        out = clip.source_in_us + int(target * speed)
        clip.source_out_us = max(clip.source_in_us + 1, out)
        while clip.duration_us > target and clip.source_out_us > clip.source_in_us + 1:
            clip.source_out_us -= 1
    for name in ("video_fade_in_us", "video_fade_out_us", "audio_fade_in_us",
                 "audio_fade_out_us"):
        if getattr(clip, name, 0) > clip.duration_us:
            setattr(clip, name, int(clip.duration_us))
    return True


def _free(clips, track: int, start: int, end: int, ignore) -> bool:
    return not any(c is not ignore and c.track == track and c.timeline_start_us < end
                   and start < c.timeline_end_us for c in clips)


def repair_overlaps(timeline, *, frame_us: int = 40_000) -> list[str]:
    """Répare ``timeline`` sur place ; renvoie ce qui a été fait (vide : rien)."""

    notes: list[str] = []
    clips = timeline.clips
    changed = True
    rounds = 0
    while changed and rounds < 20:
        changed = False
        rounds += 1
        for track in sorted({c.track for c in clips}):
            on_track = sorted((c for c in clips if c.track == track),
                              key=lambda c: (c.timeline_start_us, c.timeline_end_us))
            previous = None
            for clip in on_track:
                if previous is None or clip.timeline_start_us >= previous.timeline_end_us:
                    if previous is None or clip.timeline_end_us > previous.timeline_end_us:
                        previous = clip
                    continue
                overlap = previous.timeline_end_us - clip.timeline_start_us
                small = overlap <= max(2 * frame_us, previous.duration_us // 4)
                if small and _shorten_end(previous, overlap):
                    notes.append("fin raccourcie")
                    changed = True
                    previous = clip
                    continue
                if _move_to_free_track(timeline, clip):
                    notes.append("plan déplacé sur une autre piste")
                    changed = True
                    continue
                clip.timeline_start_us = previous.timeline_end_us
                notes.append("plan décalé")
                changed = True
                previous = clip
    return notes


def _move_to_free_track(timeline, clip) -> bool:
    clips = timeline.clips
    start, end = clip.timeline_start_us, clip.timeline_end_us
    if timeline.is_video_track(clip.track):
        candidates = [video_track_id(n) for n in range(1, MAX_VIDEO_TRACKS + 1)]
    else:
        candidates = [AUDIO_TRACK_FIRST + i for i in range(MAX_AUDIO_TRACKS)]
    for track in candidates:
        if track == clip.track or not _free(clips, track, start, end, clip):
            continue
        clip.track = track
        if timeline.is_video_track(track):
            number = candidates.index(track) + 1
            timeline.video_track_count = max(timeline.video_track_count, number)
        else:
            timeline.audio_track_count = max(timeline.audio_track_count,
                                             track - AUDIO_TRACK_FIRST + 1)
        timeline.track_state(track)
        return True
    return False


__all__ = ["repair_overlaps"]
