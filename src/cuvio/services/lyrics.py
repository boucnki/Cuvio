"""V0.16.1 : paroles de la musique en sous-titres, dans le rythme (sans Qt).

1. ``lyrics_project`` : une copie du montage qui ne contient que la musique
   (sans titres, sans sous-titres, sans effets de volume) : c'est ce que Whisper
   écoute, pour ne pas mélanger la parole des rushs et les paroles.
2. Whisper (``TranscriptionService.lyrics_mode``) sans filtre de silence : un
   chant n'est pas de la parole.
3. ``align_to_beats`` : chaque phrase apparaît sur un temps de la musique et
   s'efface sur un temps ; les mots gardent leur écart d'origine (karaoké).
"""

from __future__ import annotations

import bisect
import statistics
from collections.abc import Sequence

from cuvio.core.models import Project, SubtitleCue

MIN_CUE_US = 300_000


def music_clip_for_lyrics(project: Project, clip_id: str | None = None):
    """Le clip de musique : celui qu'on désigne, sinon le plus long clip audible
    sans image (ou, à défaut, le plus long clip audio d'une piste audio)."""

    clips = list(project.timeline.clips)
    if clip_id:
        found = next((c for c in clips if c.id == clip_id), None)
        if found is not None and project.media.get(found.media_id) is not None:
            return found
    candidates = []
    for clip in clips:
        media = project.media.get(clip.media_id)
        if media is None or not media.has_audio or clip.muted:
            continue
        music = not media.has_video or not project.timeline.is_video_track(clip.track)
        if music:
            candidates.append(clip)
    return max(candidates, key=lambda c: c.duration_us, default=None)


GROUP_TOLERANCE_US = 60_000


def _anchor_us(clip) -> float:
    """Temps de la séquence où tomberait le début du fichier : deux morceaux
    d'une même musique coupée (sans déplacement) ont le même."""

    return clip.timeline_start_us - clip.source_in_us * 100.0 / max(25.0, clip.speed_percent)


def music_group(project: Project, clip) -> list:
    """V1.3.0 : la musique coupée en plusieurs morceaux (coupe sans déplacement)
    reste une seule chanson : tous ses morceaux à la suite (avant, seul le plus
    long était écouté, et le début de la chanson manquait)."""

    group = []
    for other in project.timeline.clips:
        if other.media_id != clip.media_id or other.muted:
            continue
        if abs(float(other.speed_percent) - float(clip.speed_percent)) > 0.01:
            continue
        if abs(_anchor_us(other) - _anchor_us(clip)) > GROUP_TOLERANCE_US:
            continue
        group.append(other)
    return sorted(group or [clip], key=lambda c: c.timeline_start_us)


def music_span_us(project: Project, clip) -> tuple[int, int]:
    group = music_group(project, clip)
    return (min(c.timeline_start_us for c in group), max(c.timeline_end_us for c in group))


def lyrics_project(project: Project, clip_id: str | None = None) -> Project | None:
    clip = music_clip_for_lyrics(project, clip_id)
    if clip is None:
        return None
    ids = {c.id for c in music_group(project, clip)}
    copy = Project.from_dict(project.to_dict(include_sequences=False))
    timeline = copy.timeline
    kept = [c for c in timeline.clips if c.id in ids]
    for keep in kept:
        keep.muted = False
        keep.volume_db = 0.0
        keep.property_keyframes.pop("volume_db", None)
        keep.ducked_under_voice = False
        keep.audio_fade_in_us = keep.audio_fade_out_us = 0
    timeline.clips = sorted(kept, key=lambda c: c.timeline_start_us)
    timeline.transitions = []
    timeline.title_clips = []
    timeline.work_start_us = timeline.work_end_us = None
    copy.subtitles = []
    copy.subtitle_track.max_lines = 1
    copy.subtitle_track.max_words = 0
    return copy


def beat_period_us(beats_us: Sequence[int]) -> int:
    steps = [b - a for a, b in zip(beats_us, beats_us[1:]) if b > a]
    return int(statistics.median(steps)) if steps else 500_000


def _nearest(grid: Sequence[int], value: int) -> int | None:
    at = bisect.bisect_left(grid, value)
    near = [grid[i] for i in (at - 1, at) if 0 <= i < len(grid)]
    return min(near, key=lambda v: abs(v - value), default=None)


def _moved(cue: SubtitleCue, start_us: int, end_us: int) -> SubtitleCue:
    """Copie du sous-titre qui commence à ``start_us`` ; les mots suivent."""

    item = SubtitleCue.from_dict(cue.to_dict())
    delta = int(start_us) - int(cue.start_us)
    item.start_us, item.end_us = int(start_us), int(end_us)
    for word in item.words:
        word.start_us = max(0, int(word.start_us) + delta)
        word.end_us = max(word.start_us + 1, int(word.end_us) + delta)
    return item


def align_to_beats(cues: Sequence[SubtitleCue], beats_us: Sequence[int], *,
                   frame_us: int = 40_000, tolerance: float = 0.35,
                   max_shift_us: int = 250_000) -> list[SubtitleCue]:
    """Pose le début de chaque phrase sur un temps (à moins de ``tolerance`` temps)
    et sa fin sur un temps quand c'est possible. Jamais de chevauchement ; les
    phrases trop loin d'un temps gardent leur place."""

    grid = sorted({int(b) for b in beats_us if b >= 0})
    ordered = sorted((SubtitleCue.from_dict(c.to_dict()) for c in cues), key=lambda c: c.start_us)
    if len(grid) < 4 or not ordered:
        return ordered
    period = beat_period_us(grid)
    # Whisper date un chant à ~0,1-0,3 s près : on ne déplace pas plus que ça.
    reach = max(40_000, min(int(max_shift_us), int(period * tolerance)))
    frame = max(1, int(frame_us))

    def on_frame(value: int) -> int:
        # Comme les coupes du montage musique : l'image du temps, ou juste avant.
        return int((int(value) + 8_000) // frame) * frame

    result: list[SubtitleCue] = []
    for index, cue in enumerate(ordered):
        start, end = int(cue.start_us), int(cue.end_us)
        beat = _nearest(grid, start)
        if beat is not None and abs(beat - start) <= reach:
            start = beat
        start = on_frame(start)
        next_start = int(ordered[index + 1].start_us) if index + 1 < len(ordered) else None
        last_word = max((int(w.start_us) for w in cue.words), default=start)
        beat_end = _nearest(grid, end)
        if beat_end is not None and abs(beat_end - end) <= reach:
            floor = max(start + MIN_CUE_US, last_word + 120_000)
            if beat_end >= floor:
                end = beat_end
        end = on_frame(max(end, start + MIN_CUE_US))
        if next_start is not None:
            following = _nearest(grid, next_start)
            limit = on_frame(following if following is not None and abs(following - next_start) <= reach
                             else next_start)
            end = min(end, max(start + frame, limit - frame))
        if result and start < result[-1].end_us:
            previous = result[-1]
            if start - previous.start_us >= MIN_CUE_US:
                previous.end_us = start
            else:
                start = previous.end_us
        if end <= start:
            end = start + MIN_CUE_US
        result.append(_moved(cue, start, end))
    return result


__all__ = ["align_to_beats", "beat_period_us", "lyrics_project", "music_clip_for_lyrics"]
