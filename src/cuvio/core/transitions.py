from __future__ import annotations

from dataclasses import dataclass

from cuvio.core.models import Project, TimelineClip, TimelineTransition
from cuvio.core.models.transition import (
    DEFAULT_TRANSITION_DURATION_US,
    FIXED_TRANSITION_DURATIONS_US,
    MAX_TRANSITION_DURATION_US,
    MIN_TRANSITION_DURATION_US,
    TRANSITION_KINDS,
    default_transition_alignment,
)
from cuvio.core.transition_studio import studio_transition_ids
from cuvio.core.transition_package import package_transition_ids, transition_package
from cuvio.core.xfade_catalog import XFADE_KINDS
from cuvio.core.transition_contract import (
    SourceTimePolicy,
    transition_temporal_contract,
)


# V0.20 : les fondus, glissements et poussée passent par le catalogue FFmpeg
# (XFADE_TRANSITIONS) : ils ne figurent plus dans les familles d'avant.
XFADE_TRANSITIONS = XFADE_KINDS
SPATIAL_TRANSITIONS = frozenset({
    "circle_reveal",
})
DYNAMIC_MOVEMENT_TRANSITIONS = frozenset({
    "whip_pan", "zoom_in_out", "motion_pop", "unfold", "spiral",
})
PACKAGE_TRANSITIONS = frozenset(package_transition_ids())
# A V0.4.5.22 package may intentionally reuse a historical Transition Studio
# identifier.  Once a native package exists, keep that id out of the legacy
# Studio input/renderer paths so it cannot be decoded twice.
STUDIO_TRANSITIONS = frozenset(
    identifier for identifier in studio_transition_ids()
    if identifier not in PACKAGE_TRANSITIONS
)
MOVEMENT_TRANSITIONS = frozenset({"slide", *DYNAMIC_MOVEMENT_TRANSITIONS})
ZOOM_TRANSITIONS = frozenset({"zoom_soft", "zoom_impact", "zoom_out_soft"})
CUT_BRIDGE_TRANSITIONS = frozenset({"zoom_soft", "zoom_impact", "lens_blur"})
OVERLAY_TRANSITIONS = frozenset({"flash_bloom", "light_sweep", "light_leak"})
COMPOSITE_EFFECT_TRANSITIONS = frozenset({"blur_dissolve"})
CENTERED_HANDLE_TRANSITIONS = frozenset()
SIGNATURE_CROSSFADE_TRANSITIONS = frozenset({"blur_dissolve"})
PROCEDURAL_TRANSITIONS = frozenset({"cinema_shutter"})
HANDLE_TRANSITIONS = frozenset({
    *SPATIAL_TRANSITIONS,
    "zoom_out_soft",
    *SIGNATURE_CROSSFADE_TRANSITIONS,
    *MOVEMENT_TRANSITIONS,
    *STUDIO_TRANSITIONS,
})
# Transitions that hand one moving source to another must never invent motion by
# cloning a boundary video frame.  The exact handle requirement is resolved
# from the temporal contract below: authored HOLD_FIRST/HOLD_LAST policies
# (notably the Mouse Bite scene) remain valid, while ordinary TIMELINE sources
# require real preroll/postroll.  This distinction fixes the historical
# "image qui se répète" artefact without breaking signature transitions whose
# design intentionally holds a frame.
DUAL_SOURCE_CONTINUITY_MODES = frozenset({"opacity_mix", "matte_handoff", "v2_package"})
MATTE_TRANSITIONS = frozenset({"fade_black", "fade_white"})
TRANSITION_MIME_TYPE = "application/x-cuvio-transition"


def transition_compositing_mode(kind: str) -> str:
    """Return the visual contract used to cross an edit.

    This explicit boundary prevents new recipes from silently inheriting the
    classic opacity dissolve. A transition author must choose whether the
    source is mixed, optically transformed, covered by light, or revealed by
    a matte/movement program.
    """

    value = str(kind)
    if value in XFADE_TRANSITIONS:
        return "xfade"
    if value in PACKAGE_TRANSITIONS or transition_package(value) is not None:
        return "v2_package"
    if value in {"blur_dissolve"}:
        return "opacity_mix"
    if value in CUT_BRIDGE_TRANSITIONS:
        return "optical_bridge"
    if value in OVERLAY_TRANSITIONS:
        return "light_overlay"
    if value in PROCEDURAL_TRANSITIONS | MATTE_TRANSITIONS:
        return "effect_overlay"
    if value in (
        SPATIAL_TRANSITIONS
        | MOVEMENT_TRANSITIONS
        | STUDIO_TRANSITIONS
        | {"zoom_out_soft"}
    ):
        return "matte_handoff"
    return "unsupported"


@dataclass(frozen=True, slots=True)
class TransitionInputSpec:
    transition_id: str
    role: str
    media_id: str
    source_path: str
    source_start_us: int
    source_duration_us: int
    timeline_span_us: int
    pad_before_us: int = 0
    pad_after_us: int = 0
    hold_frame: bool = False

    @property
    def stream_key(self) -> str:
        return transition_stream_key(self.transition_id, self.role)


def transition_stream_key(transition_id: str, role: str) -> str:
    return f"{transition_id}:{role}"


def transition_adjacency_tolerance_us(project: Project) -> int:
    """Largest invisible edit-point rounding gap accepted for transitions.

    Cuvio stores integer microseconds while source media and the sequence can
    use slightly different rational frame rates.  Two clips snapped to the
    same *visible* sequence cut can therefore differ by a few milliseconds.
    Half a sequence frame is the strict upper bound: a larger gap represents
    an actual timeline interval and must remain visible/invalid for a
    transition.
    """
    fps_n = max(1, int(project.settings.fps_numerator))
    fps_d = max(1, int(project.settings.fps_denominator))
    return max(1, round(500_000 * fps_d / fps_n))


def transition_cut_us(project: Project, transition: TimelineTransition) -> int | None:
    left = clip_by_id(project, transition.outgoing_clip_id)
    right = clip_by_id(project, transition.incoming_clip_id)
    if left is None or right is None:
        return None
    if left.track != right.track or not project.timeline.is_video_track(left.track):
        return None
    if transition.preview_cut_us is not None:
        return int(transition.preview_cut_us)
    gap_us = int(right.timeline_start_us) - int(left.timeline_end_us)
    # Source-frame snapping and sequence-frame snapping can differ by a few
    # milliseconds (notably 30.0505 fps phone footage in a 30 fps sequence).
    # Accept only an unrepresentable sub-frame gap; larger real gaps remain
    # invalid and must never be hidden by a transition.
    tolerance_us = transition_adjacency_tolerance_us(project)
    if abs(gap_us) > tolerance_us:
        return None
    return int(left.timeline_end_us)


def transition_window_us(project: Project, transition: TimelineTransition) -> tuple[int, int] | None:
    cut = transition_cut_us(project, transition)
    if cut is None:
        return None
    duration = max(MIN_TRANSITION_DURATION_US, int(transition.duration_us))
    alignment = resolved_transition_alignment(project, transition)
    if alignment == "before":
        return cut - duration, cut
    if alignment == "after":
        return cut, cut + duration
    left = duration // 2
    return cut - left, cut + (duration - left)


def transition_render_window_us(
    project: Project, transition: TimelineTransition
) -> tuple[int, int] | None:
    """Return the actual interval in which the transition modifies pixels.

    The interval follows the saved alignment. Styled transitions default to a
    single post-cut withdrawal so the incoming rush keeps moving normally.
    """

    return transition_window_us(project, transition)


def effective_transition_alignment(transition: TimelineTransition) -> str:
    alignment = str(getattr(transition, "alignment", ""))
    if transition.kind in XFADE_TRANSITIONS:
        return alignment if alignment in {"before", "center", "after"} else "center"
    if alignment not in {"before", "center", "after"}:
        alignment = default_transition_alignment(transition.kind)
    contract = transition_temporal_contract(transition.kind, alignment)
    if contract.renderer_contract != "legacy_adapter":
        return contract.alignment
    # Optical bridges and light overlays are authored around the edit point.
    # They hide or transform the hard source change instead of fading one clip
    # over the other, so moving them to only one side would expose the cut.
    if transition.kind in CUT_BRIDGE_TRANSITIONS | OVERLAY_TRANSITIONS:
        return "center"
    # A centred movement effect previously required two animations and could
    # visibly restart at the edit. Keep that unsafe state out of the renderer.
    if (
        alignment == "center"
        and transition.kind in HANDLE_TRANSITIONS
        and transition.kind not in CENTERED_HANDLE_TRANSITIONS
    ):
        return "after"
    return alignment


def _source_handle_capacity_us(
    project: Project, clip: TimelineClip, *, before: bool
) -> int:
    """Real timeline time available outside a clip's source interval.

    A still image or an authored freeze-frame is genuinely static, so holding
    it does not create a repeated-*video*-frame artefact.  A video clip may
    only expose pictures that physically exist before ``source_in`` or after
    ``source_out``.
    """

    media = project.media.get(clip.media_id)
    if media is None or not media.has_video:
        return 0
    if media.is_image or clip.is_freeze_frame:
        return MAX_TRANSITION_DURATION_US
    source_us = (
        max(0, int(clip.source_in_us))
        if before
        else max(0, int(media.duration_us) - int(clip.source_out_us))
    )
    return min(
        MAX_TRANSITION_DURATION_US,
        max(0, int(clip.source_to_timeline_offset_us(source_us))),
    )


def _supported_alignments_for_kind(kind: str) -> tuple[str, ...]:
    if kind in XFADE_TRANSITIONS:
        return ("before", "center", "after")
    package = transition_package(kind)
    if package is not None:
        return tuple(str(value) for value in package.alignments)
    if kind in {"fade_black", "fade_white"}:
        return ("before", "center", "after")
    if kind in CUT_BRIDGE_TRANSITIONS | OVERLAY_TRANSITIONS:
        return ("center",)
    if kind in HANDLE_TRANSITIONS:
        return ("before", "after")
    return (default_transition_alignment(kind),)


def _requires_continuous_sources(kind: str) -> bool:
    return transition_compositing_mode(kind) in DUAL_SOURCE_CONTINUITY_MODES


def transition_alignment_capacity_us(
    project: Project,
    kind: str,
    outgoing: TimelineClip,
    incoming: TimelineClip,
    alignment: str,
) -> int:
    """Maximum transition duration without synthetic repeated video frames.

    A still image/freeze frame may be held indefinitely because it is authored
    as a static source.  For moving video, any side sampled outside its trimmed
    interval must have real physical source handles unless the temporal contract
    explicitly asks for HOLD_FIRST/HOLD_LAST.
    """

    if kind not in TRANSITION_KINDS:
        return 0
    if outgoing.track != incoming.track or not project.timeline.is_video_track(outgoing.track):
        return 0
    gap_us = int(incoming.timeline_start_us) - int(outgoing.timeline_end_us)
    if abs(gap_us) > transition_adjacency_tolerance_us(project):
        return 0
    if outgoing.media_id not in project.media or incoming.media_id not in project.media:
        return 0

    alignment = str(alignment)
    supported = _supported_alignments_for_kind(kind)
    if alignment not in supported:
        return 0

    if kind in XFADE_TRANSITIONS:
        # V0.20 : pas besoin de marge dans la prise : s'il manque des images,
        # on fige la première de B ou la dernière de A (comme Premiere). La
        # transition doit seulement tenir dans les deux plans.
        if alignment == "before":
            capacity = outgoing.duration_us
        elif alignment == "after":
            capacity = incoming.duration_us
        else:
            capacity = 2 * min(outgoing.duration_us, incoming.duration_us)
        return max(0, min(MAX_TRANSITION_DURATION_US, int(capacity)))

    # Effects that do not continuously mix/reveal both sources can use the
    # existing clip pictures without asking the decoder for hidden handles.
    if not _requires_continuous_sources(kind):
        return max(
            0,
            min(MAX_TRANSITION_DURATION_US, 2 * outgoing.duration_us, 2 * incoming.duration_us),
        )

    contract = transition_temporal_contract(kind, alignment)
    incoming_preroll = _source_handle_capacity_us(project, incoming, before=True)
    outgoing_postroll = _source_handle_capacity_us(project, outgoing, before=False)

    if alignment == "before":
        capacity = min(MAX_TRANSITION_DURATION_US, outgoing.duration_us)
        if contract.incoming_video is SourceTimePolicy.TIMELINE:
            capacity = min(capacity, incoming_preroll)
        return max(0, int(capacity))

    if alignment == "after":
        capacity = min(MAX_TRANSITION_DURATION_US, incoming.duration_us)
        if contract.outgoing_video is SourceTimePolicy.TIMELINE:
            capacity = min(capacity, outgoing_postroll)
        return max(0, int(capacity))

    # Centred effects consume half the duration on either side of the edit.
    half = min(outgoing.duration_us, incoming.duration_us)
    if contract.incoming_video is SourceTimePolicy.TIMELINE:
        half = min(half, incoming_preroll)
    if contract.outgoing_video is SourceTimePolicy.TIMELINE:
        half = min(half, outgoing_postroll)
    return max(0, min(MAX_TRANSITION_DURATION_US, 2 * max(0, int(half))))

def choose_nonrepeating_alignment(
    project: Project,
    kind: str,
    outgoing: TimelineClip,
    incoming: TimelineClip,
    requested_alignment: str,
    duration_us: int,
) -> str:
    """Resolve a centred transition to a side containing real source frames.

    If a centred dissolve/package starts at the physical first frame of B (or
    ends at the physical last frame of A), the former renderer cloned that
    boundary image for half the effect.  Prefer ``after``/``before`` when one
    side owns sufficient handles.  If no side can fit, the duration validator
    will report a useful maximum instead of silently repeating a frame.
    """

    requested = str(requested_alignment)
    if requested not in {"before", "center", "after"}:
        requested = default_transition_alignment(kind)
    if not _requires_continuous_sources(kind):
        return requested

    supported = _supported_alignments_for_kind(kind)
    if requested not in supported:
        requested = default_transition_alignment(kind)
        if requested not in supported:
            requested = supported[0]

    needed = max(MIN_TRANSITION_DURATION_US, int(duration_us))
    capacities = {
        key: transition_alignment_capacity_us(project, kind, outgoing, incoming, key)
        for key in supported
    }
    if capacities.get(requested, 0) >= needed:
        return requested
    # Prefer after, then before, then center when the requested alignment cannot
    # be rendered from real frames.  "after" keeps the incoming clip playing at
    # its natural timeline start and was the least surprising replacement in
    # user tests.  Unsupported alignments are never invented.
    for key in ("after", "before", "center"):
        if key in capacities and capacities[key] >= needed:
            return key
    return max(capacities, key=lambda key: capacities[key])


def resolved_transition_alignment(
    project: Project, transition: TimelineTransition
) -> str:
    """Project-aware effective alignment shared by preview and export."""

    alignment = effective_transition_alignment(transition)
    outgoing = clip_by_id(project, transition.outgoing_clip_id)
    incoming = clip_by_id(project, transition.incoming_clip_id)
    if outgoing is None or incoming is None:
        return alignment
    return choose_nonrepeating_alignment(
        project,
        transition.kind,
        outgoing,
        incoming,
        alignment,
        transition.duration_us,
    )


def transition_capacity_us(
    project: Project,
    kind: str,
    outgoing: TimelineClip,
    incoming: TimelineClip,
    alignment: str | None = None,
) -> int:
    return transition_alignment_capacity_us(
        project,
        kind,
        outgoing,
        incoming,
        alignment or default_transition_alignment(kind),
    )


def normalized_transition_duration(
    project: Project,
    kind: str,
    outgoing: TimelineClip,
    incoming: TimelineClip,
    requested_us: int | None,
    alignment: str | None = None,
) -> tuple[int, int]:
    requested = int(
        FIXED_TRANSITION_DURATIONS_US.get(
            str(kind), requested_us or DEFAULT_TRANSITION_DURATION_US
        )
    )
    requested = max(MIN_TRANSITION_DURATION_US, min(MAX_TRANSITION_DURATION_US, requested))
    capacity = transition_capacity_us(
        project,
        kind,
        outgoing,
        incoming,
        alignment or default_transition_alignment(kind),
    )
    return min(requested, capacity), capacity


def transition_input_specs(project: Project) -> list[TransitionInputSpec]:
    specs: list[TransitionInputSpec] = []
    for transition in project.timeline.transitions:
        if transition.kind in XFADE_TRANSITIONS:
            specs.extend(xfade_input_specs(project, transition))
            continue
        if transition.kind not in HANDLE_TRANSITIONS:
            continue
        left = clip_by_id(project, transition.outgoing_clip_id)
        incoming = clip_by_id(project, transition.incoming_clip_id)
        if left is None or incoming is None:
            continue
        duration = max(0, int(transition.duration_us))
        if duration <= 0:
            continue
        alignment = resolved_transition_alignment(project, transition)
        contract = transition_temporal_contract(transition.kind, alignment)
        if contract.incoming_video is SourceTimePolicy.HOLD_FIRST:
            spec = _transition_held_boundary_spec(
                transition.id, "incoming", project, incoming, duration,
                hold_first=True,
            )
            if spec is not None:
                specs.append(spec)
            continue
        if transition.kind in MOVEMENT_TRANSITIONS or transition.kind in STUDIO_TRANSITIONS:
            # The clip already visible on the timeline is branched directly
            # from the composited track by the renderer. Decoding it again as
            # a fourth input caused a one-frame phase mismatch at non-integer
            # frame rates when the procedural overlay ended.
            role = "incoming" if alignment == "before" else "outgoing"
            clip = incoming if role == "incoming" else left
            spec = _transition_side_spec(
                transition.id, role, project, clip, duration
            )
            if spec is not None:
                specs.append(spec)
            continue
        centered = (
            alignment == "center"
            and transition.kind in CENTERED_HANDLE_TRANSITIONS
        )
        if not centered:
            role = "incoming" if alignment == "before" else "outgoing"
            clip = incoming if role == "incoming" else left
            spec = _transition_side_spec(
                transition.id, role, project, clip, duration
            )
            if spec is not None:
                specs.append(spec)
            continue
        left_span = duration // 2
        right_span = duration - left_span
        incoming_spec = _transition_side_spec(
            transition.id, "incoming", project, incoming, left_span
        )
        outgoing_spec = _transition_side_spec(
            transition.id, "outgoing", project, left, right_span
        )
        if incoming_spec is not None:
            specs.append(incoming_spec)
        if outgoing_spec is not None:
            specs.append(outgoing_spec)
    return specs


def xfade_window_us(project: Project, transition: TimelineTransition) -> tuple[int, int, int] | None:
    """(début, coupe, fin) de la fenêtre d'une transition V0.20."""

    cut = transition_cut_us(project, transition)
    window = transition_window_us(project, transition)
    if cut is None or window is None:
        return None
    return window[0], cut, window[1]


_BLEND_MODES = frozenset({"xfade", "expr", "matte", "luma", "ink", "tear", "brush", "tiles",
                          "smoke", "ripple", "textreveal", "logoreveal"})


def is_through_edit(project: Project, left, right) -> bool:
    """Coupe à l'intérieur d'un même plan : B reprend exactement là où A
    s'arrête (même média, même vitesse). Les deux côtés d'un fondu ou d'un
    volet y montrent alors la même image."""

    if left is None or right is None or left.media_id != right.media_id:
        return False
    if left.is_freeze_frame or right.is_freeze_frame:
        return False
    media = project.media.get(left.media_id)
    if media is None or media.is_image:
        return False
    if abs(float(left.speed_percent) - float(right.speed_percent)) > 0.01:
        return False
    frame = max(1, round(1_000_000 * max(1, media.fps_denominator) / max(1, media.fps_numerator)))
    return abs(int(right.source_in_us) - int(left.source_out_us)) <= frame


def blends_identical_sides(project: Project, transition: TimelineTransition) -> bool:
    """Vrai quand la transition fond deux côtés identiques (coupe dans un
    même plan) : fondus, volets et formes y sont presque invisibles."""

    from cuvio.core.xfade_catalog import XFADE_CATALOG

    item = XFADE_CATALOG.get(transition.kind)
    if item is None or item.mode not in _BLEND_MODES:
        return False
    return is_through_edit(project, clip_by_id(project, transition.outgoing_clip_id),
                           clip_by_id(project, transition.incoming_clip_id))


def xfade_input_specs(project: Project, transition: TimelineTransition) -> list[TransitionInputSpec]:
    """Les deux côtés d'une transition V0.20, chacun sur toute la fenêtre :
    A (qui part) au-delà de sa fin, B (qui arrive) avant son début. Les images
    qui manquent dans la prise sont figées (première ou dernière)."""

    left = clip_by_id(project, transition.outgoing_clip_id)
    right = clip_by_id(project, transition.incoming_clip_id)
    window = xfade_window_us(project, transition)
    if left is None or right is None or window is None:
        return []
    start, cut, end = window
    span = max(1, end - start)
    # Coupe dans un même plan : au-delà de la coupe, les deux côtés liraient
    # les mêmes images et un fondu / volet serait invisible. On fige alors
    # chaque côté sur sa propre image de coupe (comme sans poignées).
    own_frames = blends_identical_sides(project, transition)
    out: list[TransitionInputSpec] = []
    for role, clip, before_us in (("outgoing", left, cut - start), ("incoming", right, cut - start)):
        media = project.media.get(clip.media_id)
        if media is None or not media.has_video:
            continue
        if media.is_image or clip.is_freeze_frame:
            out.append(TransitionInputSpec(
                transition.id, role, media.id, media.source_path,
                max(0, clip.freeze_source_us if clip.is_freeze_frame else 0),
                max(1, clip.timeline_to_source_offset_us(span)), span, hold_frame=True))
            continue
        # temps de la source au début de la fenêtre
        if role == "outgoing":
            anchor = int(clip.source_out_us) - clip.timeline_to_source_offset_us(before_us)
        else:
            anchor = int(clip.source_in_us) - clip.timeline_to_source_offset_us(before_us)
        wanted = max(1, clip.timeline_to_source_offset_us(span))
        floor = int(clip.source_in_us) if own_frames and role == "incoming" else 0
        source_start = max(floor, anchor)
        pad_before = clip.source_to_timeline_offset_us(source_start - anchor) if anchor < floor else 0
        media_end = int(media.duration_us) if media.duration_us else source_start + wanted
        if own_frames and role == "outgoing":
            media_end = min(media_end, int(clip.source_out_us))
        available = max(0, min(anchor + wanted, media_end) - source_start)
        frame = max(1, round(1_000_000 * max(1, media.fps_denominator)
                             / max(1, media.fps_numerator)))
        if available < frame:
            # rien de lisible dans la fenêtre : la première / dernière image
            source_start = max(0, min(media_end - frame, source_start))
            available = frame
        covered = clip.source_to_timeline_offset_us(available)
        pad_after = max(0, span - pad_before - covered)
        out.append(TransitionInputSpec(
            transition.id, role, media.id, media.source_path, int(source_start),
            int(available), span, pad_before_us=int(pad_before), pad_after_us=int(pad_after)))
    return out if len(out) == 2 else []


def _transition_held_boundary_spec(
    transition_id: str,
    role: str,
    project: Project,
    clip: TimelineClip,
    timeline_span_us: int,
    *,
    hold_first: bool,
) -> TransitionInputSpec | None:
    """Decode one explicit boundary frame for a V2 held source.

    This differs from missing-handle padding: a held frame is an authored
    timing choice and remains held even when the rush has abundant preroll.
    """

    media = project.media.get(clip.media_id)
    if media is None or not media.has_video or timeline_span_us <= 0:
        return None
    frame_source_us = max(
        1,
        round(1_000_000 * max(1, media.fps_denominator) / max(1, media.fps_numerator)),
    )
    if media.is_image or clip.is_freeze_frame:
        source_start_us = max(
            0, clip.freeze_source_us if clip.is_freeze_frame else 0
        )
    elif hold_first:
        source_start_us = max(0, clip.source_in_us)
    else:
        source_start_us = max(0, clip.source_out_us - frame_source_us)
    return TransitionInputSpec(
        transition_id=transition_id,
        role=role,
        media_id=media.id,
        source_path=media.source_path,
        source_start_us=source_start_us,
        source_duration_us=frame_source_us,
        timeline_span_us=timeline_span_us,
        hold_frame=True,
    )


def _transition_side_spec(
    transition_id: str,
    role: str,
    project: Project,
    clip: TimelineClip,
    timeline_span_us: int,
) -> TransitionInputSpec | None:
    media = project.media.get(clip.media_id)
    if media is None or not media.has_video or timeline_span_us <= 0:
        return None
    if media.is_image or clip.is_freeze_frame:
        return TransitionInputSpec(
            transition_id=transition_id,
            role=role,
            media_id=media.id,
            source_path=media.source_path,
            source_start_us=max(0, clip.freeze_source_us if clip.is_freeze_frame else 0),
            source_duration_us=max(1, clip.timeline_to_source_offset_us(timeline_span_us)),
            timeline_span_us=timeline_span_us,
            hold_frame=True,
        )

    requested_source_us = max(1, clip.timeline_to_source_offset_us(timeline_span_us))
    frame_source_us = max(
        1,
        round(1_000_000 * max(1, media.fps_denominator) / max(1, media.fps_numerator)),
    )
    if role == "incoming":
        available_source_us = min(requested_source_us, max(0, clip.source_in_us))
        available_timeline_us = (
            clip.source_to_timeline_offset_us(available_source_us)
            if available_source_us > 0 else 0
        )
        if available_timeline_us < timeline_span_us:
            # Never synthesize preroll by cloning B's first video frame.  If an
            # old project contains an impossible transition the renderer simply
            # omits this auxiliary stream, yielding the hard-cut fallback.
            return None
        return TransitionInputSpec(
            transition_id, role, media.id, media.source_path,
            clip.source_in_us - available_source_us,
            available_source_us,
            timeline_span_us,
        )

    available_after_us = min(
        requested_source_us,
        max(0, int(media.duration_us) - clip.source_out_us),
    )
    available_timeline_us = (
        clip.source_to_timeline_offset_us(available_after_us)
        if available_after_us > 0 else 0
    )
    if available_timeline_us < timeline_span_us:
        # Same rule on A's postroll: no implicit last-frame hold for moving
        # video.  Static images/freezes were handled above and remain legal.
        return None
    return TransitionInputSpec(
        transition_id, role, media.id, media.source_path,
        clip.source_out_us,
        available_after_us,
        timeline_span_us,
    )


def clip_by_id(project: Project, clip_id: str) -> TimelineClip | None:
    index = project.timeline.clip_index(str(clip_id))
    return project.timeline.clips[index] if index >= 0 else None
