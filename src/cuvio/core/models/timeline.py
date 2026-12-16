from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .clip import TimelineClip
from .track import TrackState
from .transition import TimelineTransition
from .title import TitleClip

# Track ids 0 and 1 are kept for V1/V2 so every pre-V0.4.4.3 project opens
# without remapping. Additional video tracks use negative ids (V3=-1,
# V4=-2, ...), which keeps the long-standing audio ids (A1=2, A2=3, A3=4)
# stable as well.
AUDIO_TRACK_FIRST = 2
MAX_AUDIO_TRACKS = 3
DEFAULT_VIDEO_TRACKS = 2
MAX_VIDEO_TRACKS = 8


def video_track_id(number: int) -> int:
    number = max(1, int(number))
    if number == 1:
        return 0
    if number == 2:
        return 1
    return -(number - 2)


def video_track_number(track: int) -> int | None:
    track = int(track)
    if track == 0:
        return 1
    if track == 1:
        return 2
    if track < 0:
        return 2 - track
    return None


def is_video_track(track: int) -> bool:
    return video_track_number(track) is not None


def _optional_us(value: Any) -> int | None:
    try:
        return None if value is None else max(0, int(value))
    except (TypeError, ValueError):
        return None


def _us_list(value) -> list[int]:
    if not isinstance(value, list):
        return []
    out = []
    for item in value:
        try:
            out.append(int(item))
        except (TypeError, ValueError):
            continue
    return sorted(set(v for v in out if v >= 0))


@dataclass(slots=True)
class Timeline:
    clips: list[TimelineClip] = field(default_factory=list)
    transitions: list[TimelineTransition] = field(default_factory=list)
    title_clips: list[TitleClip] = field(default_factory=list)
    video_track_count: int = DEFAULT_VIDEO_TRACKS
    audio_track_count: int = 1
    track_states: dict[int, TrackState] = field(
        default_factory=lambda: {0: TrackState(), 1: TrackState(), 2: TrackState()}
    )
    # V0.6.2: work area (« espace de travail »), None = not set on that side.
    work_start_us: int | None = None
    work_end_us: int | None = None
    # V0.15.2 : temps de la musique (montage musique) ; ``beat_strong_us`` =
    # premiers temps des mesures. Sert à l'affichage et à l'aimant.
    beat_grid_us: list[int] = field(default_factory=list)
    # V0.19.0 : séquence multicam : {"angles": [{media_id, name, start_us, confidence,
    # method}], "audio": {"media_id", "start_us"} | None}. Vide : séquence ordinaire.
    multicam: dict = field(default_factory=dict)
    beat_strong_us: list[int] = field(default_factory=list)

    @property
    def work_area(self) -> tuple[int, int] | None:
        """Effective (start, end) of the work area, or None when not set."""

        if self.work_start_us is None and self.work_end_us is None:
            return None
        total = self.duration_us
        start = max(0, int(self.work_start_us or 0))
        end = int(self.work_end_us) if self.work_end_us is not None else total
        end = min(end, total)
        if end - start < 1:
            return None
        return start, end

    def __post_init__(self) -> None:
        self.video_track_count = max(
            1,
            min(MAX_VIDEO_TRACKS, int(self.video_track_count)),
        )
        self.audio_track_count = max(
            1,
            min(MAX_AUDIO_TRACKS, int(self.audio_track_count)),
        )
        for track in self.active_track_ids:
            self.track_state(track)
        for title in self.title_clips:
            if self.is_video_track(title.track):
                self.track_state(title.track).graphic = True

    @property
    def video_track_ids(self) -> tuple[int, ...]:
        """Video tracks from bottom to top: V1, V2, V3..."""
        return tuple(video_track_id(number) for number in range(1, self.video_track_count + 1))

    @property
    def audio_track_ids(self) -> tuple[int, ...]:
        return tuple(
            range(AUDIO_TRACK_FIRST, AUDIO_TRACK_FIRST + self.audio_track_count)
        )

    @property
    def active_track_ids(self) -> tuple[int, ...]:
        return (*self.video_track_ids, *self.audio_track_ids)

    @property
    def display_track_ids(self) -> tuple[int, ...]:
        """Top-to-bottom order used by the timeline UI."""
        return (*reversed(self.video_track_ids), *self.audio_track_ids)

    def has_track(self, track: int) -> bool:
        return int(track) in self.active_track_ids

    def is_video_track(self, track: int) -> bool:
        return int(track) in self.video_track_ids

    def video_track_number(self, track: int) -> int | None:
        if not self.is_video_track(track):
            return None
        return video_track_number(track)

    def track_label(self, track: int, *, long: bool = False) -> str:
        track = int(track)
        number = self.video_track_number(track)
        if number is not None:
            if long:
                state = self.track_state(track)
                if state.graphic:
                    return f"V{number} Graphique"
                if number == 1:
                    return "V1 Principal"
                return f"V{number} Vidéo"
            return f"V{number}"
        if track in self.audio_track_ids:
            number = track - AUDIO_TRACK_FIRST + 1
            return f"A{number} Audio" if long else f"A{number}"
        return str(track)

    @property
    def duration_us(self) -> int:
        if not self.clips and not self.title_clips:
            return 0
        return max(
            (clip.timeline_end_us for clip in [*self.clips, *self.title_clips]),
            default=0,
        )

    def clip_at(self, position_us: int) -> TimelineClip | None:
        if position_us < 0:
            return None
        # Preview the uppermost visible video track first.
        for track in reversed(self.video_track_ids):
            clip = self.video_clip_at(position_us, track)
            if clip is not None:
                return clip
        return None

    def video_clip_at(
        self,
        position_us: int,
        track: int,
    ) -> TimelineClip | None:
        if position_us < 0 or not self.is_video_track(track):
            return None
        if not self.is_video_enabled(track):
            return None
        return next(
            (
                clip
                for clip in self.clips
                if clip.track == track
                and clip.timeline_start_us <= position_us < clip.timeline_end_us
            ),
            None,
        )

    def sorted_clips(self) -> list[TimelineClip]:
        display_index = {track: index for index, track in enumerate(self.active_track_ids)}
        return sorted(
            self.clips,
            key=lambda clip: (
                display_index.get(clip.track, 999),
                clip.timeline_start_us,
                clip.id,
            ),
        )

    def sorted_title_clips(self) -> list[TitleClip]:
        display_index = {track: index for index, track in enumerate(self.video_track_ids)}
        return sorted(
            self.title_clips,
            key=lambda clip: (
                display_index.get(clip.track, 999),
                clip.timeline_start_us,
                clip.id,
            ),
        )

    def title_clip_index(self, title_id: str) -> int:
        for index, title in enumerate(self.title_clips):
            if title.id == str(title_id):
                return index
        return -1

    def gaps(self) -> list[tuple[int, int]]:
        gaps: list[tuple[int, int]] = []
        cursor = 0
        for clip in sorted(
            (clip for clip in self.clips if clip.track == self.video_track_ids[0]),
            key=lambda item: (item.timeline_start_us, item.id),
        ):
            if clip.timeline_start_us > cursor:
                gaps.append((cursor, clip.timeline_start_us))
            cursor = max(cursor, clip.timeline_end_us)
        return gaps

    def clip_index(self, clip_id: str) -> int:
        for index, clip in enumerate(self.clips):
            if clip.id == clip_id:
                return index
        return -1

    def transition_index(self, transition_id: str) -> int:
        for index, transition in enumerate(self.transitions):
            if transition.id == str(transition_id):
                return index
        return -1

    def transition_for_cut(self, outgoing_clip_id: str, incoming_clip_id: str) -> TimelineTransition | None:
        return next(
            (
                item
                for item in self.transitions
                if item.outgoing_clip_id == str(outgoing_clip_id)
                and item.incoming_clip_id == str(incoming_clip_id)
            ),
            None,
        )

    def adjacent_video_cuts(
        self, track: int | None = None, *, tolerance_us: int = 0
    ) -> list[tuple[int, TimelineClip, TimelineClip]]:
        """Return edit points between consecutive video clips.

        ``tolerance_us`` is intentionally opt-in. The timeline model keeps exact
        adjacency as its default invariant, while UI/transition workflows may
        accept a sub-frame rounding gap introduced when a source FPS (for
        example 30.0505) differs slightly from the sequence FPS (30.0). Such a
        gap has no representable sequence frame and must not make a visible cut
        impossible to select.
        """
        cuts: list[tuple[int, TimelineClip, TimelineClip]] = []
        tolerance = max(0, int(tolerance_us))
        tracks = self.video_track_ids if track is None else (int(track),)
        for track_id in tracks:
            if not self.is_video_track(track_id):
                continue
            clips = sorted(
                (clip for clip in self.clips if clip.track == track_id),
                key=lambda item: (item.timeline_start_us, item.id),
            )
            for left, right in zip(clips, clips[1:]):
                gap_us = int(right.timeline_start_us) - int(left.timeline_end_us)
                if abs(gap_us) <= tolerance:
                    cuts.append((left.timeline_end_us, left, right))
        return cuts

    def track_state(self, track: int) -> TrackState:
        track = int(track)
        if track not in self.track_states:
            self.track_states[track] = TrackState()
        return self.track_states[track]

    def is_video_enabled(self, track: int) -> bool:
        if not self.is_video_track(track):
            return False
        state = self.track_state(track)
        if not state.visible:
            return False
        solo_tracks = {
            key
            for key in self.video_track_ids
            if self.track_state(key).solo
        }
        return not solo_tracks or track in solo_tracks

    def is_audio_enabled(self, track: int) -> bool:
        state = self.track_state(track)
        if state.muted:
            return False
        solo_tracks = {
            key
            for key, value in self.track_states.items()
            if key in self.active_track_ids and value.solo
        }
        return not solo_tracks or track in solo_tracks

    def shifted_track(self, track: int, slot_delta: int) -> int | None:
        """Shift within the current video or audio family, never across it."""
        track = int(track)
        group = self.video_track_ids if self.is_video_track(track) else self.audio_track_ids
        if track not in group:
            return None
        index = group.index(track) + int(slot_delta)
        if not 0 <= index < len(group):
            return None
        return group[index]

    def to_dict(self) -> dict[str, Any]:
        extra: dict[str, Any] = {}
        if self.work_start_us is not None:
            extra["work_start_us"] = int(self.work_start_us)
        if self.work_end_us is not None:
            extra["work_end_us"] = int(self.work_end_us)
        if self.beat_grid_us:
            extra["beat_grid_us"] = [int(v) for v in self.beat_grid_us]
        if self.beat_strong_us:
            extra["beat_strong_us"] = [int(v) for v in self.beat_strong_us]
        if self.multicam:
            import copy as _copy

            extra["multicam"] = _copy.deepcopy(self.multicam)
        return {
            **extra,
            "clips": [clip.to_dict() for clip in self.clips],
            "transitions": [item.to_dict() for item in self.transitions],
            "title_clips": [title.to_dict() for title in self.title_clips],
            "video_track_count": self.video_track_count,
            "audio_track_count": self.audio_track_count,
            "track_states": {
                str(track): self.track_state(track).to_dict()
                for track in self.active_track_ids
            },
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Timeline:
        states_data = data.get("track_states", {})
        clips = [TimelineClip.from_dict(item) for item in data.get("clips", [])]
        transitions = [
            TimelineTransition.from_dict(item)
            for item in data.get("transitions", [])
            if isinstance(item, dict)
        ]
        raw_title_clips = data.get("title_clips", [])
        if not isinstance(raw_title_clips, list) or any(
            not isinstance(item, dict) for item in raw_title_clips
        ):
            raise ValueError("La liste des clips titre est invalide.")
        titles = [TitleClip.from_dict(item) for item in raw_title_clips]

        explicit_video_count = data.get("video_track_count")
        inferred_video_numbers = [
            int(explicit_video_count)
            if explicit_video_count is not None
            else DEFAULT_VIDEO_TRACKS
        ]
        for clip in clips:
            number = video_track_number(clip.track)
            if number is not None:
                inferred_video_numbers.append(number)
        for title in titles:
            number = video_track_number(title.track)
            if number is not None:
                inferred_video_numbers.append(number)
        for raw_track in states_data:
            if str(raw_track).lstrip("-").isdigit():
                number = video_track_number(int(raw_track))
                if number is not None:
                    inferred_video_numbers.append(number)
        video_track_count = max(1, min(MAX_VIDEO_TRACKS, max(inferred_video_numbers)))

        inferred_audio_count = max(
            [
                int(data.get("audio_track_count", 1)),
                *(
                    clip.track - AUDIO_TRACK_FIRST + 1
                    for clip in clips
                    if clip.track >= AUDIO_TRACK_FIRST
                ),
                *(
                    int(track) - AUDIO_TRACK_FIRST + 1
                    for track in states_data
                    if str(track).lstrip("-").isdigit()
                    and int(track) >= AUDIO_TRACK_FIRST
                ),
            ]
        )
        audio_track_count = max(1, min(MAX_AUDIO_TRACKS, inferred_audio_count))
        video_ids = tuple(video_track_id(number) for number in range(1, video_track_count + 1))
        audio_ids = tuple(range(AUDIO_TRACK_FIRST, AUDIO_TRACK_FIRST + audio_track_count))
        active_tracks = (*video_ids, *audio_ids)
        return cls(
            clips=clips,
            transitions=transitions,
            title_clips=titles,
            video_track_count=video_track_count,
            audio_track_count=audio_track_count,
            work_start_us=_optional_us(data.get("work_start_us")),
            work_end_us=_optional_us(data.get("work_end_us")),
            beat_grid_us=_us_list(data.get("beat_grid_us")),
            beat_strong_us=_us_list(data.get("beat_strong_us")),
            multicam=dict(data.get("multicam") or {}) if isinstance(data.get("multicam"), dict)
            else {},
            track_states={
                track: TrackState.from_dict(states_data.get(str(track), {}))
                for track in active_tracks
            },
        )
