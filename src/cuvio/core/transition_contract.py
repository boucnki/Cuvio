from __future__ import annotations

"""Temporal contract shared by every transition renderer.

The legacy renderer inferred source timing from the FFmpeg graph that happened
to implement an effect.  That made timing a side effect of composition: adding
a sprite or changing an overlay could start the incoming rush early.  Version
2 makes the timeline contract explicit before any renderer is selected.
"""

from dataclasses import dataclass
from enum import Enum


TRANSITION_CONTRACT_SCHEMA_VERSION = 2


def canonical_transition_frame_count(
    duration_us: int, fps_numerator: int, fps_denominator: int
) -> int:
    """Return the one canonical number of frames in a transition window.

    A transition occupies a half-open timeline interval [start, end).  Older
    V2 paths used ``round(duration * fps) + 1`` so they emitted an extra
    endpoint frame.  Depending on the decoder this frame either duplicated the
    last picture or restarted an image source.  V0.4.5.22 uses one half-open
    frame program everywhere: ceil(duration * fps), while still mapping the
    *last* emitted frame to progress 1.0 for exact visual endpoints.
    """

    duration = max(1, int(duration_us))
    numerator = max(1, int(fps_numerator))
    denominator = max(1, int(fps_denominator))
    scale = 1_000_000 * denominator
    # integer ceil(duration * numerator / scale)
    return max(2, (duration * numerator + scale - 1) // scale)


def canonical_transition_frame_index(
    offset_us: int, duration_us: int, fps_numerator: int, fps_denominator: int
) -> int:
    """Map a timeline offset to a stable frame index without nearest rounding.

    Flooring makes every timeline instant belong to exactly one frame bucket.
    It avoids the old forward/backward oscillation around half-frame boundaries
    during seeks and therefore prevents decoder reopen/repeat artefacts.
    """

    numerator = max(1, int(fps_numerator))
    denominator = max(1, int(fps_denominator))
    scale = 1_000_000 * denominator
    count = canonical_transition_frame_count(
        duration_us, numerator, denominator
    )
    index = max(0, int(offset_us)) * numerator // scale
    return max(0, min(count - 1, int(index)))


def canonical_transition_progress(frame_index: int, frame_count: int) -> float:
    count = max(2, int(frame_count))
    index = max(0, min(count - 1, int(frame_index)))
    return index / (count - 1)


def canonical_transition_frame_time_us(
    frame_index: int, fps_numerator: int, fps_denominator: int
) -> int:
    numerator = max(1, int(fps_numerator))
    denominator = max(1, int(fps_denominator))
    index = max(0, int(frame_index))
    # Use ceil, not nearest rounding.  With a floor-based inverse mapper, a
    # rounded timestamp such as 33_333 us at 30 fps still belongs to bucket 0
    # (33_333*30 < 1_000_000), which duplicates frame 0 and skips frame 1.
    # Ceil gives each canonical frame the first integer microsecond that maps
    # back to its own bucket, making index -> time -> index an identity.
    scale = 1_000_000 * denominator
    return (index * scale + numerator - 1) // numerator


class SourceTimePolicy(str, Enum):
    """How a transition samples one of its two source pictures."""

    TIMELINE = "timeline"
    HOLD_FIRST = "hold_first"
    HOLD_LAST = "hold_last"


class AudioTimePolicy(str, Enum):
    """When a source's audio is allowed to enter the program."""

    FOLLOW_EDIT = "follow_edit"
    FADE_TO_EDIT = "fade_to_edit"
    FADE_FROM_EDIT = "fade_from_edit"
    MUTED = "muted"


@dataclass(frozen=True, slots=True)
class TransitionWindow:
    start_us: int
    cut_us: int
    end_us: int

    @property
    def duration_us(self) -> int:
        return max(1, self.end_us - self.start_us)

    def contains(self, timeline_us: int) -> bool:
        return self.start_us <= int(timeline_us) < self.end_us


@dataclass(frozen=True, slots=True)
class TransitionFrameState:
    frame_index: int
    frame_count: int
    timeline_us: int
    progress: float
    outgoing_policy: SourceTimePolicy
    incoming_policy: SourceTimePolicy

    @property
    def is_first(self) -> bool:
        return self.frame_index == 0

    @property
    def is_last(self) -> bool:
        return self.frame_index == self.frame_count - 1


@dataclass(frozen=True, slots=True)
class TransitionTemporalContract:
    """Renderer-independent timing and endpoint rules for one transition."""

    kind: str
    alignment: str
    outgoing_video: SourceTimePolicy
    incoming_video: SourceTimePolicy
    outgoing_audio: AudioTimePolicy
    incoming_audio: AudioTimePolicy
    renderer_contract: str
    fixed_duration_us: int | None = None
    exact_endpoints: bool = True
    schema_version: int = TRANSITION_CONTRACT_SCHEMA_VERSION

    def window(self, cut_us: int, duration_us: int) -> TransitionWindow:
        duration = max(1, int(self.fixed_duration_us or duration_us))
        cut = int(cut_us)
        if self.alignment == "before":
            return TransitionWindow(cut - duration, cut, cut)
        if self.alignment == "after":
            return TransitionWindow(cut, cut, cut + duration)
        left = duration // 2
        return TransitionWindow(cut - left, cut, cut + duration - left)

    def frame_states(
        self,
        cut_us: int,
        duration_us: int,
        fps_numerator: int,
        fps_denominator: int,
    ) -> tuple[TransitionFrameState, ...]:
        """Return the canonical finite frame program, including both endpoints.

        FFmpeg streams normally stop strictly before their declared duration.
        Mapping the last emitted frame to progress 1 is therefore an explicit
        contract, not something individual effects may approximate.
        """

        window = self.window(cut_us, duration_us)
        numerator = max(1, int(fps_numerator))
        denominator = max(1, int(fps_denominator))
        count = canonical_transition_frame_count(
            window.duration_us, numerator, denominator
        )
        states: list[TransitionFrameState] = []
        for index in range(count):
            progress = canonical_transition_progress(index, count)
            states.append(
                TransitionFrameState(
                    frame_index=index,
                    frame_count=count,
                    timeline_us=(
                        window.start_us
                        + canonical_transition_frame_time_us(
                            index, numerator, denominator
                        )
                    ),
                    progress=progress,
                    outgoing_policy=self.outgoing_video,
                    incoming_policy=self.incoming_video,
                )
            )
        return tuple(states)


def transition_temporal_contract(
    kind: str,
    requested_alignment: str = "after",
) -> TransitionTemporalContract:
    """Resolve the V2 contract before choosing an implementation.

    Most V0.4.5 effects are temporarily represented by a legacy adapter.  The
    two first migrated effects deliberately exercise different requirements:
    Lens Blur owns one continuous optical output, while Mouse Bite owns the
    interval *before* the edit and reveals a held first frame of source B.
    """

    value = str(kind)
    alignment = (
        str(requested_alignment)
        if str(requested_alignment) in {"before", "center", "after"}
        else "after"
    )
    if value == "studio_mouse_bite":
        return TransitionTemporalContract(
            kind=value,
            alignment="before",
            outgoing_video=SourceTimePolicy.TIMELINE,
            incoming_video=SourceTimePolicy.HOLD_FIRST,
            outgoing_audio=AudioTimePolicy.FADE_TO_EDIT,
            incoming_audio=AudioTimePolicy.FOLLOW_EDIT,
            renderer_contract="matte_scene_v2",
            fixed_duration_us=1_600_000,
        )
    if value == "lens_blur":
        return TransitionTemporalContract(
            kind=value,
            alignment="center",
            outgoing_video=SourceTimePolicy.TIMELINE,
            incoming_video=SourceTimePolicy.TIMELINE,
            outgoing_audio=AudioTimePolicy.FADE_TO_EDIT,
            incoming_audio=AudioTimePolicy.FADE_FROM_EDIT,
            renderer_contract="single_output_optical_v2",
        )
    return TransitionTemporalContract(
        kind=value,
        alignment=alignment,
        outgoing_video=SourceTimePolicy.TIMELINE,
        incoming_video=SourceTimePolicy.TIMELINE,
        outgoing_audio=AudioTimePolicy.FADE_TO_EDIT,
        incoming_audio=AudioTimePolicy.FADE_FROM_EDIT,
        renderer_contract="legacy_adapter",
    )
