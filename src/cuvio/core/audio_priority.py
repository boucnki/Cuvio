from __future__ import annotations

from cuvio.core.audio import MIN_VOLUME_DB
from cuvio.core.models import Project, TimelineClip


def clip_has_audible_audio(project: Project, clip: TimelineClip) -> bool:
    """Return whether a clip can win the video-audio priority at playback time."""

    media = project.media.get(clip.media_id)
    return bool(
        media is not None
        and media.has_audio
        and not clip.muted
        and clip.volume_db > MIN_VOLUME_DB
        and project.timeline.is_audio_enabled(clip.track)
    )


def dominant_video_audio_clip_at(
    project: Project,
    position_us: int,
) -> TimelineClip | None:
    """Pick the highest audible video clip; dedicated audio tracks are separate."""

    for track in (1, 0):
        clip = project.timeline.video_clip_at(position_us, track)
        if clip is not None and clip_has_audible_audio(project, clip):
            if track == 1 and clip.keep_lower_audio:
                continue
            return clip
    return None


def lower_video_audio_suppression_ranges(
    project: Project,
    clip: TimelineClip,
) -> list[tuple[int, int]]:
    """Return local ranges where an audible V2 clip must replace a V1 clip."""

    if clip.track != 0 or not clip_has_audible_audio(project, clip):
        return []
    ranges: list[tuple[int, int]] = []
    for upper in project.timeline.clips:
        if upper.track != 1 or not clip_has_audible_audio(project, upper):
            continue
        if upper.keep_lower_audio:  # V0.10.7.1 : « Les deux sons »
            continue
        start = max(clip.timeline_start_us, upper.timeline_start_us)
        end = min(clip.timeline_end_us, upper.timeline_end_us)
        if start < end:
            ranges.append(
                (start - clip.timeline_start_us, end - clip.timeline_start_us)
            )
    return _merge_ranges(ranges)


def _merge_ranges(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
    merged: list[list[int]] = []
    for start, end in sorted(ranges):
        if not merged or start > merged[-1][1]:
            merged.append([start, end])
        else:
            merged[-1][1] = max(merged[-1][1], end)
    return [(start, end) for start, end in merged]
