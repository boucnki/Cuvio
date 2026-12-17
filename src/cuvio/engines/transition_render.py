from __future__ import annotations

from copy import deepcopy
from math import ceil, cos, hypot, radians, sin
from pathlib import Path

from cuvio.core.models import Project, TimelineClip, TimelineTransition
from cuvio.core.transitions import (
    CENTERED_HANDLE_TRANSITIONS,
    COMPOSITE_EFFECT_TRANSITIONS,
    DYNAMIC_MOVEMENT_TRANSITIONS,
    HANDLE_TRANSITIONS,
    MOVEMENT_TRANSITIONS,
    MATTE_TRANSITIONS,
    PROCEDURAL_TRANSITIONS,
    SPATIAL_TRANSITIONS,
    STUDIO_TRANSITIONS,
    clip_by_id,
    effective_transition_alignment,
    resolved_transition_alignment,
    transition_cut_us,
    transition_compositing_mode,
    transition_input_specs,
    transition_render_window_us,
    transition_stream_key,
    XFADE_TRANSITIONS,
    xfade_window_us,
)
from cuvio.core.transition_recipes import movement_direction, normalize_recipe_parameters
from cuvio.engines.clip_effect_filters import apply_clip_effects
from cuvio.engines.render_plan import apply_clip_visual_plan, overlay_filter, static_frame_chain, still_working_size
from cuvio.engines.visual_effects import cropped_source_size
from cuvio.engines.keyframe_expression import fitted_media_size
from cuvio.engines.transition_clock import ProceduralRenderWindow
from cuvio.core.transition_studio import bundled_transition_directory, studio_recipe
from cuvio.engines.transition_studio_render import outgoing_alpha_expression
from cuvio.core.transition_contract import (
    SourceTimePolicy,
    transition_temporal_contract,
)

# V0.9.0 : mêmes réglages que le lecteur (voir live_preview_service).
PREVIEW_SCALE_FLAGS = "bilinear+accurate_rnd+full_chroma_int"


def append_track_transitions(
    filters: list[str],
    current_video: str,
    project: Project,
    *,
    track: int,
    width: int,
    height: int,
    fps: str,
    transition_input_indices: dict[str, int],
    package_input_indices: dict[str, int] | None = None,
    namespace_prefix: str,
    preview: bool,
) -> tuple[str, int]:
    """Overlay transitions for one video track on top of that track's clips.

    The two proven dissolves remain centred on the cut. Styled and movement
    transitions run once over their full duration on the selected side of the
    edit, so no second carrier or animation can restart at the cut.
    Missing rush handles are never synthesized for moving video; the transition
    is realigned to usable source handles or falls back cleanly. Colour
    fades are also centred and keep a short fully opaque plateau at the cut.
    Keeping the operation inside the track loop means higher V tracks still
    composite above a transition on a lower track.
    """

    serial = 0
    specs_by_key = {spec.stream_key: spec for spec in transition_input_specs(project)}
    for transition in project.timeline.transitions:
        left = clip_by_id(project, transition.outgoing_clip_id)
        incoming = clip_by_id(project, transition.incoming_clip_id)
        if left is None or incoming is None or left.track != int(track):
            continue
        cut = transition_cut_us(project, transition)
        if cut is None:
            continue
        duration = max(1, int(transition.duration_us))
        compositing_mode = transition_compositing_mode(transition.kind)

        if transition.kind in XFADE_TRANSITIONS:
            current_video, serial = _append_xfade_transition(
                filters, current_video, project, transition, left, incoming,
                specs_by_key=specs_by_key, transition_input_indices=transition_input_indices,
                width=width, height=height, fps=fps, namespace_prefix=namespace_prefix,
                serial=serial, preview=preview,
            )
            continue

        if compositing_mode == "v2_package":
            input_index = (package_input_indices or {}).get(transition.id)
            window = transition_render_window_us(project, transition)
            if input_index is None or window is None:
                # Missing/invalid packages deliberately remain a clean hard cut.
                continue
            window_start, _window_end = window
            render_window = ProceduralRenderWindow.from_ffmpeg(
                window_start,
                duration,
                fps,
                preview_origin_us=transition.preview_origin_us,
            )
            label = f"pkg{namespace_prefix}{serial}"
            filters.append(
                # Trim on the project frame lattice, not at an arbitrary
                # fractional second.  Otherwise a seek at 1.760 s could drop
                # frame zero from a transition beginning at 1.750 s while the
                # full export still presents it at 1.760 s.
                f"[{input_index}:v:0]trim=start_frame={render_window.phase_frames},"
                f"setpts=PTS-STARTPTS+{render_window.placement_us / 1_000_000:.6f}/TB,"
                f"scale={width}:{height}:flags={PREVIEW_SCALE_FLAGS if preview else 'bicubic'},"
                f"setsar=1,format=rgba[{label}]"
            )
            output = f"pkgmix{namespace_prefix}{serial}"
            filters.append(overlay_filter(current_video, label, output, "0", "0"))
            current_video = output
            serial += 1
            continue

        if compositing_mode == "optical_bridge":
            current_video, serial = _append_cut_bridge_transition(
                filters,
                current_video,
                transition,
                cut=cut,
                duration=duration,
                width=width,
                height=height,
                fps=fps,
                namespace_prefix=namespace_prefix,
                serial=serial,
            )
            continue

        if compositing_mode == "light_overlay":
            current_video, serial = _append_signature_overlay(
                filters,
                current_video,
                transition,
                cut=cut,
                duration=duration,
                width=width,
                height=height,
                fps=fps,
                namespace_prefix=namespace_prefix,
                serial=serial,
                alignment="center",
            )
            continue

        if transition.kind in STUDIO_TRANSITIONS:
            current_video, serial = _append_studio_transition(
                filters,
                current_video,
                project,
                transition,
                left,
                incoming,
                specs_by_key=specs_by_key,
                transition_input_indices=transition_input_indices,
                cut=cut,
                duration=duration,
                width=width,
                height=height,
                fps=fps,
                namespace_prefix=namespace_prefix,
                serial=serial,
                preview=preview,
            )
            continue

        if transition.kind in DYNAMIC_MOVEMENT_TRANSITIONS:
            current_video, serial = _append_dynamic_transition(
                filters,
                current_video,
                project,
                transition,
                left,
                incoming,
                specs_by_key=specs_by_key,
                transition_input_indices=transition_input_indices,
                cut=cut,
                duration=duration,
                width=width,
                height=height,
                fps=fps,
                namespace_prefix=namespace_prefix,
                serial=serial,
                preview=preview,
            )
            continue

        if transition.kind in MOVEMENT_TRANSITIONS:
            current_video, serial = _append_movement_transition(
                filters,
                current_video,
                project,
                transition,
                left,
                incoming,
                specs_by_key=specs_by_key,
                transition_input_indices=transition_input_indices,
                cut=cut,
                duration=duration,
                width=width,
                height=height,
                fps=fps,
                namespace_prefix=namespace_prefix,
                serial=serial,
                preview=preview,
            )
            continue

        if transition.kind == "zoom_out_soft":
            current_video, serial = _append_zoom_out_transition(
                filters,
                current_video,
                project,
                transition,
                left,
                incoming,
                specs_by_key=specs_by_key,
                transition_input_indices=transition_input_indices,
                cut=cut,
                duration=duration,
                width=width,
                height=height,
                fps=fps,
                namespace_prefix=namespace_prefix,
                serial=serial,
                preview=preview,
            )
            continue

        if transition.kind in HANDLE_TRANSITIONS:
            alignment = resolved_transition_alignment(project, transition)
            centered = (
                alignment == "center"
                and transition.kind in CENTERED_HANDLE_TRANSITIONS
            )
            if centered:
                left_span = duration // 2
                right_span = duration - left_span
                sides = (
                    ("incoming", incoming, left_span, cut - left_span, "in"),
                    ("outgoing", left, right_span, cut, "out"),
                )
            else:
                before = alignment == "before"
                sides = ((
                    "incoming" if before else "outgoing",
                    incoming if before else left,
                    duration,
                    cut - duration if before else cut,
                    "in" if before else "out",
                ),)
            for role, side_clip, span_us, stream_start_us, fade_direction in sides:
                key = transition_stream_key(transition.id, role)
                spec = specs_by_key.get(key)
                input_index = transition_input_indices.get(key)
                media = project.media.get(side_clip.media_id)
                if spec is None or input_index is None or media is None or span_us <= 0:
                    continue
                reference_us = (
                    side_clip.timeline_start_us
                    if role == "incoming"
                    else max(side_clip.timeline_start_us, side_clip.timeline_end_us - 1)
                )
                local = _static_transition_clip(side_clip, reference_us)
                source_label = f"{input_index}:v:0"
                if spec.hold_frame:
                    chain = static_frame_chain(
                        source_label,
                        media,
                        duration_us=span_us,
                        fps=fps,
                        start_seconds="0",
                        working_size=(
                            still_working_size(media, local, width, height)
                            if media.is_image
                            else None
                        ),
                    )
                else:
                    chain = [
                        f"[{source_label}]trim=start=0:duration={spec.source_duration_us / 1_000_000:.6f}",
                        f"setpts=(PTS-STARTPTS)/{side_clip.speed_percent / 100.0:.9f}",
                    ]
                chain = apply_clip_visual_plan(
                    filters,
                    chain,
                    local,
                    media,
                    namespace=f"{namespace_prefix}_transition_{serial}",
                    time_expression="0",
                )
                chain.extend(
                    _static_transform_filters(
                        local,
                        media,
                        width,
                        height,
                        preview=preview,
                        transition_scale=None,
                    )
                )
                # V0.10.0 : effets du clip (intensité figée) pendant la transition.
                chain = apply_clip_effects(
                    filters, chain, local, out_width=width, out_height=height,
                    namespace=f"{namespace_prefix}_tfx_{serial}",
                    media=media,
                )
                chain.append(f"fps={fps}")
                if not spec.hold_frame and (spec.pad_before_us or spec.pad_after_us):
                    chain.append(
                        "tpad=start_mode=clone:stop_mode=clone:"
                        f"start_duration={spec.pad_before_us / 1_000_000:.6f}:"
                        f"stop_duration={spec.pad_after_us / 1_000_000:.6f}"
                    )
                    chain.extend(
                        [f"trim=duration={span_us / 1_000_000:.6f}", "setpts=PTS-STARTPTS"]
                    )
                if transition.kind in SPATIAL_TRANSITIONS:
                    chain.append(
                        (_spatial_alpha_filter(
                            transition.kind, fade_direction, span_us
                        ) if centered else _one_sided_spatial_alpha_filter(
                            transition.kind, fade_direction, span_us,
                            easing=transition.easing,
                        ))
                    )
                else:
                    chain.append(
                        (_transition_alpha_filter(
                            transition.kind, fade_direction, span_us
                        ) if centered else _one_sided_alpha_filter(
                            fade_direction, span_us
                        ))
                    )
                label = f"trv{namespace_prefix}{serial}"
                if centered:
                    # The two classic centred dissolves deliberately quantize
                    # their opposite source handles on one shared frame clock.
                    # This preserves their proven seek/export parity.
                    stream_offset = (
                        "+"
                        f"{_transition_stream_offset_ticks(transition, stream_start_us, fps)}"
                    )
                else:
                    # One-sided reveals sit on top of the ordinary incoming
                    # timeline. They must use that clip's exact seconds/TB
                    # placement or a fractional preview origin can expose one
                    # incoming frame before restoring the outgoing carrier.
                    stream_offset = _exact_timeline_offset_expression(
                        stream_start_us
                    )
                chain.append(f"setpts=PTS{stream_offset}[{label}]")
                filters.append(",".join(chain))
                next_label = f"trmix{namespace_prefix}{serial}"
                x, y = _position_expressions(local, project, width, height, preview)
                filters.append(overlay_filter(current_video, label, next_label, x, y))
                current_video = next_label
                serial += 1
            if transition.kind in COMPOSITE_EFFECT_TRANSITIONS:
                current_video, serial = _append_composite_transition_effect(
                    filters,
                    current_video,
                    transition,
                    cut=cut,
                    duration=duration,
                    width=width,
                    height=height,
                    fps=fps,
                    namespace_prefix=namespace_prefix,
                    serial=serial,
                    alignment=alignment,
                )
            continue

        if transition.kind in PROCEDURAL_TRANSITIONS:
            current_video, serial = _append_signature_overlay(
                filters,
                current_video,
                transition,
                cut=cut,
                duration=duration,
                width=width,
                height=height,
                fps=fps,
                namespace_prefix=namespace_prefix,
                serial=serial,
                alignment=resolved_transition_alignment(project, transition),
            )
            continue

        if transition.kind in MATTE_TRANSITIONS:
            alignment = resolved_transition_alignment(project, transition)
            left_span = duration // 2
            start = _effect_start_us(cut, duration, alignment)
            # As for crossfades, preserve the transition's complete local PTS
            # (including negative values in a seeked preview slice).
            stream_start = start
            color = "white" if transition.kind == "fade_white" else "black"
            frame_us = _frame_duration_us(fps)
            hold = min(duration // 2, max(frame_us * 2, duration // 10))
            ramp_total = max(2, duration - hold)
            first = max(1, ramp_total // 2)
            second = max(1, ramp_total - first)
            label = f"trv{namespace_prefix}{serial}"
            chain = [
                f"color=c={color}@1:s={width}x{height}:r={fps}:d={duration / 1_000_000:.6f}",
                "format=rgba",
            ]
            if alignment == "center":
                chain.append(_matte_alpha_filter(first, hold, second))
            else:
                direction = "in" if alignment == "before" else "out"
                chain.append(_one_sided_alpha_filter(direction, duration))
            stream_ticks = _transition_stream_offset_ticks(
                transition, stream_start, fps
            )
            chain.append(f"setpts=PTS+{stream_ticks}[{label}]")
            filters.append(",".join(chain))
            next_label = f"trmix{namespace_prefix}{serial}"
            filters.append(
                overlay_filter(current_video, label, next_label, "0", "0")
            )
            current_video = next_label
            serial += 1
    return current_video, serial


def _xfade_side_chain(
    filters: list[str],
    project: Project,
    side_clip: TimelineClip,
    role: str,
    spec,
    input_index: int,
    *,
    width: int,
    height: int,
    fps: str,
    namespace: str,
    preview: bool,
) -> list[str] | None:
    """Un côté d'une transition V0.20 : le plan tel qu'il est sur la timeline
    (réglages, recadrage, effets figés), images manquantes figées."""

    media = project.media.get(side_clip.media_id)
    if media is None:
        return None
    reference_us = (
        side_clip.timeline_start_us
        if role == "incoming"
        else max(side_clip.timeline_start_us, side_clip.timeline_end_us - 1)
    )
    local = _static_transition_clip(side_clip, reference_us)
    span_us = spec.timeline_span_us
    source_label = f"{input_index}:v:0"
    if spec.hold_frame:
        chain = static_frame_chain(
            source_label, media, duration_us=span_us, fps=fps, start_seconds="0",
            working_size=(still_working_size(media, local, width, height)
                          if media.is_image else None),
        )
    else:
        chain = [
            f"[{source_label}]trim=start=0:duration={spec.source_duration_us / 1_000_000:.6f}",
            f"setpts=(PTS-STARTPTS)/{side_clip.speed_percent / 100.0:.9f}",
        ]
    chain = apply_clip_visual_plan(filters, chain, local, media, namespace=namespace,
                                   time_expression="0")
    chain.extend(_static_transform_filters(local, media, width, height, preview=preview))
    chain = apply_clip_effects(filters, chain, local, out_width=width, out_height=height,
                               namespace=f"{namespace}fx", media=media)
    chain.append(f"fps={fps}")
    if not spec.hold_frame:
        chain.append(
            "tpad=start_mode=clone:stop_mode=clone:"
            f"start_duration={spec.pad_before_us / 1_000_000:.6f}:"
            f"stop_duration={(spec.pad_after_us + 200_000) / 1_000_000:.6f}"
        )
    chain.extend([f"trim=duration={span_us / 1_000_000:.6f}", "setpts=PTS-STARTPTS"])
    return chain, local


def _subject_matte(filters, project, clip, spec, *, width, height, fps, span_us, name,
                   preview) -> str | None:
    """V0.22 : masque du sujet du plan A (détourage déjà calculé) pour
    « Passage derrière le sujet », placé comme le plan (plein cadre)."""

    if spec is None or getattr(spec, "hold_frame", False):
        return None
    media = project.media.get(clip.media_id)
    key = str(getattr(clip, "subject_key", "") or "")
    if media is None or not key or media.is_image:
        return None
    try:
        from cuvio.services.subject_cutout_service import (
            SLOT_SHIFT, _escape_filter_path, shared_service)

        service = shared_service()
        meta = service.load_meta(key)
        if meta is None or not service.mask_path(key).is_file():
            return None
    except Exception:  # noqa: BLE001 - sans masque : simple glissement
        return None
    rate = int(meta.get("rate") or 60)
    offset = (int(spec.source_start_us) - int(meta.get("start_us", 0))) / 1_000_000
    shift = offset + SLOT_SHIFT / rate
    seek_point = max(0.0, offset - 1.0)
    local = _static_transition_clip(clip, max(clip.timeline_start_us, clip.timeline_end_us - 1))
    chain = [
        f"movie=filename='{_escape_filter_path(str(service.mask_path(key)))}':"
        f"seek_point={seek_point:.6f}:dec_threads=2",
        f"setpts=(PTS-({shift:.6f})/TB)/{clip.speed_percent / 100.0:.9f}",
        f"trim=start=0:duration={spec.source_duration_us / 1_000_000:.6f}",
        "setpts=PTS-STARTPTS",
        f"scale={max(2, media.width)}:{max(2, media.height)}",
        "format=rgba",
    ]
    chain.extend(_static_transform_filters(local, media, width, height, preview=preview))
    chain.append(f"fps={fps}")
    chain.append(
        "tpad=start_mode=clone:stop_mode=clone:"
        f"start_duration={spec.pad_before_us / 1_000_000:.6f}:"
        f"stop_duration={(spec.pad_after_us + 200_000) / 1_000_000:.6f}")
    chain.extend([f"trim=duration={span_us / 1_000_000:.6f}", "setpts=PTS-STARTPTS"])
    side = f"{name}s"
    filters.append(",".join(chain) + f"[{side}]")
    base = f"{name}b"
    filters.append(f"color=c=black@1:s={width}x{height}:r={fps}:d={span_us / 1_000_000:.6f},"
                   f"format=rgba[{base}]")
    x, y = _position_expressions(local, project, width, height, preview)
    out = f"{name}m"
    filters.append(overlay_filter(base, side, out, x, y))
    return out


def _append_xfade_transition(
    filters: list[str],
    current_video: str,
    project: Project,
    transition: TimelineTransition,
    left: TimelineClip,
    incoming: TimelineClip,
    *,
    specs_by_key: dict,
    transition_input_indices: dict[str, int],
    width: int,
    height: int,
    fps: str,
    namespace_prefix: str,
    serial: int,
    preview: bool,
) -> tuple[str, int]:
    """V0.20 : transition du catalogue FFmpeg (xfade, cartes, flash, zoom…).

    Les deux plans sont rendus plein cadre sur toute la fenêtre (avant et après
    la coupe), mêlés, puis posés par-dessus la piste pendant la fenêtre. Même
    graphe pour l'aperçu et l'export."""

    from cuvio.core.xfade_catalog import combine_filters

    window = xfade_window_us(project, transition)
    if window is None:
        return current_video, serial
    start, _cut, end = window
    span_us = max(1, end - start)
    labels = {}
    for role, clip in (("outgoing", left), ("incoming", incoming)):
        key = transition_stream_key(transition.id, role)
        spec = specs_by_key.get(key)
        input_index = transition_input_indices.get(key)
        if spec is None or input_index is None:
            return current_video, serial            # coupe franche, jamais d'erreur
        built = _xfade_side_chain(
            filters, project, clip, role, spec, input_index, width=width, height=height,
            fps=fps, namespace=f"{namespace_prefix}_xf{serial}{role[0]}", preview=preview)
        if built is None:
            return current_video, serial
        chain, local = built
        side = f"xfs{namespace_prefix}{serial}{role[0]}"
        filters.append(",".join(chain) + f"[{side}]")
        # plein cadre (le plan est posé à sa place sur un fond noir)
        base = f"xfbg{namespace_prefix}{serial}{role[0]}"
        filters.append(
            f"color=c=black@1:s={width}x{height}:r={fps}:d={span_us / 1_000_000:.6f},"
            f"format=rgba[{base}]")
        full = f"xff{namespace_prefix}{serial}{role[0]}"
        x, y = _position_expressions(local, project, width, height, preview)
        filters.append(overlay_filter(base, side, full, x, y))
        labels[role] = full
    mixed = f"xfm{namespace_prefix}{serial}"
    matte = None
    if transition.kind == "pro_behind_subject":
        matte = _subject_matte(filters, project, left, specs_by_key.get(
            transition_stream_key(transition.id, "outgoing")), width=width, height=height,
            fps=fps, span_us=span_us, name=f"xsm{namespace_prefix}{serial}", preview=preview)
    filters.extend(combine_filters(
        transition.kind, labels["outgoing"], labels["incoming"], mixed, width=width,
        height=height, fps=fps, duration_s=span_us / 1_000_000,
        prefix=f"xc{namespace_prefix}{serial}",
        params=dict(transition.recipe_parameters or {}), matte=matte))
    placed = f"xfp{namespace_prefix}{serial}"
    ticks = _transition_stream_offset_ticks(transition, start, fps)
    filters.append(f"[{mixed}]fps={fps},trim=duration={span_us / 1_000_000:.6f},"
                   f"setpts=PTS-STARTPTS+{ticks}[{placed}]")
    output = f"xfo{namespace_prefix}{serial}"
    filters.append(overlay_filter(current_video, placed, output, "0", "0"))
    return output, serial + 1


def _append_studio_transition(
    filters: list[str],
    current_video: str,
    project: Project,
    transition: TimelineTransition,
    outgoing: TimelineClip,
    incoming: TimelineClip,
    *,
    specs_by_key: dict,
    transition_input_indices: dict[str, int],
    cut: int,
    duration: int,
    width: int,
    height: int,
    fps: str,
    namespace_prefix: str,
    serial: int,
    preview: bool,
) -> tuple[str, int]:
    """Compile one declarative matte with the V2 source-time contract.

    Legacy Studio recipes withdraw an outgoing handle over the live incoming
    timeline.  A V2 authored scene may instead own the interval before the cut
    and reveal a deliberately held first frame of the incoming source.  The
    latter is what prevents Mouse Bite from consuming 1.6 seconds of B before
    the mouse has finished.
    """

    recipe = studio_recipe(transition.kind)
    if recipe is None or recipe.renderer != "matte_reveal":
        return current_video, serial
    contract = transition_temporal_contract(
        transition.kind, resolved_transition_alignment(project, transition)
    )
    reveal_held_incoming = (
        contract.incoming_video is SourceTimePolicy.HOLD_FIRST
    )
    role = "incoming" if reveal_held_incoming else "outgoing"
    side_clip = incoming if reveal_held_incoming else outgoing
    key = transition_stream_key(transition.id, role)
    spec = specs_by_key.get(key)
    input_index = transition_input_indices.get(key)
    media = project.media.get(side_clip.media_id)
    if spec is None or input_index is None or media is None:
        return current_video, serial
    canonical = contract.window(cut, duration)
    window = ProceduralRenderWindow.from_ffmpeg(
        canonical.start_us,
        duration,
        fps,
        preview_origin_us=transition.preview_origin_us,
    )
    full_handle = f"trsfull{namespace_prefix}{serial}"
    _append_movement_layer(
        filters,
        full_handle,
        input_index,
        spec,
        side_clip,
        media,
        project,
        duration=duration,
        width=width,
        height=height,
        fps=fps,
        namespace=f"{namespace_prefix}_studio_{serial}",
        preview=preview,
    )
    handle = _append_procedural_handle_window(
        filters,
        full_handle,
        window,
        f"trswindow{namespace_prefix}{serial}",
    )
    parameters = recipe.normalize_parameters(transition.recipe_parameters)
    progress = window.clock.eased_progress(
        window.time_symbol("T"),
        transition.easing,
        acceleration=float(parameters.get("curve_acceleration", 50.0)),
        deceleration=float(parameters.get("curve_deceleration", 50.0)),
    )
    # Spatial mathematics is evaluated on a bounded matte, never on every
    # 1080p/4K source pixel. The former full-frame geq made a single Morsures
    # transition consume the decoder thread for tens of seconds.
    # Bites intentionally has an organic, slightly soft edge and evaluates
    # several circles per matte pixel. A 96 px mask is visually sufficient
    # after bilinear enlargement and keeps 1080p preview interactive.
    try:
        matte_limit = int(recipe.program.get("matte_width", 96))
    except (TypeError, ValueError):
        matte_limit = 96
    matte_limit = max(48, min(256, matte_limit))
    mask_width = min(width, matte_limit)
    mask_height = max(2, round(height * mask_width / max(1, width)))
    alpha = outgoing_alpha_expression(
        recipe,
        parameters,
        progress,
        width=mask_width,
        height=mask_height,
        seed=transition.random_seed,
    )
    matte_expression = f"(1-({alpha}))" if reveal_held_incoming else alpha
    masked = f"trsmask{namespace_prefix}{serial}"
    matte = f"trsmatte{namespace_prefix}{serial}"
    rgb = f"trsrgb{namespace_prefix}{serial}"
    alpha_source = f"trsasource{namespace_prefix}{serial}"
    original_alpha = f"trsalpha{namespace_prefix}{serial}"
    combined_alpha = f"trscombined{namespace_prefix}{serial}"
    filters.append(
        f"nullsrc=s={mask_width}x{mask_height}:r={fps}:"
        f"d={window.render_seconds:.6f},format=gray,"
        f"geq=lum='255*({matte_expression})',"
        f"scale={width}:{height}:flags=bilinear[{matte}]"
    )
    filters.append(f"[{handle}]split=2[{rgb}][{alpha_source}]")
    filters.append(f"[{alpha_source}]alphaextract[{original_alpha}]")
    filters.append(
        f"[{original_alpha}][{matte}]blend=all_mode=multiply[{combined_alpha}]"
    )
    filters.append(f"[{rgb}][{combined_alpha}]alphamerge[{masked}]")
    shifted = f"trsshift{namespace_prefix}{serial}"
    filters.append(
        f"[{masked}]trim=duration={window.render_seconds:.6f},"
        "setpts=PTS-STARTPTS"
        f"{_exact_timeline_offset_expression(window.placement_us)}[{shifted}]"
    )
    mixed = f"trmix{namespace_prefix}{serial}"
    filters.append(overlay_filter(current_video, shifted, mixed, "0", "0"))
    sprite_name = str(recipe.program.get("sprite", "")).strip()
    if sprite_name:
        mixed = _append_studio_sprite(
            filters,
            mixed,
            sprite_name,
            window,
            width=width,
            height=height,
            fps=fps,
            namespace_prefix=namespace_prefix,
            serial=serial,
            preview=preview,
        )
    return mixed, serial + 1


def _append_studio_sprite(
    filters: list[str],
    current_video: str,
    sprite_name: str,
    window: ProceduralRenderWindow,
    *,
    width: int,
    height: int,
    fps: str,
    namespace_prefix: str,
    serial: int,
    preview: bool,
) -> str:
    """Overlay one audited animated sprite on a procedural transition.

    Recipes can select only assets validated by Transition Studio. The image
    itself is loaded from Cuvio's bundled asset directory, looped for the
    remaining transition frames and animated on the same phase clock as the
    matte. This is the first reusable character layer for authored transitions.
    """

    sprite_path = (
        bundled_transition_directory() / "assets" / f"{sprite_name}.png"
    )
    if sprite_name != "mouse_nibble" or not sprite_path.is_file():
        return current_video
    sprite_height = max(64, round(height * 0.31 / 2) * 2)
    source = f"trspritesrc{namespace_prefix}{serial}"
    shifted = f"trspriteshift{namespace_prefix}{serial}"
    path = _escape_transition_filter_path(sprite_path)
    scale_flags = "bilinear" if preview else "lanczos"
    filters.append(
        f"movie=filename='{path}',format=rgba,"
        # Resize the still once before looping it. Scaling the original
        # 1536x1024 sprite again for every output frame made the authored
        # transition needlessly expensive at 1080p.
        f"scale=-2:{sprite_height}:flags={scale_flags},"
        "loop=loop=-1:size=1:start=0,"
        f"settb=expr=1/({fps}),"
        f"setpts=N/(({fps})*TB),"
        f"trim=duration={window.render_seconds:.6f},setpts=PTS-STARTPTS[{source}]"
    )
    filters.append(
        f"[{source}]setpts=PTS-STARTPTS"
        f"{_exact_timeline_offset_expression(window.placement_us)}[{shifted}]"
    )
    local_time = (
        f"(t-{window.placement_us / 1_000_000:.9f}+"
        f"{window.phase_seconds:.9f})"
    )
    progress = window.clock.eased_progress(local_time, "smooth")
    p = f"clip(({progress}),0,1)"
    # The mouth leads the ragged edge from right to left. A short high-frequency
    # bob sells the chewing action while the slower wave follows the bite path.
    x = (
        f"main_w+0.12*overlay_w-"
        f"(main_w+1.24*overlay_w)*({p})"
    )
    y = (
        f"main_h*(0.50+0.16*sin(4.2*PI*({p})))-overlay_h/2+"
        f"main_h*0.018*sin(18*PI*({p}))*sin(PI*({p}))"
    )
    output = f"trspritemix{namespace_prefix}{serial}"
    filters.append(
        f"[{current_video}][{shifted}]overlay=x='{x}':y='{y}':"
        f"eval=frame:eof_action=pass:shortest=0[{output}]"
    )
    return output


def _escape_transition_filter_path(value: Path) -> str:
    normalized = str(value).replace("\\", "/")
    return normalized.replace(":", "\\:").replace("'", "\\'\\''")


def _transition_alpha_filter(kind: str, direction: str, span_us: int) -> str:
    """Return the alpha animation for one half of a centred transition.

    Most transitions deliberately use FFmpeg's native linear alpha fade.  It is
    substantially cheaper than evaluating ``geq`` for every pixel and its two
    halves join with exactly the same velocity at the cut.  Soft dissolve keeps
    a perceptual curve, but that curve is evaluated over the *whole* transition
    rather than independently on each side.
    """

    if kind == "soft_dissolve":
        return _smooth_alpha_filter(direction, span_us, smoother=True)
    duration = max(1, int(span_us)) / 1_000_000
    return (
        f"fade=t={'in' if direction == 'in' else 'out'}:"
        f"st=0:d={duration:.6f}:alpha=1,colorchannelmixer=aa=0.5"
    )


def _one_sided_alpha_filter(direction: str, span_us: int) -> str:
    """Reveal or withdraw one carrier over the complete transition."""

    duration = max(1, int(span_us)) / 1_000_000
    return f"fade=t={direction}:st=0:d={duration:.6f}:alpha=1"


def _smooth_alpha_filter(direction: str, span_us: int, *, smoother: bool) -> str:
    duration = max(1, int(span_us)) / 1_000_000
    local = f"clip(T/{duration:.6f},0,1)"
    # Map the two source streams to the same global 0..1 phase.  The incoming
    # preroll covers 0..0.5 and the outgoing postroll covers 0.5..1.
    progress = (
        f"(0.5*({local}))"
        if direction == "in"
        else f"(0.5+0.5*({local}))"
    )
    if smoother:
        # Smootherstep over the complete transition.  Its derivative is high,
        # not zero, at p=0.5, so the motion remains continuous through the cut.
        eased = (
            f"(6*pow({progress},5)-15*pow({progress},4)+10*pow({progress},3))"
        )
    else:
        # Raised cosine: visually smooth while remaining close to the familiar
        # editor crossfade response.
        eased = f"(0.5-0.5*cos(PI*({progress})))"
    amount = eased if direction == "in" else f"(1-({eased}))"
    return (
        "geq="
        "r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':"
        f"a='alpha(X,Y)*({amount})'"
    )


def _transition_progress(direction: str, span_us: int) -> str:
    """Smootherstep progress shared by both halves of a transition."""

    duration = max(1, int(span_us)) / 1_000_000
    local = f"clip(T/{duration:.6f},0,1)"
    progress = (
        f"(0.5*({local}))"
        if direction == "in"
        else f"(0.5+0.5*({local}))"
    )
    return f"(6*pow({progress},5)-15*pow({progress},4)+10*pow({progress},3))"


def _spatial_alpha_filter(kind: str, direction: str, span_us: int) -> str:
    """Build a continuous directional/circular reveal around the edit point.

    Before the cut the incoming image reveals the first half of the frame. After
    the cut the outgoing image covers the complementary half and recedes. The
    two masks therefore describe the exact same picture at the cut, avoiding
    the one-frame jump common to two independent slide animations.
    """

    progress = _transition_progress(direction, span_us)
    if kind == "slide_left":
        mask = (
            f"if(gte(X,W*(1-({progress}))),1,0)"
            if direction == "in"
            else f"if(lt(X,W*(1-({progress}))),1,0)"
        )
    elif kind == "slide_right":
        mask = (
            f"if(lt(X,W*({progress})),1,0)"
            if direction == "in"
            else f"if(gte(X,W*({progress})),1,0)"
        )
    elif kind == "slide_up":
        mask = (
            f"if(gte(Y,H*(1-({progress}))),1,0)"
            if direction == "in"
            else f"if(lt(Y,H*(1-({progress}))),1,0)"
        )
    elif kind == "slide_down":
        mask = (
            f"if(lt(Y,H*({progress})),1,0)"
            if direction == "in"
            else f"if(gte(Y,H*({progress})),1,0)"
        )
    else:
        distance = "hypot(X-W/2,Y-H/2)"
        maximum = "hypot(W/2,H/2)"
        radius = f"({maximum})*({progress})"
        feather = "max(2,min(W,H)*0.025)"
        mask = (
            f"clip((({radius})-({distance}))/({feather})+0.5,0,1)"
            if direction == "in"
            else f"clip((({distance})-({radius}))/({feather})+0.5,0,1)"
        )
    return (
        "geq="
        "r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':"
        f"a='alpha(X,Y)*({mask})'"
    )


def _one_sided_spatial_alpha_filter(
    kind: str,
    direction: str,
    span_us: int,
    *,
    easing: str = "smooth",
) -> str:
    """A single spatial reveal/withdrawal with no midpoint restart."""

    duration = max(1, int(span_us)) / 1_000_000
    local = f"clip(T/{duration:.6f},0,1)"
    if easing == "linear":
        progress = local
    elif easing == "ease_in":
        progress = f"pow({local},2)"
    elif easing == "ease_out":
        progress = f"(1-pow(1-({local}),2))"
    else:
        progress = f"(6*pow({local},5)-15*pow({local},4)+10*pow({local},3))"
    if kind == "slide_left":
        mask = f"if(gte(X,W*(1-({progress}))),1,0)"
    elif kind == "slide_right":
        mask = f"if(lt(X,W*({progress})),1,0)"
    elif kind == "slide_up":
        mask = f"if(gte(Y,H*(1-({progress}))),1,0)"
    elif kind == "slide_down":
        mask = f"if(lt(Y,H*({progress})),1,0)"
    else:
        distance = "hypot(X-W/2,Y-H/2)"
        maximum = "hypot(W/2,H/2)"
        radius = f"({maximum})*({progress})"
        feather = "max(2,min(W,H)*0.025)"
        mask = f"clip((({radius})-({distance}))/({feather})+0.5,0,1)"
    if direction == "out":
        mask = f"(1-({mask}))"
    return (
        "geq="
        "r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':"
        f"a='alpha(X,Y)*({mask})'"
    )


def _append_movement_transition(
    filters: list[str],
    current_video: str,
    project: Project,
    transition: TimelineTransition,
    outgoing: TimelineClip,
    incoming: TimelineClip,
    *,
    specs_by_key: dict,
    transition_input_indices: dict[str, int],
    cut: int,
    duration: int,
    width: int,
    height: int,
    fps: str,
    namespace_prefix: str,
    serial: int,
    preview: bool,
) -> tuple[str, int]:
    """Render both rushes on one uninterrupted procedural clock.

    Unlike the legacy half-transition masks, this graph never swaps carrier at
    the cut. The moving incoming image is therefore never held and restarted.
    """

    alignment = resolved_transition_alignment(project, transition)
    before = alignment == "before"
    start = cut - duration if before else cut
    handle_role = "incoming" if before else "outgoing"
    handle_clip = incoming if before else outgoing
    key = transition_stream_key(transition.id, handle_role)
    spec = specs_by_key.get(key)
    input_index = transition_input_indices.get(key)
    media = project.media.get(handle_clip.media_id)
    if spec is None or input_index is None or media is None:
        return current_video, serial

    window = ProceduralRenderWindow.from_ffmpeg(
        start,
        duration,
        fps,
        preview_origin_us=transition.preview_origin_us,
    )

    # Branch the already-composited timeline for the side that is genuinely
    # visible. This is the continuity guarantee: the transition and the frame
    # shown immediately after it share the exact same decoder and timestamps.
    base = f"trmbase{namespace_prefix}{serial}"
    visible_source = f"trmvisible{namespace_prefix}{serial}"
    filters.append(f"[{current_video}]split=2[{base}][{visible_source}]")
    full_handle_label = f"trmove{namespace_prefix}{serial}_{handle_role}_full"
    _append_movement_layer(
        filters, full_handle_label, input_index, spec, handle_clip, media, project,
        duration=duration, width=width, height=height, fps=fps,
        namespace=f"{namespace_prefix}_movement_{serial}_{handle_role}",
        preview=preview,
    )
    handle_label = _append_procedural_handle_window(
        filters,
        full_handle_label,
        window,
        f"trmove{namespace_prefix}{serial}_{handle_role}",
    )
    live_label = f"trmove{namespace_prefix}{serial}_live"
    _append_visible_movement_layer(
        filters,
        visible_source,
        live_label,
        start_us=window.placement_us,
        duration=max(1, round(window.render_seconds * 1_000_000)),
    )
    built = (
        {"outgoing": live_label, "incoming": handle_label}
        if before else
        {"outgoing": handle_label, "incoming": live_label}
    )

    clock = window.clock
    seconds = window.render_seconds
    motion_seconds = clock.final_frame_seconds
    parameters = normalize_recipe_parameters(
        transition.kind, transition.recipe_parameters
    )
    direction = movement_direction(transition.kind, parameters)
    progress_t = _motion_progress_expression(
        transition,
        motion_seconds,
        parameters,
        symbol=window.time_symbol("t"),
    )
    progress_T = _master_progress_expression(
        transition,
        motion_seconds,
        parameters,
        symbol=window.time_symbol("T"),
    )
    out_x, out_y, in_x, in_y = _movement_offsets(
        direction, progress_t, width, height
    )
    rotation = float(parameters.get("rotation_degrees", 0.0))
    out_label = built["outgoing"]
    in_label = built["incoming"]
    if abs(rotation) > 0.0001:
        pulse = (
            f"sin(PI*clip(({window.time_symbol('t')})/"
            f"{motion_seconds:.9f},0,1))"
        )
        rotated_out = f"trmrot{namespace_prefix}{serial}o"
        rotated_in = f"trmrot{namespace_prefix}{serial}i"
        filters.append(
            f"[{out_label}]rotate='{rotation:.4f}*PI/180*({pulse})':"
            f"ow=iw:oh=ih:c=black@0[{rotated_out}]"
        )
        filters.append(
            f"[{in_label}]rotate='{-rotation:.4f}*PI/180*({pulse})':"
            f"ow=iw:oh=ih:c=black@0[{rotated_in}]"
        )
        out_label, in_label = rotated_out, rotated_in

    # Keep the two remaining recipes unambiguous and robust. Glissement is a
    # feathered wipe over a stationary outgoing image. Poussée moves both full
    # frames together, without an implicit zoom that could make the hand-off
    # look like the incoming picture stopped and resumed.

    canvas = f"trmcanvas{namespace_prefix}{serial}"
    filters.append(
        f"color=c=black@0:s={width}x{height}:r={fps}:d={seconds:.6f},"
        f"format=rgba[{canvas}]"
    )
    mixed = f"trmmix{namespace_prefix}{serial}"
    if transition.kind == "slide":
        masked = f"trmmask{namespace_prefix}{serial}"
        filters.append(
            f"[{in_label}]" + _directional_wipe_filter(direction, progress_T) +
            f"[{masked}]"
        )
        first = f"trmfirst{namespace_prefix}{serial}"
        filters.append(overlay_filter(canvas, out_label, first, "0", "0"))
        filters.append(overlay_filter(first, masked, mixed, "0", "0"))
    else:  # push
        first = f"trmfirst{namespace_prefix}{serial}"
        filters.append(overlay_filter(canvas, out_label, first, out_x, out_y))
        filters.append(overlay_filter(first, in_label, mixed, in_x, in_y))

    shifted = f"trmshift{namespace_prefix}{serial}"
    # Use the exact same seconds/TB placement as ordinary timeline clips.
    # Rounding the global start and preview origin separately to frame ticks
    # could start this overlay one frame after the hard cut, briefly exposing
    # the incoming shot before the outgoing carrier reappeared.
    filters.append(
        f"[{mixed}]trim=duration={seconds:.6f},"
        "setpts=PTS-STARTPTS"
        f"{_exact_timeline_offset_expression(window.placement_us)}[{shifted}]"
    )
    next_label = f"trmix{namespace_prefix}{serial}"
    filters.append(overlay_filter(base, shifted, next_label, "0", "0"))
    return next_label, serial + 1




def _append_dynamic_transition(
    filters: list[str],
    current_video: str,
    project: Project,
    transition: TimelineTransition,
    outgoing: TimelineClip,
    incoming: TimelineClip,
    *,
    specs_by_key: dict,
    transition_input_indices: dict[str, int],
    cut: int,
    duration: int,
    width: int,
    height: int,
    fps: str,
    namespace_prefix: str,
    serial: int,
    preview: bool,
) -> tuple[str, int]:
    """Build a dynamic recipe over the live timeline without a hidden cut.

    The incoming picture underneath the recipe is always the already-rendered
    timeline stream. Every animated duplicate converges back to that stream at
    the final frame, which preserves the V0.4.5.9.2 continuity guarantee.
    """

    alignment = resolved_transition_alignment(project, transition)
    before = alignment == "before"
    start = cut - duration if before else cut
    handle_role = "incoming" if before else "outgoing"
    handle_clip = incoming if before else outgoing
    key = transition_stream_key(transition.id, handle_role)
    spec = specs_by_key.get(key)
    input_index = transition_input_indices.get(key)
    media = project.media.get(handle_clip.media_id)
    if spec is None or input_index is None or media is None:
        return current_video, serial

    window = ProceduralRenderWindow.from_ffmpeg(
        start,
        duration,
        fps,
        preview_origin_us=transition.preview_origin_us,
    )

    base = f"trdbase{namespace_prefix}{serial}"
    visible_source = f"trdvisible{namespace_prefix}{serial}"
    filters.append(f"[{current_video}]split=2[{base}][{visible_source}]")
    full_handle_label = f"trdynamic{namespace_prefix}{serial}_{handle_role}_full"
    _append_movement_layer(
        filters, full_handle_label, input_index, spec, handle_clip, media, project,
        duration=duration, width=width, height=height, fps=fps,
        namespace=f"{namespace_prefix}_dynamic_{serial}_{handle_role}",
        preview=preview,
    )
    handle_label = _append_procedural_handle_window(
        filters,
        full_handle_label,
        window,
        f"trdynamic{namespace_prefix}{serial}_{handle_role}",
    )
    live_label = f"trdynamic{namespace_prefix}{serial}_live"
    _append_visible_movement_layer(
        filters,
        visible_source,
        live_label,
        start_us=window.placement_us,
        duration=max(1, round(window.render_seconds * 1_000_000)),
    )
    out_label, in_label = (
        (live_label, handle_label) if before else (handle_label, live_label)
    )

    clock = window.clock
    seconds = window.render_seconds
    motion_seconds = clock.final_frame_seconds
    parameters = normalize_recipe_parameters(
        transition.kind, transition.recipe_parameters
    )
    progress_t = _motion_progress_expression(
        transition,
        motion_seconds,
        parameters,
        symbol=window.time_symbol("t"),
    )
    progress_T = _master_progress_expression(
        transition,
        motion_seconds,
        parameters,
        symbol=window.time_symbol("T"),
    )
    progress_on = _master_progress_expression(
        transition,
        motion_seconds,
        parameters,
        symbol=window.frame_time_symbol(),
    )
    clipped_t = f"clip(({progress_t}),0,1)"
    clipped_T = f"clip(({progress_T}),0,1)"
    clipped_on = f"clip(({progress_on}),0,1)"
    intensity = float(parameters.get("intensity_percent", 65.0)) / 100.0
    center_x = float(parameters.get("center_x_percent", 50.0)) / 100.0
    center_y = float(parameters.get("center_y_percent", 50.0)) / 100.0
    perspective = float(parameters.get("perspective_percent", 0.0)) / 100.0
    angle = _dynamic_motion_angle(parameters)
    travel = hypot(width, height) * (0.35 + 0.80 * intensity)
    motion_x = travel * cos(radians(angle))
    motion_y = travel * sin(radians(angle))
    shake_x, shake_y = _dynamic_shake_offsets(
        transition,
        parameters,
        progress_t,
        width,
        height,
        motion_seconds,
        time_symbol=window.time_symbol("t"),
    )

    pulse = f"sin(PI*({clipped_t}))"

    if bool(parameters.get("spin_enabled", False)):
        spin = float(parameters.get("spin_degrees", 8.0))
        out_label = _append_dynamic_rotation(
            filters, out_label,
            f"{spin:.6f}*PI/180*({pulse})",
            f"trdspin{namespace_prefix}{serial}o",
        )
        in_label = _append_dynamic_rotation(
            filters, in_label,
            f"{-spin * 0.55:.6f}*PI/180*({pulse})",
            f"trdspin{namespace_prefix}{serial}i",
        )

    blur_percent = float(parameters.get("motion_blur_percent", 0.0))
    if blur_percent > 0.01:
        out_label = _append_dynamic_motion_blur(
            filters, out_label, blur_percent, motion_seconds,
            f"trdblur{namespace_prefix}{serial}o",
            time_symbol=window.time_symbol("T"),
        )

    canvas = f"trdcanvas{namespace_prefix}{serial}"
    filters.append(
        f"color=c=black@0:s={width}x{height}:r={fps}:d={seconds:.6f},"
        f"format=rgba[{canvas}]"
    )
    first = f"trdfirst{namespace_prefix}{serial}"
    mixed = f"trdmix{namespace_prefix}{serial}"

    if transition.kind == "whip_pan":
        # A moving outgoing frame reveals a subtly settling incoming frame.
        # Keeping the incoming shot as the sole background avoids the black
        # diagonal gaps produced by two translated rectangles at a free angle.
        settle = 0.018 + 0.035 * intensity + 0.020 * perspective
        settled_in = _append_pivot_full_frame_scale(
            filters,
            in_label,
            f"(1+{settle:.6f}*(1-({clipped_on})))",
            width,
            height,
            center_x,
            center_y,
            fps,
            f"trdperspective{namespace_prefix}{serial}",
        )
        filters.append(overlay_filter(canvas, settled_in, first, "0", "0"))
        faded_out = _append_uniform_dynamic_opacity(
            filters,
            out_label,
            f"(1-(6*pow(({clipped_T}),5)-15*pow(({clipped_T}),4)+10*pow(({clipped_T}),3)))",
            width,
            height,
            fps,
            seconds,
            f"trdalpha{namespace_prefix}{serial}o",
        )
        outgoing_x = f"{motion_x:.6f}*({progress_t})+({shake_x})"
        outgoing_y = f"{motion_y:.6f}*({progress_t})+({shake_y})"
        filters.append(overlay_filter(first, faded_out, mixed, outgoing_x, outgoing_y))
    elif transition.kind == "zoom_in_out":
        # Two clearly readable phases: the outgoing image rushes towards the
        # viewer, then the incoming image retreats from the same magnification
        # and settles at 100 %. The hand-off is deliberately short so the
        # result reads as Zoom avant-arriere, not as a dissolve with a timid
        # scale animation.
        amount = 0.24 + 0.46 * intensity
        incoming_blur = _append_dynamic_motion_blur(
            filters,
            in_label,
            max(8.0, blur_percent * 0.72),
            motion_seconds,
            f"trdzoomblur{namespace_prefix}{serial}i",
            time_symbol=window.time_symbol("T"),
        )
        zoomed_in = _append_pivot_full_frame_scale(
            filters, incoming_blur,
            f"(1+{amount:.6f}*(1-({clipped_on})))",
            width, height, center_x, center_y,
            fps,
            f"trdzoomin{namespace_prefix}{serial}",
        )
        filters.append(overlay_filter(canvas, zoomed_in, first, "0", "0"))
        # Keep the outgoing shot dominant at the start, then hand over around
        # the centre. The incoming shot is already moving underneath, so this
        # reads as one zoom-through rather than a generic dissolve with scale.
        handoff = f"clip((({clipped_T})-0.34)/0.30,0,1)"
        handoff = (
            f"(6*pow(({handoff}),5)-15*pow(({handoff}),4)+"
            f"10*pow(({handoff}),3))"
        )
        faded_out = _append_uniform_dynamic_opacity(
            filters,
            out_label,
            f"(1-({handoff}))",
            width,
            height,
            fps,
            seconds,
            f"trdalpha{namespace_prefix}{serial}o",
        )
        zoomed_out = _append_pivot_full_frame_scale(
            filters, faded_out,
            f"(1+{amount:.6f}*clip(({clipped_on})/0.64,0,1))",
            width, height, center_x, center_y,
            fps,
            f"trdzoomout{namespace_prefix}{serial}",
        )
        filters.append(overlay_filter(first, zoomed_out, mixed, "0", "0"))
    elif transition.kind == "motion_pop":
        # Pop is a punch, not a generic zoom. The outgoing picture compresses
        # like a spring, releases quickly, and the incoming picture overshoots
        # once before settling. Both layers use a fixed-size transparent canvas
        # so the decoder never sees a changing output geometry.
        squeeze = 0.055 + 0.075 * intensity
        squeeze_phase = f"sin(PI*clip(({clipped_on})/0.52,0,1))"
        outgoing_zoom = _append_canvas_pop_layer(
            filters,
            out_label,
            f"(1-{squeeze:.6f}*({squeeze_phase}))",
            width,
            height,
            center_x,
            center_y,
            fps,
            f"trdpopout{namespace_prefix}{serial}",
        )
        filters.append(overlay_filter(canvas, outgoing_zoom, first, "0", "0"))
        back = 1.45 + 0.80 * intensity
        pop_on = (
            f"(1+{back + 1:.6f}*pow(({clipped_on})-1,3)+"
            f"{back:.6f}*pow(({clipped_on})-1,2))"
        )
        start_scale = 0.78 - 0.10 * intensity
        scale_on = f"({start_scale:.6f}+{1-start_scale:.6f}*({pop_on}))"
        reveal = f"clip((({clipped_T})-0.16)/0.34,0,1)"
        reveal = (
            f"(6*pow(({reveal}),5)-15*pow(({reveal}),4)+"
            f"10*pow(({reveal}),3))"
        )
        visible_in = _append_uniform_dynamic_opacity(
            filters,
            in_label,
            reveal,
            width,
            height,
            fps,
            seconds,
            f"trdalpha{namespace_prefix}{serial}i",
        )
        popped_in = _append_canvas_pop_layer(
            filters,
            visible_in,
            scale_on,
            width,
            height,
            center_x,
            center_y,
            fps,
            f"trdpopin{namespace_prefix}{serial}",
        )
        filters.append(overlay_filter(
            first, popped_in, mixed,
            shake_x, shake_y,
        ))
    elif transition.kind == "spiral":
        # A reusable spiral primitive composed only from stable fixed-geometry
        # operations: pivot zoom, rotation, defocus and a monotonic hand-off.
        # The outgoing shot is pulled into the vortex while the incoming shot
        # unwinds in the opposite direction. At both endpoints the recipe is
        # pixel-compatible with the ordinary timeline stream.
        turns = float(parameters.get("spiral_turns", 1.15))
        clockwise = bool(parameters.get("spiral_clockwise", True))
        sign = 1.0 if clockwise else -1.0
        degrees = 360.0 * turns * (0.72 + 0.42 * intensity) * sign
        # Overscan enough to keep a 16:9 frame filled even around a 45-degree
        # rotation. The guard rises and falls quickly but is exactly zero at
        # the endpoints, so no black corner survives and the last frame still
        # matches the normal timeline pixel for pixel.
        spiral_scale = 0.75 + 0.55 * intensity
        outgoing_guard = f"clip(5*sin(PI*({clipped_on})),0,1)"
        incoming_guard = f"clip(5*sin(PI*(1-({clipped_on}))),0,1)"
        incoming_spiral = _append_dynamic_rotation(
            filters,
            in_label,
            f"{-degrees:.6f}*PI/180*(1-({clipped_t}))",
            f"trdspiralroti{namespace_prefix}{serial}",
        )
        incoming_zoom = _append_pivot_full_frame_scale(
            filters,
            incoming_spiral,
            f"(1+{spiral_scale:.6f}*({incoming_guard}))",
            width,
            height,
            center_x,
            center_y,
            fps,
            f"trdspiralzoomi{namespace_prefix}{serial}",
        )
        filters.append(overlay_filter(canvas, incoming_zoom, first, "0", "0"))
        handoff = f"clip((({clipped_T})-0.34)/0.32,0,1)"
        handoff = (
            f"(6*pow(({handoff}),5)-15*pow(({handoff}),4)+"
            f"10*pow(({handoff}),3))"
        )
        outgoing_alpha = _append_uniform_dynamic_opacity(
            filters,
            out_label,
            f"(1-({handoff}))",
            width,
            height,
            fps,
            seconds,
            f"trdspiralalpha{namespace_prefix}{serial}o",
        )
        outgoing_spiral = _append_dynamic_rotation(
            filters,
            outgoing_alpha,
            f"{degrees:.6f}*PI/180*({clipped_t})",
            f"trdspiralroto{namespace_prefix}{serial}",
        )
        outgoing_zoom = _append_pivot_full_frame_scale(
            filters,
            outgoing_spiral,
            f"(1+{spiral_scale:.6f}*({outgoing_guard}))",
            width,
            height,
            center_x,
            center_y,
            fps,
            f"trdspiralzoomo{namespace_prefix}{serial}",
        )
        filters.append(overlay_filter(
            first, outgoing_zoom, mixed, shake_x, shake_y
        ))
    else:  # unfold
        # Reveal the incoming image with one monotonic angular matte. Its first
        # frame is fully hidden and its final frame fully covers the outgoing
        # image, including the feathered edge.
        filters.append(overlay_filter(canvas, out_label, first, "0", "0"))
        unfolded_in = f"trdunfold{namespace_prefix}{serial}i"
        mask_w = min(width, 120)
        mask_h = max(2, round(height * mask_w / width))
        matte = f"{unfolded_in}matte"
        original_alpha = f"{unfolded_in}alpha"
        rgb = f"{unfolded_in}rgb"
        alpha_source = f"{unfolded_in}asource"
        combined_alpha = f"{unfolded_in}combined"
        mask_expression = _angular_unfold_mask_expression(
            angle, center_x, center_y, clipped_T, mask_w, mask_h, perspective
        )
        filters.append(
            f"nullsrc=s={mask_w}x{mask_h}:r={fps}:d={seconds:.6f},"
            f"format=gray,geq=lum='255*{mask_expression}',"
            f"scale={width}:{height}:flags=bilinear[{matte}]"
        )
        filters.append(f"[{in_label}]split=2[{rgb}][{alpha_source}]")
        filters.append(f"[{alpha_source}]alphaextract[{original_alpha}]")
        filters.append(f"[{original_alpha}][{matte}]blend=all_mode=multiply[{combined_alpha}]")
        filters.append(f"[{rgb}][{combined_alpha}]alphamerge[{unfolded_in}]")
        filters.append(overlay_filter(
            first, unfolded_in, mixed, shake_x, shake_y
        ))

    shifted = f"trdshift{namespace_prefix}{serial}"
    filters.append(
        f"[{mixed}]trim=duration={seconds:.6f},setpts=PTS-STARTPTS"
        f"{_exact_timeline_offset_expression(window.placement_us)}[{shifted}]"
    )
    next_label = f"trmix{namespace_prefix}{serial}"
    filters.append(overlay_filter(base, shifted, next_label, "0", "0"))
    return next_label, serial + 1


def _dynamic_motion_angle(parameters: dict) -> float:
    direction = str(parameters.get("direction", "left"))
    if direction == "free":
        return float(parameters.get("angle_degrees", 180.0))
    return {"right": 0.0, "down": 90.0, "left": 180.0, "up": -90.0}.get(
        direction, 180.0
    )


def _dynamic_shake_offsets(
    transition: TimelineTransition,
    parameters: dict,
    progress: str,
    width: int,
    height: int,
    duration: float,
    *,
    time_symbol: str = "t",
) -> tuple[str, str]:
    if not bool(parameters.get("shake_enabled", False)):
        return "0", "0"
    amount = float(parameters.get("shake_amount_percent", 12.0)) / 100.0
    phase = (int(transition.random_seed) % 6283) / 1000.0
    envelope = f"sin(PI*clip(({progress}),0,1))"
    amplitude_x = width * 0.018 * amount
    amplitude_y = height * 0.022 * amount
    time_value = time_symbol if time_symbol == "t" else f"({time_symbol})"
    return (
        f"{amplitude_x:.6f}*sin(38*{time_value}/{duration:.6f}+{phase:.6f})*({envelope})",
        f"{amplitude_y:.6f}*sin(47*{time_value}/{duration:.6f}+{phase * 1.37:.6f})*({envelope})",
    )


def _append_dynamic_rotation(
    filters: list[str], source_label: str, angle: str, output_label: str
) -> str:
    filters.append(
        f"[{source_label}]rotate='{angle}':ow=iw:oh=ih:c=black@0,"
        f"format=rgba[{output_label}]"
    )
    return output_label


def _append_pivot_full_frame_scale(
    filters: list[str],
    source_label: str,
    scale: str,
    width: int,
    height: int,
    center_x: float,
    center_y: float,
    fps: str,
    output_label: str,
) -> str:
    # zoompan keeps a stable output geometry while evaluating one transform per
    # input frame. Dynamic scale dimensions forced downstream reconfiguration
    # and were the main cause of frozen or flashing Pop/Zoom previews.
    filters.append(
        f"[{source_label}]zoompan=z='max(1,({scale}))':"
        f"x='(iw-iw/zoom)*{center_x:.6f}':"
        f"y='(ih-ih/zoom)*{center_y:.6f}':"
        f"d=1:s={width}x{height}:fps={fps},"
        # zoompan can preserve the source seek timestamp. Normalising it here
        # keeps every transformed layer on the same local clock in both the
        # one-frame preview and the continuous export graph.
        f"setpts=PTS-STARTPTS,setsar=1,format=rgba[{output_label}]"
    )
    return output_label


def _append_canvas_pop_layer(
    filters: list[str],
    source_label: str,
    scale_on: str,
    width: int,
    height: int,
    center_x: float,
    center_y: float,
    fps: str,
    output_label: str,
) -> str:
    """Grow a shot on a transparent fixed canvas without changing geometry.

    The source is embedded once in a larger RGBA surface. ``zoompan`` then
    moves from the whole transparent surface to the exact source rectangle.
    This produces a genuine small-to-full Pop while keeping every output frame
    the same size and is much cheaper than a per-pixel perspective warp.
    """

    canvas_factor = 2.35
    canvas_width = max(width + 2, round(width * canvas_factor / 2) * 2)
    canvas_height = max(height + 2, round(height * canvas_factor / 2) * 2)
    pad_x = (canvas_width - width) * center_x
    pad_y = (canvas_height - height) * center_y
    padded = f"{output_label}canvas"
    filters.append(
        f"[{source_label}]format=rgba,pad={canvas_width}:{canvas_height}:"
        f"{pad_x:.6f}:{pad_y:.6f}:color=black@0[{padded}]"
    )
    zoom = f"({canvas_factor:.6f}*({scale_on}))"
    travel = (
        f"clip((({zoom})-1)/{canvas_factor - 1:.6f},0,1)"
    )
    filters.append(
        f"[{padded}]zoompan=z='max(1,({zoom}))':"
        f"x='{pad_x:.6f}*({travel})':"
        f"y='{pad_y:.6f}*({travel})':"
        f"d=1:s={width}x{height}:fps={fps},"
        f"setpts=PTS-STARTPTS,setsar=1,format=rgba[{output_label}]"
    )
    return output_label


def _append_uniform_dynamic_opacity(
    filters: list[str],
    source_label: str,
    alpha: str,
    width: int,
    height: int,
    fps: str,
    render_seconds: float,
    output_label: str,
) -> str:
    """Multiply source alpha by a deterministic one-value-per-frame mask.

    The mask is evaluated on a tiny surface and enlarged, so custom easing is
    cheap even at 4K. Unlike filter commands, it is part of the frame graph and
    cannot arrive late when the Windows preview is under load.
    """

    mask = f"{output_label}mask"
    rgb = f"{output_label}rgb"
    alpha_source = f"{output_label}asource"
    original_alpha = f"{output_label}alpha"
    combined_alpha = f"{output_label}combined"
    expression = f"clip(({alpha}),0,1)"
    filters.append(
        f"nullsrc=s=2x2:r={fps}:d={render_seconds:.6f},format=gray,"
        f"geq=lum='255*{expression}',"
        f"scale={width}:{height}:flags=neighbor[{mask}]"
    )
    filters.append(f"[{source_label}]split=2[{rgb}][{alpha_source}]")
    filters.append(f"[{alpha_source}]alphaextract[{original_alpha}]")
    filters.append(
        f"[{original_alpha}][{mask}]blend=all_mode=multiply[{combined_alpha}]"
    )
    filters.append(f"[{rgb}][{combined_alpha}]alphamerge[{output_label}]")
    return output_label


def _append_dynamic_motion_blur(
    filters: list[str],
    source_label: str,
    amount_percent: float,
    duration: float,
    output_label: str,
    *,
    time_symbol: str = "T",
    minimum_sigma: float = 0.0,
) -> str:
    sigma = 0.6 + min(6.0, max(0.0, amount_percent) * 0.06)
    floor = max(0.0, min(float(minimum_sigma), sigma))
    target = ''.join(c for c in output_label if c.isalnum())
    expression = (
        f"{floor:.6f}+{sigma - floor:.6f}*"
        f"sin(PI*clip(({time_symbol})/{duration:.6f},0,1))"
    )
    expression = expression.replace(',', '\\\\,')
    filters.append(
        f"[{source_label}]sendcmd=c='0-86400 [expr] gblur@{target} sigma {expression}',"
        f"gblur@{target}=sigma=0:steps=1[{output_label}]"
    )
    return output_label


def _angular_unfold_mask_expression(
    angle_degrees: float,
    center_x: float,
    center_y: float,
    progress: str,
    width: int,
    height: int,
    perspective: float,
) -> str:
    unit_x = cos(radians(angle_degrees))
    unit_y = sin(radians(angle_degrees))
    center_px = center_x * width
    center_py = center_y * height
    projections = [
        (x - center_px) * unit_x + (y - center_py) * unit_y
        for x, y in ((0, 0), (width, 0), (0, height), (width, height))
    ]
    minimum = min(projections)
    maximum = max(projections)
    # Extend the sweep beyond both projected bounds. This makes the first mask
    # exactly empty and the final mask exactly opaque despite edge feathering.
    feather = max(2.0, min(width, height) * (0.012 + 0.038 * perspective))
    threshold = (
        f"({minimum - feather:.6f}+"
        f"{maximum - minimum + 2 * feather:.6f}*({progress}))"
    )
    coordinate = (
        f"((X-{center_px:.6f})*{unit_x:.9f}+"
        f"(Y-{center_py:.6f})*{unit_y:.9f})"
    )
    return f"clip((({threshold})-({coordinate}))/{feather:.6f}+0.5,0,1)"


def _append_movement_layer(
    filters: list[str],
    output_label: str,
    input_index: int,
    spec,
    clip: TimelineClip,
    media,
    project: Project,
    *,
    duration: int,
    width: int,
    height: int,
    fps: str,
    namespace: str,
    preview: bool,
) -> None:
    local = _static_transition_clip(clip, clip.timeline_start_us)
    if spec.hold_frame:
        chain = static_frame_chain(
            f"{input_index}:v:0", media, duration_us=duration, fps=fps,
            start_seconds="0",
            working_size=still_working_size(media, local, width, height)
            if media.is_image else None,
        )
    else:
        chain = [
            f"[{input_index}:v:0]trim=start=0:duration={spec.source_duration_us / 1_000_000:.6f}",
            f"setpts=(PTS-STARTPTS)/{clip.speed_percent / 100.0:.9f}",
        ]
    chain = apply_clip_visual_plan(
        filters, chain, local, media, namespace=namespace, time_expression="T"
    )
    chain.extend(_static_transform_filters(
        local, media, width, height, preview=preview, transition_scale=None
    ))
    chain = apply_clip_effects(
        filters, chain, local, out_width=width, out_height=height,
        namespace=f"{namespace}_fx",
        media=media,
    )
    chain.append(f"fps={fps}")
    if spec.pad_before_us or spec.pad_after_us:
        chain.append(
            "tpad=start_mode=clone:stop_mode=clone:"
            f"start_duration={spec.pad_before_us / 1_000_000:.6f}:"
            f"stop_duration={spec.pad_after_us / 1_000_000:.6f}"
        )
    raw = f"{output_label}_raw"
    chain.extend([
        f"trim=duration={duration / 1_000_000:.6f}",
        f"setpts=PTS-STARTPTS[{raw}]",
    ])
    filters.append(",".join(chain))
    canvas = f"{output_label}_canvas"
    filters.append(
        f"color=c=black@0:s={width}x{height}:r={fps}:"
        f"d={duration / 1_000_000:.6f},format=rgba[{canvas}]"
    )
    x, y = _position_expressions(local, project, width, height, preview)
    filters.append(overlay_filter(canvas, raw, output_label, x, y))


def _append_visible_movement_layer(
    filters: list[str],
    source_label: str,
    output_label: str,
    *,
    start_us: int,
    duration: int,
) -> None:
    visible_start_us = max(0, int(start_us))
    phase_offset_us = max(0, -int(start_us))
    visible_duration_us = max(1, int(duration) - phase_offset_us)
    filters.append(
        f"[{source_label}]trim=start={visible_start_us / 1_000_000:.6f}:"
        f"duration={visible_duration_us / 1_000_000:.6f},"
        f"setpts=PTS-STARTPTS+{phase_offset_us / 1_000_000:.6f}/TB,"
        f"format=rgba[{output_label}]"
    )


def _append_procedural_handle_window(
    filters: list[str],
    source_label: str,
    window: ProceduralRenderWindow,
    output_label: str,
) -> str:
    """Select the part of a carrier that belongs to the current preview.

    The carrier and the animation clock are advanced together exactly once.
    This replaces the former negative-PTS composition that made frame-counted
    transforms restart when playback began inside an active transition.
    """

    filters.append(
        f"[{source_label}]trim=start={window.phase_seconds:.9f}:"
        f"duration={window.render_seconds:.9f},"
        f"setpts=PTS-STARTPTS,format=rgba[{output_label}]"
    )
    return output_label


def _append_full_frame_scale(
    filters: list[str],
    source_label: str,
    scale: str,
    width: int,
    height: int,
    output_label: str,
) -> str:
    filters.append(
        f"[{source_label}]scale="
        f"w='max({width},trunc(iw*({scale})/2)*2)':"
        f"h='max({height},trunc(ih*({scale})/2)*2)':eval=frame,"
        f"crop={width}:{height}:(iw-{width})/2:(ih-{height})/2,"
        f"setsar=1,format=rgba[{output_label}]"
    )
    return output_label


def _append_zoom_out_transition(
    filters: list[str],
    current_video: str,
    project: Project,
    transition: TimelineTransition,
    outgoing: TimelineClip,
    incoming: TimelineClip,
    *,
    specs_by_key: dict,
    transition_input_indices: dict[str, int],
    cut: int,
    duration: int,
    width: int,
    height: int,
    fps: str,
    namespace_prefix: str,
    serial: int,
    preview: bool,
) -> tuple[str, int]:
    """Let the incoming shot zoom back smoothly while the outgoing fades."""

    alignment = resolved_transition_alignment(project, transition)
    before = alignment == "before"
    start = cut - duration if before else cut
    handle_role = "incoming" if before else "outgoing"
    handle_clip = incoming if before else outgoing
    spec = specs_by_key.get(transition_stream_key(transition.id, handle_role))
    input_index = transition_input_indices.get(
        transition_stream_key(transition.id, handle_role)
    )
    media = project.media.get(handle_clip.media_id)
    if spec is None or input_index is None or media is None:
        return current_video, serial

    window = ProceduralRenderWindow.from_ffmpeg(
        start,
        duration,
        fps,
        preview_origin_us=transition.preview_origin_us,
    )

    base = f"trzbase{namespace_prefix}{serial}"
    visible_source = f"trzvisible{namespace_prefix}{serial}"
    filters.append(f"[{current_video}]split=2[{base}][{visible_source}]")
    full_handle_label = f"trzoom{namespace_prefix}{serial}_{handle_role}_full"
    _append_movement_layer(
        filters, full_handle_label, input_index, spec, handle_clip, media, project,
        duration=duration, width=width, height=height, fps=fps,
        namespace=f"{namespace_prefix}_zoom_out_{serial}_{handle_role}",
        preview=preview,
    )
    handle_label = _append_procedural_handle_window(
        filters,
        full_handle_label,
        window,
        f"trzoom{namespace_prefix}{serial}_{handle_role}",
    )
    live_label = f"trzoom{namespace_prefix}{serial}_live"
    _append_visible_movement_layer(
        filters,
        visible_source,
        live_label,
        start_us=window.placement_us,
        duration=max(1, round(window.render_seconds * 1_000_000)),
    )
    out_label, in_label = (
        (live_label, handle_label) if before else (handle_label, live_label)
    )

    clock = window.clock
    seconds = window.render_seconds
    motion_seconds = clock.final_frame_seconds
    parameters = normalize_recipe_parameters(
        transition.kind, transition.recipe_parameters
    )
    progress_T = _eased_progress_expression(
        window.time_symbol("T"), motion_seconds, transition.easing,
        acceleration=float(parameters.get("curve_acceleration", 50.0)),
        deceleration=float(parameters.get("curve_deceleration", 50.0)),
    )
    frame_symbol = window.frame_time_symbol()
    progress_on = _eased_progress_expression(
        frame_symbol, motion_seconds, transition.easing,
        acceleration=float(parameters.get("curve_acceleration", 50.0)),
        deceleration=float(parameters.get("curve_deceleration", 50.0)),
    )
    amount = max(
        0.08,
        float(parameters.get("zoom_amount_percent", 8.0)) / 100.0,
    )
    settled_in = _append_pivot_full_frame_scale(
        filters,
        in_label,
        f"(1+{amount * 1.6:.6f}*(1-clip(({progress_on}),0,1)))",
        width,
        height,
        0.5,
        0.5,
        fps,
        f"trzsettle{namespace_prefix}{serial}i",
    )
    faded_out = _append_uniform_dynamic_opacity(
        filters,
        out_label,
        f"(1-clip(({progress_T}),0,1))",
        width,
        height,
        fps,
        seconds,
        f"trzfade{namespace_prefix}{serial}o",
    )

    canvas = f"trzcanvas{namespace_prefix}{serial}"
    first = f"trzfirst{namespace_prefix}{serial}"
    mixed = f"trzmix{namespace_prefix}{serial}"
    filters.append(
        f"color=c=black@0:s={width}x{height}:r={fps}:"
        f"d={seconds:.6f},format=rgba[{canvas}]"
    )
    filters.append(overlay_filter(canvas, settled_in, first, "0", "0"))
    filters.append(overlay_filter(first, faded_out, mixed, "0", "0"))
    shifted = f"trzshift{namespace_prefix}{serial}"
    filters.append(
        f"[{mixed}]trim=duration={seconds:.6f},"
        "setpts=PTS-STARTPTS"
        f"{_exact_timeline_offset_expression(window.placement_us)}[{shifted}]"
    )
    next_label = f"trmix{namespace_prefix}{serial}"
    filters.append(overlay_filter(base, shifted, next_label, "0", "0"))
    return next_label, serial + 1


def _movement_offsets(
    direction: str, progress: str, width: int, height: int
) -> tuple[str, str, str, str]:
    if direction == "right":
        return f"{width}*({progress})", "0", f"-{width}*(1-({progress}))", "0"
    if direction == "up":
        return "0", f"-{height}*({progress})", "0", f"{height}*(1-({progress}))"
    if direction == "down":
        return "0", f"{height}*({progress})", "0", f"-{height}*(1-({progress}))"
    return f"-{width}*({progress})", "0", f"{width}*(1-({progress}))", "0"


def _directional_wipe_filter(direction: str, progress: str) -> str:
    feather = "max(2,min(W,H)*0.012)"
    if direction == "right":
        edge, distance = f"W*({progress})", "X"
    elif direction == "up":
        edge, distance = f"H*(1-({progress}))", "Y"
    elif direction == "down":
        edge, distance = f"H*({progress})", "Y"
    else:
        edge, distance = f"W*(1-({progress}))", "X"
    if direction in {"left", "up"}:
        mask = f"clip((({distance})-({edge}))/({feather})+0.5,0,1)"
    else:
        mask = f"clip((({edge})-({distance}))/({feather})+0.5,0,1)"
    return (
        "geq=r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':"
        f"a='alpha(X,Y)*({mask})'"
    )


def _master_progress_expression(
    transition: TimelineTransition,
    duration: float,
    parameters: dict,
    *,
    symbol: str,
) -> str:
    # Coverage, opacity and masks must always advance monotonically. Applying
    # bounce or elasticity to this master phase made a shot become visible,
    # disappear, then reappear even though the transform itself looked valid.
    return _eased_progress_expression(
        symbol, duration, transition.easing,
        acceleration=float(parameters.get("curve_acceleration", 50.0)),
        deceleration=float(parameters.get("curve_deceleration", 50.0)),
    )


def _motion_progress_expression(
    transition: TimelineTransition,
    duration: float,
    parameters: dict,
    *,
    symbol: str,
) -> str:
    base = _master_progress_expression(
        transition, duration, parameters, symbol=symbol
    )
    overshoot = float(parameters.get("overshoot_percent", 0.0)) / 100.0
    bounce = float(parameters.get("bounce_percent", 0.0)) / 100.0
    elasticity = float(parameters.get("elasticity_percent", 0.0)) / 100.0
    if overshoot:
        base = f"(({base})+{overshoot:.6f}*sin(PI*({base}))*pow(({base}),2))"
    if bounce:
        base = (
            f"(({base})+{bounce:.6f}*sin(3*PI*({base}))*"
            f"pow(({base}),2)*(1-({base})))"
        )
    if elasticity:
        base = (
            f"(({base})+{elasticity * 0.18:.6f}*sin(6*PI*({base}))*"
            f"({base})*pow(1-({base}),2))"
        )
    return base


def _movement_progress_expression(
    transition: TimelineTransition,
    duration: float,
    parameters: dict,
    *,
    symbol: str,
) -> str:
    """Compatibility wrapper for movement-only recipes."""

    return _motion_progress_expression(
        transition, duration, parameters, symbol=symbol
    )


def _append_cut_bridge_transition(
    filters: list[str],
    current_video: str,
    transition: TimelineTransition,
    *,
    cut: int,
    duration: int,
    width: int,
    height: int,
    fps: str,
    namespace_prefix: str,
    serial: int,
) -> tuple[str, int]:
    """Transform the live timeline across a hard source hand-off.

    Optical transitions must not inherit a generic opacity dissolve.  This
    renderer takes one uninterrupted branch of the already-composited track:
    it contains the outgoing clip before the cut and the incoming clip after
    it.  A strong optical state at the midpoint hides that source change, then
    the exact same branch returns to its neutral state at the final frame.
    """

    start = cut - duration // 2
    window = ProceduralRenderWindow.from_ffmpeg(
        start,
        duration,
        fps,
        preview_origin_us=transition.preview_origin_us,
    )
    base = f"trbridgebase{namespace_prefix}{serial}"
    source = f"trbridgesource{namespace_prefix}{serial}"
    local = f"trbridgelocal{namespace_prefix}{serial}"
    placement_us = _frame_aligned_start_us(window.placement_us, fps)
    filters.append(f"[{current_video}]split=2[{base}][{source}]")
    filters.append(
        f"[{source}]trim=start={placement_us / 1_000_000:.6f}:"
        f"duration={window.render_seconds:.6f},"
        f"setpts=PTS-STARTPTS,format=rgba[{local}]"
    )

    motion_seconds = window.clock.final_frame_seconds
    # zoompan expressions do not expose FFmpeg's ordinary ``t`` timestamp;
    # they expose the output-frame counter ``on``. Drive scale from the same
    # phase-aware frame clock used by the rest of the procedural engine.
    progress = window.clock.eased_progress(
        window.frame_time_symbol(), transition.easing
    )
    pulse = f"sin(PI*clip(({progress}),0,1))"
    styled = local
    if transition.kind == "lens_blur":
        lens_output = f"trbridgelens{namespace_prefix}{serial}"
        blurred = _append_dynamic_motion_blur(
            filters,
            styled,
            100.0,
            motion_seconds,
            f"{lens_output}blurred",
            time_symbol=window.time_symbol("T"),
            minimum_sigma=0.08,
        )
        # Enforce an opaque hand-off. A few FFmpeg/driver combinations kept an
        # undefined alpha value when gblur returned exactly to sigma zero,
        # which appeared as a one-frame white flash at the endpoint.
        filters.append(
            f"[{blurred}]format=rgb24,format=rgba[{lens_output}]"
        )
        styled = lens_output
    else:
        amount = 0.20 if transition.kind == "zoom_soft" else 0.38
        styled = _append_pivot_full_frame_scale(
            filters,
            styled,
            f"(1+{amount:.6f}*({pulse}))",
            width,
            height,
            0.5,
            0.5,
            fps,
            f"trbridgezoom{namespace_prefix}{serial}",
        )
        styled = _append_dynamic_motion_blur(
            filters,
            styled,
            34.0 if transition.kind == "zoom_soft" else 58.0,
            motion_seconds,
            f"trbridgeblur{namespace_prefix}{serial}",
            time_symbol=window.time_symbol("T"),
        )

    shifted = f"trbridgeshift{namespace_prefix}{serial}"
    filters.append(
        f"[{styled}]trim=duration={window.render_seconds:.6f},"
        "setpts=PTS-STARTPTS"
        f"{_exact_timeline_offset_expression(placement_us)}[{shifted}]"
    )
    mixed = f"trmix{namespace_prefix}{serial}"
    filters.append(overlay_filter(base, shifted, mixed, "0", "0"))
    return mixed, serial + 1


def _append_composite_transition_effect(
    filters: list[str],
    current_video: str,
    transition: TimelineTransition,
    *,
    cut: int,
    duration: int,
    width: int,
    height: int,
    fps: str,
    namespace_prefix: str,
    serial: int,
    alignment: str,
) -> tuple[str, int]:
    """Style the already-composited transition without creating another cut.

    Blur and zoom used to be applied independently to the incoming and outgoing
    carrier streams.  At the edit point the styled carrier changed source even
    though opacity was continuous.  Applying the style after the reliable core
    crossfade keeps a single image stream throughout the whole effect.
    """

    start = _effect_start_us(cut, duration, alignment)
    seconds = max(1, int(duration)) / 1_000_000
    visible_start_us = max(0, start)
    phase_offset_us = max(0, -start)
    visible_duration_us = max(1, duration - phase_offset_us)
    base = f"trbase{namespace_prefix}{serial}"
    effect_source = f"trfxsrc{namespace_prefix}{serial}"
    filters.append(f"[{current_video}]split=2[{base}][{effect_source}]")

    label = f"trv{namespace_prefix}{serial}"
    chain = [
        f"[{effect_source}]trim=start={visible_start_us / 1_000_000:.6f}:"
        f"duration={visible_duration_us / 1_000_000:.6f}",
        f"setpts=PTS-STARTPTS+{phase_offset_us / 1_000_000:.6f}/TB",
    ]
    if transition.kind in {"blur_dissolve", "lens_blur"}:
        half = seconds / 2
        lens = transition.kind == "lens_blur"
        sigma = 9 if lens else 3
        opacity = 0.96 if lens else 0.82
        chain.extend(
            [
                f"gblur=sigma={sigma}:steps=2",
                *( ["eq=saturation=1.035:brightness=0.008"] if lens else [] ),
                "format=rgba",
                f"fade=t=in:st=0:d={half:.6f}:alpha=1",
                f"fade=t=out:st={half:.6f}:d={half:.6f}:alpha=1",
                f"colorchannelmixer=aa={opacity:.2f}",
            ]
        )
    else:
        scale = _composite_zoom_scale_expression(
            transition.kind,
            duration,
            easing=transition.easing,
            parameters=transition.recipe_parameters,
        )
        chain.extend(
            [
                "scale="
                f"w='max({width},trunc(iw*({scale})/2)*2)':"
                f"h='max({height},trunc(ih*({scale})/2)*2)':eval=frame",
                f"crop={width}:{height}:(iw-{width})/2:(ih-{height})/2",
                "setsar=1",
                "format=rgba",
            ]
        )
    chain.append(
        "setpts=PTS-STARTPTS"
        f"{_exact_timeline_offset_expression(visible_start_us)}[{label}]"
    )
    filters.append(",".join(chain))
    next_label = f"trmix{namespace_prefix}{serial}"
    filters.append(overlay_filter(base, label, next_label, "0", "0"))
    return next_label, serial + 1


def _composite_zoom_scale_expression(
    kind: str,
    duration_us: int,
    *,
    easing: str = "smooth",
    parameters: dict | None = None,
) -> str:
    duration = max(1, int(duration_us)) / 1_000_000
    normalized = normalize_recipe_parameters(kind, parameters)
    progress = _eased_progress_expression(
        "t", duration, easing,
        acceleration=float(normalized.get("curve_acceleration", 50.0)),
        deceleration=float(normalized.get("curve_deceleration", 50.0)),
    )
    if kind == "zoom_out_soft":
        amount = float(normalized.get("zoom_amount_percent", 8.0)) / 100.0
        return f"(1+{amount:.4f}*(1-({progress})))"
    # This bell has zero speed at both ends and no reset at the cut. The same
    # already-mixed picture zooms in, crosses the edit, then eases back out.
    pulse = f"(16*pow({progress},2)*pow(1-({progress}),2))"
    amount = 0.16 if kind == "zoom_impact" else 0.07
    return f"(1+{amount:.2f}*({pulse}))"


def _append_signature_overlay(
    filters: list[str],
    current_video: str,
    transition: TimelineTransition,
    *,
    cut: int,
    duration: int,
    width: int,
    height: int,
    fps: str,
    namespace_prefix: str,
    serial: int,
    alignment: str,
) -> tuple[str, int]:
    start = _effect_start_us(cut, duration, alignment)
    window = ProceduralRenderWindow.from_ffmpeg(
        start,
        duration,
        fps,
        preview_origin_us=transition.preview_origin_us,
    )
    seconds = window.clock.final_frame_seconds
    color = "black" if transition.kind == "cinema_shutter" else (
        "0xff9a4a" if transition.kind == "light_leak" else "white"
    )
    label = f"trv{namespace_prefix}{serial}"
    mask_width = 2 if transition.kind == "flash_bloom" else min(width, 160)
    mask_height = 2 if transition.kind == "flash_bloom" else max(
        2, round(height * mask_width / max(1, width))
    )
    expression = _signature_overlay_alpha_expression(
        transition.kind,
        seconds,
        easing=transition.easing,
        symbol=window.time_symbol("T"),
    )
    matte = f"trsigmatte{namespace_prefix}{serial}"
    solid = f"trsigsolid{namespace_prefix}{serial}"
    composed = f"trsigcomposed{namespace_prefix}{serial}"
    scale_flags = "neighbor" if transition.kind == "cinema_shutter" else "bilinear"
    filters.append(
        f"nullsrc=s={mask_width}x{mask_height}:r={fps}:"
        f"d={window.render_seconds:.6f},"
        f"format=gray,geq=lum='255*({expression})',"
        f"scale={width}:{height}:flags={scale_flags}[{matte}]"
    )
    filters.append(
        f"color=c={color}:s={width}x{height}:r={fps}:"
        f"d={window.render_seconds:.6f},"
        f"format=rgb24[{solid}]"
    )
    filters.append(f"[{solid}][{matte}]alphamerge[{composed}]")
    placement_us = _frame_aligned_start_us(window.placement_us, fps)
    filters.append(
        f"[{composed}]setpts=PTS-STARTPTS"
        f"{_exact_timeline_offset_expression(placement_us)}[{label}]"
    )
    next_label = f"trmix{namespace_prefix}{serial}"
    filters.append(overlay_filter(current_video, label, next_label, "0", "0"))
    return next_label, serial + 1


def _effect_start_us(cut: int, duration: int, alignment: str) -> int:
    if alignment == "before":
        return cut - duration
    if alignment == "after":
        return cut
    return cut - duration // 2


def _eased_progress_expression(
    symbol: str,
    duration: float,
    easing: str,
    *,
    acceleration: float = 50.0,
    deceleration: float = 50.0,
) -> str:
    local = f"clip({symbol}/{duration:.6f},0,1)"
    if easing == "linear":
        return local
    if easing == "ease_in":
        return f"pow({local},2)"
    if easing == "ease_out":
        return f"(1-pow(1-({local}),2))"
    if easing == "custom":
        accel_power = 1.0 + 2.0 * max(0.0, min(100.0, acceleration)) / 100.0
        decel_power = 1.0 + 2.0 * max(0.0, min(100.0, deceleration)) / 100.0
        return (
            f"if(lt({local},0.5),"
            f"0.5*pow(2*({local}),{accel_power:.4f}),"
            f"1-0.5*pow(2*(1-({local})),{decel_power:.4f}))"
        )
    return f"(6*pow({local},5)-15*pow({local},4)+10*pow({local},3))"


def _signature_overlay_alpha_filter(
    kind: str, duration_us: int, *, easing: str = "smooth"
) -> str:
    duration = max(1, int(duration_us)) / 1_000_000
    mask = _signature_overlay_alpha_expression(
        kind, duration, easing=easing, symbol="T"
    )
    return (
        "geq="
        "r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':"
        f"a='alpha(X,Y)*({mask})'"
    )


def _signature_overlay_alpha_expression(
    kind: str,
    duration: float,
    *,
    easing: str = "smooth",
    symbol: str = "T",
) -> str:
    progress = f"clip(({symbol})/{max(0.000001, duration):.9f},0,1)"
    eased = _eased_progress_expression(symbol, duration, easing)
    pulse = f"pow(sin(PI*({progress})),2)"
    # Light-authored transitions need their own opaque bridge at the edit.
    # Without it, the travelling highlight sits on top of a visible hard cut;
    # using a generic dissolve instead would erase the transition's identity.
    light_bridge = f"pow(sin(PI*({progress})),4)"
    if kind == "cinema_shutter":
        thickness = f"(H/2+1)*({pulse})"
        mask = f"if(lt(Y,{thickness})+gte(Y,H-({thickness})),1,0)"
    elif kind == "light_sweep":
        center = f"W*(-0.12+1.24*({eased}))"
        core = f"exp(-pow((X-({center}))/max(2,W*0.025),2))"
        halo = f"exp(-pow((X-({center}))/max(4,W*0.095),2))"
        # A narrow white core plus a softer halo reads as a moving reflection,
        # instead of the former full-frame flash that stalled on large frames.
        sweep = f"({pulse})*min(0.82,0.62*({core})+0.20*({halo}))"
        mask = f"max(({light_bridge}),({sweep}))"
    elif kind == "light_leak":
        center_x = f"W*(0.08+0.65*({eased}))"
        center_y = "H*0.82"
        spread = "hypot(W,H)*0.48"
        glow = (
            f"clip(1-hypot(X-({center_x}),Y-({center_y}))/({spread}),0,1)"
        )
        leak = f"0.38*({pulse})*(0.03+0.97*({glow}))"
        mask = f"max(({light_bridge}),({leak}))"
    else:
        # Bloom is a real optical flash, not a crossfade with a pale overlay.
        # The short clipped plateau reaches full white and completely hides
        # the hard source change at the edit point.
        mask = f"min(1,1.35*pow(sin(PI*({progress})),3))"
    return mask


def _matte_alpha_filter(first_us: int, hold_us: int, second_us: int) -> str:
    first = max(1, int(first_us)) / 1_000_000
    hold_end = (max(1, int(first_us)) + max(0, int(hold_us))) / 1_000_000
    second = max(1, int(second_us)) / 1_000_000
    rise_progress = f"clip(T/{first:.6f},0,1)"
    fall_progress = f"clip((T-{hold_end:.6f})/{second:.6f},0,1)"
    rise = f"(0.5-0.5*cos(PI*({rise_progress})))"
    fall = f"(0.5+0.5*cos(PI*({fall_progress})))"
    amount = f"if(lt(T,{first:.6f}),{rise},if(lt(T,{hold_end:.6f}),1,{fall}))"
    return (
        "geq="
        "r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':"
        f"a='alpha(X,Y)*({amount})'"
    )


def _frame_duration_us(fps: str) -> int:
    try:
        numerator_text, denominator_text = str(fps).split("/", 1)
        numerator = max(1, int(numerator_text))
        denominator = max(1, int(denominator_text))
    except (TypeError, ValueError):
        numerator, denominator = 25, 1
    return max(1, round(1_000_000 * denominator / numerator))


def _frame_aligned_start_us(position_us: int, fps: str) -> int:
    """Place a generated layer on the first real frame at/after its start.

    A procedural layer can start between two output frames (1.750 s at 25 fps,
    for example). Normalising its PTS to that fractional instant makes its
    source frames arrive one frame early through FFmpeg's framesync. Aligning
    only the placement—not the authored duration or progress—to the next
    output frame preserves the cut and makes preview seeks match export.
    """

    position = max(0, int(position_us))
    if position == 0:
        return 0
    try:
        numerator_text, denominator_text = str(fps).split("/", 1)
        numerator = max(1, int(numerator_text))
        denominator = max(1, int(denominator_text))
    except (TypeError, ValueError):
        numerator, denominator = 25, 1
    scale = 1_000_000 * denominator
    ticks = (position * numerator + scale - 1) // scale
    return max(0, round(ticks * scale / numerator))


def _transition_stream_offset_ticks(
    transition: TimelineTransition,
    local_stream_start_us: int,
    fps: str,
) -> int:
    """Quantize both halves of a centred transition on one frame clock.

    Classic crossfades and colour mattes are built from two complementary
    source handles.  Computing their global start and preview origin on the
    same positive clock keeps their preview-seek phase identical to export.
    One-sided transition layers must use `_exact_timeline_offset_expression`
    instead because they are composited over an exact-positioned live clip.
    """

    try:
        num_text, den_text = str(fps).split("/", 1)
        numerator = max(1, int(num_text))
        denominator = max(1, int(den_text))
    except (TypeError, ValueError):
        numerator, denominator = 25, 1
    origin_us = max(0, int(getattr(transition, "preview_origin_us", 0)))
    global_start_us = max(0, int(local_stream_start_us) + origin_us)
    scale = 1_000_000 * denominator
    global_ticks = (global_start_us * numerator + scale // 2) // scale
    origin_ticks = (origin_us * numerator + scale // 2) // scale
    return int(global_ticks - origin_ticks)


def _exact_timeline_offset_expression(local_stream_start_us: int) -> str:
    """Return an exact signed FFmpeg PTS offset in the local timeline clock.

    Every transition layer must use the same seconds/TB placement as the
    ordinary clip compositor.  Converting either side independently to frame
    ticks is unsafe for fractional source rates or a preview slice beginning
    between two frames: one layer can be quantized one output frame later and
    make the underlying image flash before the transition resumes.
    """

    seconds = int(local_stream_start_us) / 1_000_000
    sign = "+" if seconds >= 0 else ""
    return f"{sign}{seconds:.6f}/TB"


def _static_transition_clip(clip: TimelineClip, cut_us: int) -> TimelineClip:
    value = TimelineClip.from_dict(clip.to_dict())
    # Transition preroll uses the incoming clip's first visible state. This
    # avoids starting keyframe animations before their actual edit point.
    for name in list(value.property_keyframes):
        if name.startswith("effect:"):
            effect = value.effect(name[len("effect:"):])
            if effect is not None:
                effect.amount = clip.property_value_at(name, clip.timeline_start_us)
            continue
        if hasattr(value, name):
            try:
                setattr(value, name, clip.property_value_at(name, clip.timeline_start_us))
            except Exception:
                pass
    value.property_keyframes = {}
    value.video_fade_in_us = 0
    value.video_fade_out_us = 0
    return value


def _position_expressions(
    clip: TimelineClip,
    project: Project,
    width: int,
    height: int,
    preview: bool,
) -> tuple[str, str]:
    if preview:
        sx = width / max(1, project.settings.width)
        sy = height / max(1, project.settings.height)
    else:
        sx = width / max(1, project.settings.width)
        sy = height / max(1, project.settings.height)
    return f"{clip.position_x * sx:.3f}", f"{clip.position_y * sy:.3f}"


def _static_transform_filters(
    clip: TimelineClip,
    media,
    width: int,
    height: int,
    *,
    preview: bool,
    transition_scale: str | None = None,
) -> list[str]:
    filters = [
        f"scale={width}:{height}:force_original_aspect_ratio=decrease:flags="
        + (PREVIEW_SCALE_FLAGS if preview else "bicubic"),
    ]
    scale = max(0.01, float(clip.scale_percent) / 100.0)
    if abs(scale - 1.0) > 0.000001:
        filters.append(
            f"scale='max(2,trunc(iw*{scale:.6f}/2)*2)':'max(2,trunc(ih*{scale:.6f}/2)*2)'"
        )
    if transition_scale:
        filters.append(
            "scale="
            f"w='max(2,trunc(iw*({transition_scale})/2)*2)':"
            f"h='max(2,trunc(ih*({transition_scale})/2)*2)':"
            "eval=frame"
        )
    filters.extend(["setsar=1", "format=rgba"])
    angle = float(clip.rotation_degrees)
    if abs(angle) > 0.000001:
        expr = f"{angle:.6f}*PI/180"
        filters.append(
            f"rotate={expr}:ow='ceil(rotw({expr})/2)*2':oh='ceil(roth({expr})/2)*2':c=black@0"
        )
    opacity = max(0.0, min(1.0, float(clip.opacity_percent) / 100.0))
    if opacity < 0.999999:
        filters.append(f"colorchannelmixer=aa={opacity:.6f}")
    return filters
