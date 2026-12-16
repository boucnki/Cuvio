"""Subtitles that follow the edit (V0.4.9.10).

A caption is « anchored » to the clip whose sound it transcribes: when that
clip is trimmed, cut, moved, sped up or deleted, the caption follows the same
words of the source media instead of staying at its old timeline time.

Nothing new is stored in the project: the link is recomputed from the clips
before and after each timeline edit.  Every time of a caption (start, end and
each Whisper word) is converted to « media + source time » with the old
clips, then back to a timeline time with the new clips.

* move / ripple / paste            → the caption moves with its clip;
* cut (split)                      → unchanged, both halves keep their words;
* trim                             → words cut away disappear from the caption;
  a caption entirely cut away is removed;
* delete                           → the captions of the clip are removed;
* speed                            → times are scaled with the clip;
* captions over no clip (gap, end) → untouched.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from typing import Iterable

from cuvio.core.models import SubtitleCue, SubtitleWord, TimelineClip

# A caption shorter than this after an edit is dropped.
MIN_CAPTION_US = 120_000
# Points of a caption landing further than this from its main clip (its
# other half went elsewhere) are left behind.
_NEIGHBOURHOOD_US = 1_500_000


@dataclass(frozen=True)
class _Clip:
    id: str
    media_id: str
    start: int
    end: int
    source_in: int
    source_out: int
    speed: float
    track: int
    audible: bool

    @classmethod
    def of(cls, clip: TimelineClip, media) -> "_Clip | None":
        if clip.is_freeze_frame:
            return None
        asset = media.get(clip.media_id) if media else None
        has_audio = bool(getattr(asset, "has_audio", True)) if asset is not None else True
        return cls(
            clip.id, clip.media_id, int(clip.timeline_start_us), int(clip.timeline_end_us),
            int(clip.source_in_us), int(clip.source_out_us),
            max(25.0, float(clip.speed_percent)) / 100.0, int(clip.track),
            has_audio and not clip.muted,
        )

    def to_source(self, time_us: int) -> float:
        return self.source_in + (time_us - self.start) * self.speed

    def to_timeline(self, source_us: float) -> int:
        return round(self.start + (source_us - self.source_in) / self.speed)

    def covers_source(self, source_us: float, slack: int = 0) -> bool:
        return self.source_in - slack <= source_us <= self.source_out + slack

    def same_as(self, other: "_Clip") -> bool:
        return (
            self.id == other.id and self.start == other.start
            and self.source_in == other.source_in and self.source_out == other.source_out
            and self.speed == other.speed
        )


def _clips(clips: Iterable[TimelineClip], media) -> list[_Clip]:
    result = []
    for clip in clips:
        item = _Clip.of(clip, media)
        if item is not None and item.end > item.start:
            result.append(item)
    return result


class _TimeIndex:
    """Clips sorted by timeline start, for « clips under [a, b) » lookups."""

    def __init__(self, clips: list[_Clip]) -> None:
        self.clips = sorted(clips, key=lambda c: c.start)
        self.starts = [c.start for c in self.clips]
        self.longest = max((c.end - c.start for c in self.clips), default=0)

    def overlapping(self, begin: int, end: int) -> list[_Clip]:
        first = bisect_left(self.starts, begin - self.longest - 1)
        last = bisect_right(self.starts, end)
        return [c for c in self.clips[first:last] if c.end > begin and c.start < end]


class _SourceIndex:
    """New clips per media, sorted by source start."""

    def __init__(self, clips: list[_Clip]) -> None:
        self.by_media: dict[str, tuple[list[_Clip], list[int], int]] = {}
        grouped: dict[str, list[_Clip]] = {}
        for clip in clips:
            grouped.setdefault(clip.media_id, []).append(clip)
        for media_id, items in grouped.items():
            items.sort(key=lambda c: c.source_in)
            longest = max(c.source_out - c.source_in for c in items)
            self.by_media[media_id] = (items, [c.source_in for c in items], longest)

    def covering(self, media_id: str, source: float) -> list[_Clip]:
        entry = self.by_media.get(media_id)
        if entry is None:
            return []
        items, starts, longest = entry
        first = bisect_left(starts, source - longest - 1)
        last = bisect_right(starts, source)
        return [c for c in items[first:last] if c.covers_source(source)]


def _anchor(cue: SubtitleCue, clips: list[_Clip]) -> _Clip | None:
    """The clip whose sound this caption most likely transcribes."""

    best, best_key = None, None
    for clip in clips:
        overlap = min(cue.end_us, clip.end) - max(cue.start_us, clip.start)
        if overlap <= 0:
            continue
        key = (clip.audible, overlap, -clip.track)
        if best_key is None or key > best_key:
            best, best_key = clip, key
    return best


def _old_clip_for(time_us: int, anchor: _Clip, near: list[_Clip]) -> _Clip:
    """Old clip under ``time_us``, the anchor first (same sound)."""

    if anchor.start <= time_us <= anchor.end:
        return anchor
    for clip in near:
        if clip.media_id == anchor.media_id and clip.start <= time_us < clip.end:
            return clip
    return anchor  # a little outside the clip: extrapolate with it


def _new_place(media_id: str, source: float, origin: _Clip, index: _SourceIndex):
    """(new clip, timeline time) of a media instant, or None if cut away."""

    candidates = index.covering(media_id, source)
    candidates.sort(key=lambda c: c.id != origin.id)
    for clip in candidates:
        return clip, clip.to_timeline(source)
    return None


def relink_subtitles(
    old_clips: Iterable[TimelineClip],
    new_clips: Iterable[TimelineClip],
    cues: list[SubtitleCue],
    media=None,
    *,
    join_words=None,
) -> tuple[list[SubtitleCue], dict[str, int]]:
    """Captions after a timeline edit, and a small report of what changed."""

    before = _clips(old_clips, media)
    after = _clips(new_clips, media)
    after_by_id = {clip.id: clip for clip in after}
    old_index = _TimeIndex(before)
    new_sources = _SourceIndex(after)
    report = {"moved": 0, "trimmed": 0, "removed": 0}
    result: list[SubtitleCue] = []
    for cue in cues:
        near_old = old_index.overlapping(cue.start_us - 1, cue.end_us + 1)
        anchor = _anchor(cue, near_old)
        if anchor is None:
            result.append(cue)  # over no clip: nothing to follow
            continue
        if all(
            c.id in after_by_id and c.same_as(after_by_id[c.id])
            for c in near_old if c.media_id == anchor.media_id
        ):
            result.append(cue)  # its clips did not change
            continue

        def place(time_us: int):
            old = _old_clip_for(time_us, anchor, near_old)
            source = old.to_source(time_us)
            return _new_place(old.media_id, source, old, new_sources)

        word_places = [(word, place(word.start_us), place(word.end_us)) for word in cue.words]
        start_place, end_place = place(cue.start_us), place(cue.end_us)
        landed = [p for p in [start_place, end_place] if p is not None]
        landed += [p for _w, a, b in word_places for p in (a, b) if p is not None]
        if not landed:
            report["removed"] += 1
            continue
        # The new clip that received most of the caption leads.
        counts: dict[str, int] = {}
        for clip, _time in landed:
            counts[clip.id] = counts.get(clip.id, 0) + 1
        lead = after_by_id[max(counts, key=lambda key: counts[key])]

        def near(placed) -> bool:
            if placed is None:
                return False
            clip, time_us = placed
            return clip.id == lead.id or (
                lead.start - _NEIGHBOURHOOD_US <= time_us <= lead.end + _NEIGHBOURHOOD_US
            )

        kept_words = [
            SubtitleWord(word.text, a[1], max(a[1] + 1_000, b[1]), word.probability)
            for word, a, b in word_places if near(a) and near(b)
        ]
        times = [p[1] for p in (start_place, end_place) if near(p)]
        times += [t for w in kept_words for t in (w.start_us, w.end_us)]
        if not times:
            report["removed"] += 1
            continue
        start = start_place[1] if near(start_place) else min(times)
        end = end_place[1] if near(end_place) else max(times)
        start = max(0, min(start, min(times)))
        end = max(end, max(times))
        # Clamp to the lead clip when the edges were cut away (trim).
        if not near(start_place):
            start = max(start, lead.start)
        if not near(end_place):
            end = min(end, lead.end)
        if end - start < MIN_CAPTION_US:
            report["removed"] += 1
            continue
        text = cue.text
        words = kept_words
        if cue.words and len(kept_words) < len(cue.words):
            if not kept_words:
                report["removed"] += 1
                continue
            if cue.words_match_text() and join_words is not None:
                text = join_words([word.text for word in kept_words])
            report["trimmed"] += 1
        elif start != cue.start_us or end != cue.end_us:
            report["moved"] += 1
        result.append(SubtitleCue(start, end, text, id=cue.id, words=words, look=dict(cue.look),
                                  speaker=cue.speaker))
    result.sort(key=lambda c: (c.start_us, c.end_us))
    # Two captions pushed onto each other: the earlier one gives way.
    for current, following in zip(result, result[1:]):
        if current.end_us > following.start_us > current.start_us:
            current.end_us = following.start_us
    return result, report


__all__ = ["MIN_CAPTION_US", "relink_subtitles"]
