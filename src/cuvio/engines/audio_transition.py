from __future__ import annotations

from dataclasses import dataclass

from cuvio.core.models import Project, TimelineClip, TimelineTransition
from cuvio.core.transitions import transition_cut_us


@dataclass(frozen=True, slots=True)
class AudioTransitionEnvelope:
    direction: str
    start_us: int
    end_us: int


def audio_transition_filters(project: Project, clip: TimelineClip) -> str:
    """Return smooth audio envelopes attached to a clip's video transitions.

    The picture transition is centred on the cut, but source audio is never
    extended beyond the edit point.  The outgoing sound therefore fades to
    silence before the cut and the incoming sound rises after it.  This avoids
    leaking the previous rush after the cut while also removing the hard audio
    discontinuity that made short transitions feel abrupt.
    """

    filters: list[str] = []
    for envelope in audio_transition_envelopes(project, clip):
        start = envelope.start_us / 1_000_000
        duration = max(1, envelope.end_us - envelope.start_us) / 1_000_000
        progress = f"clip((t-({start:.6f}))/{duration:.6f},0,1)"
        if envelope.direction == "out":
            gain = f"cos(({progress})*PI/2)"
        else:
            gain = f"sin(({progress})*PI/2)"
        filters.append(f"volume='{gain}':eval=frame")
    return "" if not filters else "," + ",".join(filters)


def audio_transition_envelopes(
    project: Project,
    clip: TimelineClip,
) -> tuple[AudioTransitionEnvelope, ...]:
    envelopes: list[AudioTransitionEnvelope] = []
    for transition in project.timeline.transitions:
        if clip.id not in {
            transition.outgoing_clip_id,
            transition.incoming_clip_id,
        }:
            continue
        cut = _audio_cut_us(project, transition)
        if cut is None:
            continue
        duration = max(1, int(transition.duration_us))
        left_span = duration // 2
        right_span = duration - left_span
        if clip.id == transition.outgoing_clip_id and left_span > 0:
            envelopes.append(
                AudioTransitionEnvelope(
                    "out",
                    cut - left_span - clip.timeline_start_us,
                    cut - clip.timeline_start_us,
                )
            )
        if clip.id == transition.incoming_clip_id and right_span > 0:
            envelopes.append(
                AudioTransitionEnvelope(
                    "in",
                    cut - clip.timeline_start_us,
                    cut + right_span - clip.timeline_start_us,
                )
            )
    return tuple(envelopes)


def _audio_cut_us(project: Project, transition: TimelineTransition) -> int | None:
    # A sliced live-preview project may intentionally omit the video-only
    # carrier on the other side of the cut.  preview_cut_us still records the
    # exact local cut and is authoritative for its audio envelope.
    if transition.preview_cut_us is not None:
        return int(transition.preview_cut_us)
    return transition_cut_us(project, transition)
