"""Fast read index for playback queries on large timelines."""
from __future__ import annotations

from bisect import bisect_right

from cuvio.core.models.timeline import Timeline


class TimelineIndex:
    def __init__(self, timeline: Timeline) -> None:
        self.timeline = timeline
        self.duration_us = timeline.duration_us
        self._tracks: dict[int, tuple[list[int], list[tuple], list[int]]] = {}
        for track in timeline.video_track_ids:
            rows = sorted(
                (
                    clip.timeline_start_us,
                    original_index,
                    clip.timeline_end_us,
                    clip,
                )
                for original_index, clip in enumerate(timeline.clips)
                if clip.track == track
            )
            maximum = 0
            prefix_max_ends: list[int] = []
            for row in rows:
                maximum = max(maximum, row[2])
                prefix_max_ends.append(maximum)
            self._tracks[track] = (
                [row[0] for row in rows],
                rows,
                prefix_max_ends,
            )

    def video_clip_at(self, position_us: int, track: int):
        if (
            position_us < 0
            or track not in self._tracks
            or not self.timeline.is_video_enabled(track)
        ):
            return None
        starts, rows, prefix_max_ends = self._tracks[track]
        index = bisect_right(starts, position_us) - 1
        match = None
        while index >= 0 and prefix_max_ends[index] > position_us:
            row = rows[index]
            if (
                row[0] <= position_us < row[2]
                and (match is None or row[1] < match[1])
            ):
                match = row
            index -= 1
        return match[3] if match is not None else None
