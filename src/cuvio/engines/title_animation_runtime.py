from __future__ import annotations

from math import cos, exp, pi, sin

from cuvio.core.models import TitleClip
from cuvio.core.keyframes import PropertyKeyframe
from cuvio.core.title_animation import (
    TitleAnimationContribution,
    TitleAnimationPlan,
    TitleAnimationRange,
    effective_title_property,
)
from cuvio.core.title_animation_catalog import (
    normalized_title_animation_repetitions,
    normalized_title_animation_speed,
)


_OPACITY_EFFECTS = {
    "fade_in", "slide_in", "zoom_in", "pop", "rise_settle",
    "fade_out", "slide_out", "zoom_out",
    "drop_in", "drop_out", "bounce_in", "bounce_out",
    "whip_in", "whip_out", "spin_in", "spin_out",
    "blur_in", "blur_out", "elastic_in",
    "swing", "flip_in", "flip_out", "spiral_in", "spiral_out",
}
_SCALE_EFFECTS = {
    "zoom_in", "pop", "zoom_out", "pulse", "breathing",
    "bounce_in", "bounce_out", "spin_in", "spin_out",
    "elastic_in", "impact",
    "spiral_in", "spiral_out",
}
_AXIS_SCALE_EFFECTS = {"flip_in", "flip_out", "rubber_band"}
_CROP_EFFECTS = {"reveal", "wipe_out"}
_POSITION_EFFECTS = {
    "slide_in", "slide_out", "rise_settle", "drop_in", "drop_out",
    "whip_in", "whip_out",
    "swing", "flip_in", "flip_out", "spiral_in", "spiral_out",
    "shake", "wobble",
}
_ROTATION_EFFECTS = {
    "spin_in", "spin_out", "swing", "spiral_in", "spiral_out", "wobble",
}
_BLUR_EFFECTS = {"whip_in", "whip_out", "blur_in", "blur_out"}
_TEXTURE_EFFECTS = {"typewriter", "word_bounce", "letter_fade"}


def _parameter(slot, name: str, fallback: float, minimum: float, maximum: float) -> float:
    try:
        value = float(slot.parameters.get(name, fallback))
    except (TypeError, ValueError):
        value = fallback
    return max(minimum, min(maximum, value))


def _direction(slot, fallback: str) -> str:
    value = str(slot.parameters.get("direction", fallback)).lower().strip()
    return value if value in {"left", "right", "up", "down"} else fallback


def _slot_repetitions(slot) -> int:
    return normalized_title_animation_repetitions(
        slot.parameters.get("repetitions", 1)
    )


def _repeated_progress(slot, progress: float) -> float:
    """Map an Accent range to one or more complete deterministic cycles."""

    p = max(0.0, min(1.0, float(progress)))
    repetitions = _slot_repetitions(slot)
    if repetitions <= 1 or p >= 1.0:
        return p
    local = (p * repetitions) % 1.0
    speed = normalized_title_animation_speed(
        slot.parameters.get("speed_percent", 100)
    ) / 100.0
    # Repetitions define a regular cadence over the available title duration.
    # Speed only reshapes each cycle, keeping its start and end locked to the
    # cadence so cycles never bunch up or stop early.
    if speed >= 1.0:
        return 1.0 - (1.0 - local) ** speed
    return local ** (1.0 / max(0.01, speed))


def _smooth(progress: float) -> float:
    p = max(0.0, min(1.0, float(progress)))
    return p * p * (3.0 - 2.0 * p)


def _ease_out(progress: float) -> float:
    p = max(0.0, min(1.0, float(progress)))
    return 1.0 - (1.0 - p) ** 3


def _ease_in(progress: float) -> float:
    p = max(0.0, min(1.0, float(progress)))
    return p ** 3


def _back_out(progress: float) -> float:
    p = max(0.0, min(1.0, float(progress))) - 1.0
    overshoot = 1.15
    return 1.0 + (overshoot + 1.0) * p ** 3 + overshoot * p ** 2


def _damped(progress: float, oscillations: float, damping: float) -> float:
    p = max(0.0, min(1.0, float(progress)))
    return exp(-damping * p) * sin(2.0 * pi * oscillations * p)


def _blur_angle(direction: str) -> float:
    return {
        "left": 180.0,
        "right": 0.0,
        "up": -90.0,
        "down": 90.0,
    }.get(direction, 0.0)


def _estimated_title_size(
    title: TitleClip, frame_width: int, frame_height: int
) -> tuple[float, float]:
    lines = title.text.splitlines() or [title.text or " "]
    font_size = max(4.0, float(title.style.font_size_px))
    width = max(len(line) for line in lines) * font_size * 0.54
    width = min(frame_width * title.style.maximum_width_percent / 100.0, width)
    height = len(lines) * font_size * max(0.5, title.style.line_spacing_multiplier)
    return max(font_size, width), min(frame_height * 0.8, max(font_size, height))


def _swing_angle(slot, progress: float) -> float:
    strength = _parameter(slot, "angle", 16.0, 2.0, 45.0)
    p = max(0.0, min(1.0, progress))
    return -strength * (1.0 - p) * exp(-2.4 * p) * cos(3.0 * pi * p)


def _swing_offsets(
    title: TitleClip,
    slot,
    progress: float,
    frame_width: int,
    frame_height: int,
) -> tuple[float, float, float]:
    width, height = _estimated_title_size(title, frame_width, frame_height)
    anchor = str(slot.parameters.get("direction", "top_center")).lower().strip()
    qx = -width / 2.0 if anchor == "top_left" else width / 2.0 if anchor == "top_right" else 0.0
    qy = -height / 2.0
    angle = _swing_angle(slot, progress)
    radians = angle * pi / 180.0
    rotated_x = qx * cos(radians) - qy * sin(radians)
    rotated_y = qx * sin(radians) + qy * cos(radians)
    return qx - rotated_x, qy - rotated_y, angle


def _effect_range(
    title: TitleClip,
    plan: TitleAnimationPlan,
    category: str,
    effect_id: str,
) -> TitleAnimationRange | None:
    result = plan.range_for(category)
    if result is None:
        return result
    slot = title.animation.slot(category)
    # Multiple Accent cycles are a cadence, not one short animation multiplied
    # inside its old centred range. Distribute them over the whole stable title
    # section so e.g. four cycles on four seconds start once per second in both
    # the reader and FFmpeg export graph.
    if category == "accent" and slot is not None and _slot_repetitions(slot) > 1:
        entry = plan.range_for("entry")
        exit_range = plan.range_for("exit")
        start = entry.end_frame if entry is not None else 0
        end = exit_range.start_frame if exit_range is not None else plan.total_frames
        if end > start:
            return TitleAnimationRange("accent", start, end, end - start)
        return result
    if effect_id != "breathing":
        return result
    # Historical Breathing slots fill the complete stable section of the
    # title. Slots edited in the V0.4.7.6.3 gallery carry explicit controls
    # and therefore use their requested, centred duration.
    if slot is not None and (
        "speed_percent" in slot.parameters or "repetitions" in slot.parameters
    ):
        return result
    entry = plan.range_for("entry")
    exit_range = plan.range_for("exit")
    start = entry.end_frame if entry is not None else 0
    end = exit_range.start_frame if exit_range is not None else plan.total_frames
    if end <= start:
        return result
    return TitleAnimationRange("accent", start, end, end - start)


def title_animation_affects_property(title: TitleClip, property_name: str) -> bool:
    for category in ("entry", "accent", "exit"):
        slot = title.animation.slot(category)
        if slot is None or not slot.enabled:
            continue
        effect_id = slot.effect_id
        if property_name == "opacity_percent" and effect_id in _OPACITY_EFFECTS:
            return True
        if property_name == "scale_percent" and effect_id in _SCALE_EFFECTS:
            return True
        if property_name in {"scale_x_percent", "scale_y_percent"} and effect_id in _AXIS_SCALE_EFFECTS:
            return True
        if property_name in {"position_x", "position_y"} and effect_id in _POSITION_EFFECTS:
            return True
        if property_name in {"crop_left_percent", "crop_right_percent"} and effect_id in _CROP_EFFECTS:
            return True
        if property_name == "rotation_degrees" and effect_id in _ROTATION_EFFECTS:
            return True
        if property_name in {
            "directional_blur_px", "directional_blur_angle_degrees"
        } and effect_id in _BLUR_EFFECTS:
            return True
    return False


def _slot_contribution(
    title: TitleClip,
    slot,
    effect_range: TitleAnimationRange,
    frame: int,
    frame_width: int,
    frame_height: int,
) -> TitleAnimationContribution:
    p = _repeated_progress(slot, effect_range.progress(frame))
    effect = slot.effect_id
    horizontal = _parameter(slot, "distance", min(240.0, frame_width * 0.12), 8.0, frame_width * 0.8)
    vertical = _parameter(slot, "distance", min(180.0, frame_height * 0.12), 8.0, frame_height * 0.8)
    if effect == "fade_in":
        return TitleAnimationContribution(opacity_factor=_smooth(p))
    if effect == "fade_out":
        return TitleAnimationContribution(opacity_factor=1.0 - _smooth(p))
    if effect in {"slide_in", "slide_out"}:
        direction = _direction(slot, "left" if effect == "slide_in" else "right")
        distance = horizontal if direction in {"left", "right"} else vertical
        sign = -1.0 if direction in {"left", "up"} else 1.0
        ratio = 1.0 - _ease_out(p) if effect == "slide_in" else _ease_in(p)
        offset = sign * distance * ratio
        opacity = _smooth(p) if effect == "slide_in" else 1.0 - _smooth(p)
        return TitleAnimationContribution(
            position_x_offset=offset if direction in {"left", "right"} else 0.0,
            position_y_offset=offset if direction in {"up", "down"} else 0.0,
            opacity_factor=opacity,
        )
    if effect == "zoom_in":
        eased = _ease_out(p)
        return TitleAnimationContribution(
            scale_factor=0.85 + 0.15 * eased,
            opacity_factor=_smooth(p),
        )
    if effect == "zoom_out":
        eased = _ease_in(p)
        return TitleAnimationContribution(
            scale_factor=1.0 - 0.15 * eased,
            opacity_factor=1.0 - _smooth(p),
        )
    if effect == "pop":
        eased = _back_out(p)
        return TitleAnimationContribution(
            scale_factor=0.82 + 0.18 * eased,
            opacity_factor=min(1.0, p * 3.0),
        )
    if effect == "rise_settle":
        distance = _parameter(slot, "distance", min(96.0, frame_height * 0.08), 8.0, frame_height * 0.5)
        return TitleAnimationContribution(
            position_y_offset=distance * (1.0 - _back_out(p)),
            opacity_factor=_smooth(p),
        )
    if effect == "reveal":
        hidden = 99.0 * (1.0 - _smooth(p))
        if _direction(slot, "left") == "right":
            return TitleAnimationContribution(crop_left_offset_percent=hidden)
        return TitleAnimationContribution(crop_right_offset_percent=hidden)
    if effect == "wipe_out":
        hidden = 99.0 * _smooth(p)
        if _direction(slot, "right") == "left":
            return TitleAnimationContribution(crop_right_offset_percent=hidden)
        return TitleAnimationContribution(crop_left_offset_percent=hidden)
    if effect == "pulse":
        strength = _parameter(slot, "strength", 0.045, 0.005, 0.15)
        return TitleAnimationContribution(scale_factor=1.0 + strength * sin(pi * p))
    if effect == "breathing":
        strength = _parameter(slot, "strength", 0.025, 0.005, 0.08)
        cycles = (
            1
            if "repetitions" in slot.parameters
            else max(1, round(effect_range.duration_frames / 50.0))
        )
        return TitleAnimationContribution(
            scale_factor=1.0 + strength * sin(2.0 * pi * cycles * p)
        )
    if effect == "drop_in":
        distance = _parameter(slot, "distance", min(150.0, frame_height * 0.14), 8.0, frame_height * 0.7)
        settle = (1.0 - _back_out(p)) * -distance
        return TitleAnimationContribution(
            position_y_offset=settle,
            opacity_factor=min(1.0, p * 2.5),
        )
    if effect == "drop_out":
        distance = _parameter(slot, "distance", min(150.0, frame_height * 0.14), 8.0, frame_height * 0.7)
        return TitleAnimationContribution(
            position_y_offset=distance * _ease_in(p),
            opacity_factor=1.0 - _smooth(p),
        )
    if effect == "bounce_in":
        scale = 1.0 - 0.26 * (1.0 - _ease_out(p)) + 0.08 * _damped(p, 1.5, 3.4)
        return TitleAnimationContribution(
            scale_factor=scale,
            opacity_factor=min(1.0, p * 3.0),
        )
    if effect == "bounce_out":
        anticipation = 0.035 * sin(pi * min(1.0, p * 2.0))
        return TitleAnimationContribution(
            scale_factor=1.0 + anticipation - 0.28 * _ease_in(p),
            opacity_factor=1.0 - _smooth(p),
        )
    if effect in {"whip_in", "whip_out"}:
        incoming = effect == "whip_in"
        direction = _direction(slot, "left" if incoming else "right")
        distance = _parameter(
            slot, "distance",
            min(360.0, frame_width * 0.22) if direction in {"left", "right"} else min(240.0, frame_height * 0.22),
            16.0,
            (frame_width if direction in {"left", "right"} else frame_height) * 0.9,
        )
        sign = -1.0 if direction in {"left", "up"} else 1.0
        ratio = (1.0 - _ease_out(p)) if incoming else _ease_in(p)
        blur_peak = _parameter(slot, "blur", 14.0, 0.0, 48.0)
        blur = blur_peak * sin(pi * p)
        return TitleAnimationContribution(
            position_x_offset=sign * distance * ratio if direction in {"left", "right"} else 0.0,
            position_y_offset=sign * distance * ratio if direction in {"up", "down"} else 0.0,
            opacity_factor=_smooth(p) if incoming else 1.0 - _smooth(p),
            directional_blur_offset_px=blur,
            directional_blur_angle_offset_degrees=_blur_angle(direction),
        )
    if effect in {"spin_in", "spin_out"}:
        incoming = effect == "spin_in"
        direction = _direction(slot, "right")
        sign = -1.0 if direction == "left" else 1.0
        angle = _parameter(slot, "angle", 22.0, 2.0, 120.0)
        ratio = 1.0 - _ease_out(p) if incoming else _ease_in(p)
        return TitleAnimationContribution(
            rotation_offset_degrees=sign * angle * ratio,
            scale_factor=(0.86 + 0.14 * _ease_out(p)) if incoming else (1.0 - 0.16 * _ease_in(p)),
            opacity_factor=_smooth(p) if incoming else 1.0 - _smooth(p),
        )
    if effect in {"blur_in", "blur_out"}:
        incoming = effect == "blur_in"
        direction = _direction(slot, "right")
        blur_peak = _parameter(slot, "blur", 16.0, 0.0, 64.0)
        blur = blur_peak * (1.0 - _ease_out(p) if incoming else _ease_in(p))
        return TitleAnimationContribution(
            opacity_factor=_smooth(p) if incoming else 1.0 - _smooth(p),
            directional_blur_offset_px=blur,
            directional_blur_angle_offset_degrees=_blur_angle(direction),
        )
    if effect == "elastic_in":
        scale = 1.0 - 0.28 * (1.0 - p) * exp(-2.2 * p) * cos(4.0 * pi * p)
        return TitleAnimationContribution(
            scale_factor=scale,
            opacity_factor=min(1.0, p * 3.0),
        )
    if effect == "impact":
        strength = _parameter(slot, "strength", 0.075, 0.01, 0.18)
        envelope = sin(pi * p) ** 2
        return TitleAnimationContribution(
            scale_factor=1.0 + strength * envelope,
        )
    if effect == "swing":
        dx, dy, angle = _swing_offsets(
            title, slot, p, frame_width, frame_height
        )
        return TitleAnimationContribution(
            position_x_offset=dx,
            position_y_offset=dy,
            rotation_offset_degrees=angle,
            opacity_factor=min(1.0, p * 3.0),
        )
    if effect in {"flip_in", "flip_out"}:
        incoming = effect == "flip_in"
        direction = _direction(slot, "right")
        sign = -1.0 if direction == "left" else 1.0
        eased = _ease_out(p) if incoming else _ease_in(p)
        depth = eased if incoming else 1.0 - eased
        theta = (1.0 - depth) * 88.0
        return TitleAnimationContribution(
            position_x_offset=sign * frame_width * 0.025 * (1.0 - depth),
            scale_x_factor=max(0.08, abs(cos(theta * pi / 180.0))),
            scale_y_factor=0.94 + 0.06 * depth,
            opacity_factor=_smooth(p) if incoming else 1.0 - _smooth(p),
        )
    if effect in {"spiral_in", "spiral_out"}:
        incoming = effect == "spiral_in"
        direction = str(slot.parameters.get("direction", "clockwise")).lower().strip()
        sign = -1.0 if direction == "counterclockwise" else 1.0
        travel = 1.0 - _ease_out(p) if incoming else _ease_in(p)
        radius = _parameter(slot, "radius", min(frame_width, frame_height) * 0.1, 8.0, min(frame_width, frame_height) * 0.3)
        theta = sign * pi * travel
        angle = _parameter(slot, "angle", 140.0, 20.0, 270.0)
        return TitleAnimationContribution(
            position_x_offset=radius * travel * cos(theta),
            position_y_offset=radius * 0.55 * travel * sin(theta),
            rotation_offset_degrees=sign * angle * travel * (-1.0 if incoming else 1.0),
            scale_factor=(0.72 + 0.28 * _ease_out(p)) if incoming else (1.0 - 0.28 * _ease_in(p)),
            opacity_factor=_smooth(p) if incoming else 1.0 - _smooth(p),
        )
    if effect == "shake":
        # 12 project pixels become only 6 px in a 1080p export from a 4K
        # project. Keep the default controlled, but large enough to survive
        # downscaling and H.264 compression.
        amplitude = _parameter(slot, "strength", 24.0, 1.0, 48.0)
        envelope = sin(pi * p) ** 2
        return TitleAnimationContribution(
            position_x_offset=amplitude * envelope * sin(10.0 * pi * p),
            position_y_offset=amplitude * 0.35 * envelope * sin(14.0 * pi * p + pi / 3.0),
        )
    if effect == "wobble":
        amplitude = _parameter(slot, "strength", 9.0, 1.0, 28.0)
        angle = _parameter(slot, "angle", 3.5, 0.5, 10.0)
        envelope = sin(pi * p) ** 2
        wave = envelope * sin(6.0 * pi * p)
        return TitleAnimationContribution(
            position_x_offset=amplitude * wave,
            rotation_offset_degrees=angle * wave,
        )
    if effect == "rubber_band":
        strength = _parameter(slot, "strength", 0.065, 0.01, 0.16)
        envelope = sin(pi * p) ** 2
        wave = envelope * sin(5.0 * pi * p)
        return TitleAnimationContribution(
            scale_x_factor=1.0 + strength * wave,
            scale_y_factor=1.0 - strength * 0.55 * wave,
        )
    return TitleAnimationContribution()


def title_animation_contribution(
    title: TitleClip,
    timeline_position_us: int,
    fps_numerator: int,
    fps_denominator: int,
    frame_width: int,
    frame_height: int,
) -> TitleAnimationContribution:
    plan = title.animation_plan(fps_numerator, fps_denominator)
    frame = title.animation_frame_at(
        timeline_position_us, fps_numerator, fps_denominator
    )
    for category in ("entry", "accent", "exit"):
        slot = title.animation.slot(category)
        if slot is None or not slot.enabled:
            continue
        effect_range = _effect_range(title, plan, category, slot.effect_id)
        if effect_range is not None and effect_range.contains(frame):
            return _slot_contribution(
                title, slot, effect_range, frame, frame_width, frame_height
            )
    return TitleAnimationContribution()


def effective_title_values(
    title: TitleClip,
    timeline_position_us: int,
    fps_numerator: int,
    fps_denominator: int,
    frame_width: int,
    frame_height: int,
) -> dict[str, float]:
    contribution = title_animation_contribution(
        title,
        timeline_position_us,
        fps_numerator,
        fps_denominator,
        frame_width,
        frame_height,
    )
    names = (
        "position_x", "position_y", "scale_percent", "scale_x_percent",
        "scale_y_percent", "rotation_degrees", "opacity_percent",
        "crop_left_percent", "crop_right_percent", "directional_blur_px",
        "directional_blur_angle_degrees",
    )
    values = {
        name: effective_title_property(
            name, title.property_value_at(name, timeline_position_us), contribution
        )
        for name in names
    }
    values["scale_percent"] = max(1.0, min(1000.0, values["scale_percent"]))
    values["scale_x_percent"] = max(
        1.0, min(1000.0, values["scale_x_percent"])
    )
    values["scale_y_percent"] = max(
        1.0, min(1000.0, values["scale_y_percent"])
    )
    values["opacity_percent"] = max(0.0, min(100.0, values["opacity_percent"]))
    values["crop_left_percent"] = max(0.0, min(99.0, values["crop_left_percent"]))
    values["crop_right_percent"] = max(
        0.0, min(99.0 - values["crop_left_percent"], values["crop_right_percent"])
    )
    return values


def title_animation_texture_frame(
    title: TitleClip,
    timeline_position_us: int,
    fps_numerator: int,
    fps_denominator: int,
    frame_count: int,
) -> int:
    """Return the atlas cell used by text-aware animations."""

    count = max(1, int(frame_count))
    slot = title.animation.slot("entry")
    if count <= 1 or slot is None or slot.effect_id not in _TEXTURE_EFFECTS:
        return 0
    plan = title.animation_plan(fps_numerator, fps_denominator)
    effect_range = plan.range_for("entry")
    if effect_range is None:
        return count - 1
    frame = title.animation_frame_at(
        timeline_position_us, fps_numerator, fps_denominator
    )
    if frame < effect_range.start_frame:
        return 0
    if frame >= effect_range.end_frame:
        return count - 1
    progress = effect_range.progress(frame)
    return max(0, min(count - 1, int(progress * (count - 1) + 0.000001)))


def effective_title_opacity_keyframes(
    title: TitleClip,
    fps_numerator: int,
    fps_denominator: int,
    frame_width: int,
    frame_height: int,
) -> list[PropertyKeyframe]:
    """Sample only semantic opacity windows for an efficient sendcmd track.

    The caller uses this fast path when manual opacity is static. At most the
    Entry and Exit windows are sampled, so a long title does not create a
    command per frame for its entire duration.
    """

    plan = title.animation_plan(fps_numerator, fps_denominator)
    local_total = max(
        1,
        (title.duration_us * max(1, int(fps_numerator))
         + max(1, int(fps_denominator)) * 1_000_000 - 1)
        // (max(1, int(fps_denominator)) * 1_000_000),
    )
    source_offset = title._animation_preview_offset_frames
    local_frames: set[int] = {0, local_total}
    for category in ("entry", "accent", "exit"):
        slot = title.animation.slot(category)
        if slot is None or not slot.enabled or slot.effect_id not in _OPACITY_EFFECTS:
            continue
        effect_range = _effect_range(title, plan, category, slot.effect_id)
        if effect_range is None:
            continue
        start = effect_range.start_frame - source_offset
        end = effect_range.end_frame - source_offset
        for frame in range(max(0, start - 1), min(local_total, end) + 1):
            local_frames.add(frame)

    denominator = max(1, int(fps_numerator))
    frame_unit = max(1, int(fps_denominator)) * 1_000_000
    result: list[PropertyKeyframe] = []
    for frame in sorted(local_frames):
        time_us = min(title.duration_us, round(frame * frame_unit / denominator))
        value = effective_title_values(
            title,
            title.timeline_start_us + time_us,
            fps_numerator,
            fps_denominator,
            frame_width,
            frame_height,
        )["opacity_percent"]
        result.append(PropertyKeyframe(time_us, value, "linear"))
    return result


def _num(value: float) -> str:
    text = f"{float(value):.9f}".rstrip("0").rstrip(".")
    return "0" if text in {"", "-0"} else text


def _smooth_expr(p: str) -> str:
    return f"(({p})*({p})*(3-2*({p})))"


def _ease_out_expr(p: str) -> str:
    return f"(1-pow(1-({p}),3))"


def _ease_in_expr(p: str) -> str:
    return f"pow(({p}),3)"


def _back_out_expr(p: str) -> str:
    shifted = f"(({p})-1)"
    return f"(1+2.15*pow({shifted},3)+1.15*pow({shifted},2))"


def _damped_expr(p: str, oscillations: float, damping: float) -> str:
    return f"(exp(-{_num(damping)}*({p}))*sin(2*PI*{_num(oscillations)}*({p})))"


def _repeated_progress_expr(slot, progress: str) -> str:
    repetitions = _slot_repetitions(slot)
    if repetitions <= 1:
        return progress
    local = f"mod(({progress})*{repetitions},1)"
    speed = normalized_title_animation_speed(
        slot.parameters.get("speed_percent", 100)
    ) / 100.0
    if speed >= 1.0:
        warped = f"(1-pow(1-({local}),{_num(speed)}))"
    else:
        warped = f"pow(({local}),{_num(1.0 / max(0.01, speed))})"
    return f"if(gte(({progress}),1),1,{warped})"


def _swing_angle_expr(slot, p: str) -> str:
    strength = _parameter(slot, "angle", 16.0, 2.0, 45.0)
    return f"(-{_num(strength)}*(1-({p}))*exp(-2.4*({p}))*cos(3*PI*({p})))"


def _swing_offset_expr(
    title: TitleClip,
    slot,
    p: str,
    property_name: str,
    frame_width: int,
    frame_height: int,
) -> str:
    width, height = _estimated_title_size(title, frame_width, frame_height)
    anchor = str(slot.parameters.get("direction", "top_center")).lower().strip()
    qx = -width / 2.0 if anchor == "top_left" else width / 2.0 if anchor == "top_right" else 0.0
    qy = -height / 2.0
    radians = f"(({_swing_angle_expr(slot, p)})*PI/180)"
    if property_name == "position_x":
        return f"({_num(qx)})-(({_num(qx)})*cos({radians})-({_num(qy)})*sin({radians}))"
    return f"({_num(qy)})-(({_num(qx)})*sin({radians})+({_num(qy)})*cos({radians}))"


def _modifier_expression(
    title: TitleClip,
    slot,
    effect_range: TitleAnimationRange,
    property_name: str,
    base: str,
    p: str,
    frame_width: int,
    frame_height: int,
) -> str | None:
    effect = slot.effect_id
    smooth = _smooth_expr(p)
    if property_name == "opacity_percent":
        if effect in {
            "fade_in", "slide_in", "zoom_in", "rise_settle", "drop_in",
            "bounce_in", "whip_in", "spin_in", "blur_in", "elastic_in",
            "swing", "flip_in", "spiral_in",
        }:
            if effect in {"drop_in"}:
                return f"({base})*min(1,({p})*2.5)"
            if effect in {"bounce_in", "elastic_in"}:
                return f"({base})*min(1,({p})*3)"
            if effect == "swing":
                return f"({base})*min(1,({p})*3)"
            return f"({base})*({smooth})"
        if effect in {
            "fade_out", "slide_out", "zoom_out", "drop_out", "bounce_out",
            "whip_out", "spin_out", "blur_out", "flip_out", "spiral_out",
        }:
            return f"({base})*(1-({smooth}))"
        if effect == "pop":
            return f"({base})*min(1,({p})*3)"
    if property_name in {"position_x", "position_y"} and effect in {"slide_in", "slide_out"}:
        direction = _direction(slot, "left" if effect == "slide_in" else "right")
        applies = (
            property_name == "position_x" and direction in {"left", "right"}
        ) or (
            property_name == "position_y" and direction in {"up", "down"}
        )
        if not applies:
            return None
        distance = _parameter(
            slot, "distance",
            min(240.0, frame_width * 0.12) if direction in {"left", "right"} else min(180.0, frame_height * 0.12),
            8.0,
            (frame_width if direction in {"left", "right"} else frame_height) * 0.8,
        )
        sign = -1.0 if direction in {"left", "up"} else 1.0
        ratio = f"(1-({_ease_out_expr(p)}))" if effect == "slide_in" else _ease_in_expr(p)
        return f"({base})+({_num(sign * distance)})*({ratio})"
    if property_name == "position_y" and effect == "rise_settle":
        distance = _parameter(slot, "distance", min(96.0, frame_height * 0.08), 8.0, frame_height * 0.5)
        return f"({base})+({_num(distance)})*(1-({_back_out_expr(p)}))"
    if property_name == "position_y" and effect in {"drop_in", "drop_out"}:
        distance = _parameter(slot, "distance", min(150.0, frame_height * 0.14), 8.0, frame_height * 0.7)
        if effect == "drop_in":
            return f"({base})-({_num(distance)})*(1-({_back_out_expr(p)}))"
        return f"({base})+({_num(distance)})*({_ease_in_expr(p)})"
    if property_name in {"position_x", "position_y"} and effect in {"whip_in", "whip_out"}:
        incoming = effect == "whip_in"
        direction = _direction(slot, "left" if incoming else "right")
        applies = (
            property_name == "position_x" and direction in {"left", "right"}
        ) or (
            property_name == "position_y" and direction in {"up", "down"}
        )
        if not applies:
            return None
        distance = _parameter(
            slot, "distance",
            min(360.0, frame_width * 0.22) if direction in {"left", "right"} else min(240.0, frame_height * 0.22),
            16.0,
            (frame_width if direction in {"left", "right"} else frame_height) * 0.9,
        )
        sign = -1.0 if direction in {"left", "up"} else 1.0
        ratio = f"(1-({_ease_out_expr(p)}))" if incoming else _ease_in_expr(p)
        return f"({base})+({_num(sign * distance)})*({ratio})"
    if property_name in {"position_x", "position_y"} and effect == "swing":
        offset = _swing_offset_expr(
            title, slot, p, property_name, frame_width, frame_height
        )
        return f"({base})+({offset})"
    if property_name == "position_x" and effect in {"flip_in", "flip_out"}:
        incoming = effect == "flip_in"
        direction = _direction(slot, "right")
        sign = -1.0 if direction == "left" else 1.0
        eased = _ease_out_expr(p) if incoming else _ease_in_expr(p)
        depth = eased if incoming else f"(1-({eased}))"
        return f"({base})+{_num(sign * frame_width * 0.025)}*(1-({depth}))"
    if property_name in {"position_x", "position_y"} and effect in {"spiral_in", "spiral_out"}:
        incoming = effect == "spiral_in"
        direction = str(slot.parameters.get("direction", "clockwise")).lower().strip()
        sign = -1.0 if direction == "counterclockwise" else 1.0
        travel = f"(1-({_ease_out_expr(p)}))" if incoming else _ease_in_expr(p)
        radius = _parameter(slot, "radius", min(frame_width, frame_height) * 0.1, 8.0, min(frame_width, frame_height) * 0.3)
        trig = "cos" if property_name == "position_x" else "sin"
        factor = radius if property_name == "position_x" else radius * 0.55
        return f"({base})+{_num(factor)}*({travel})*{trig}({_num(sign)}*PI*({travel}))"
    if property_name in {"position_x", "position_y"} and effect == "shake":
        amplitude = _parameter(slot, "strength", 24.0, 1.0, 48.0)
        envelope = f"pow(sin(PI*({p})),2)"
        if property_name == "position_x":
            wave = f"sin(10*PI*({p}))"
            factor = amplitude
        else:
            wave = f"sin(14*PI*({p})+PI/3)"
            factor = amplitude * 0.35
        return f"({base})+{_num(factor)}*({envelope})*({wave})"
    if property_name == "position_x" and effect == "wobble":
        amplitude = _parameter(slot, "strength", 9.0, 1.0, 28.0)
        wave = f"pow(sin(PI*({p})),2)*sin(6*PI*({p}))"
        return f"({base})+{_num(amplitude)}*({wave})"
    if property_name == "scale_percent":
        if effect == "zoom_in":
            return f"({base})*(0.85+0.15*({_ease_out_expr(p)}))"
        if effect == "zoom_out":
            return f"({base})*(1-0.15*({_ease_in_expr(p)}))"
        if effect == "pop":
            return f"({base})*(0.82+0.18*({_back_out_expr(p)}))"
        if effect == "pulse":
            strength = _parameter(slot, "strength", 0.045, 0.005, 0.15)
            return f"({base})*(1+{_num(strength)}*sin(PI*({p})))"
        if effect == "breathing":
            strength = _parameter(slot, "strength", 0.025, 0.005, 0.08)
            cycles = (
                1
                if "repetitions" in slot.parameters
                else max(1, round(effect_range.duration_frames / 50.0))
            )
            return f"({base})*(1+{_num(strength)}*sin(2*PI*{cycles}*({p})))"
        if effect == "bounce_in":
            return f"({base})*(1-0.26*(1-({_ease_out_expr(p)}))+0.08*({_damped_expr(p, 1.5, 3.4)}))"
        if effect == "bounce_out":
            return f"({base})*(1+0.035*sin(PI*min(1,({p})*2))-0.28*({_ease_in_expr(p)}))"
        if effect == "spin_in":
            return f"({base})*(0.86+0.14*({_ease_out_expr(p)}))"
        if effect == "spin_out":
            return f"({base})*(1-0.16*({_ease_in_expr(p)}))"
        if effect == "elastic_in":
            return f"({base})*(1-0.28*(1-({p}))*exp(-2.2*({p}))*cos(4*PI*({p})))"
        if effect == "impact":
            strength = _parameter(slot, "strength", 0.075, 0.01, 0.18)
            return f"({base})*(1+{_num(strength)}*pow(sin(PI*({p})),2))"
        if effect == "spiral_in":
            return f"({base})*(0.72+0.28*({_ease_out_expr(p)}))"
        if effect == "spiral_out":
            return f"({base})*(1-0.28*({_ease_in_expr(p)}))"
    if property_name in {"scale_x_percent", "scale_y_percent"}:
        if effect in {"flip_in", "flip_out"}:
            incoming = effect == "flip_in"
            eased = _ease_out_expr(p) if incoming else _ease_in_expr(p)
            depth = eased if incoming else f"(1-({eased}))"
            if property_name == "scale_x_percent":
                factor = f"max(0.08,abs(cos((1-({depth}))*88*PI/180)))"
            else:
                factor = f"(0.94+0.06*({depth}))"
            return f"({base})*({factor})"
        if effect == "rubber_band":
            strength = _parameter(slot, "strength", 0.065, 0.01, 0.16)
            wave = f"pow(sin(PI*({p})),2)*sin(5*PI*({p}))"
            factor = strength if property_name == "scale_x_percent" else -strength * 0.55
            return f"({base})*(1+{_num(factor)}*({wave}))"
    if property_name == "rotation_degrees" and effect in {"spin_in", "spin_out"}:
        incoming = effect == "spin_in"
        direction = _direction(slot, "right")
        sign = -1.0 if direction == "left" else 1.0
        angle = _parameter(slot, "angle", 22.0, 2.0, 120.0)
        ratio = f"(1-({_ease_out_expr(p)}))" if incoming else _ease_in_expr(p)
        return f"({base})+({_num(sign * angle)})*({ratio})"
    if property_name == "rotation_degrees" and effect == "swing":
        return f"({base})+({_swing_angle_expr(slot, p)})"
    if property_name == "rotation_degrees" and effect in {"spiral_in", "spiral_out"}:
        incoming = effect == "spiral_in"
        direction = str(slot.parameters.get("direction", "clockwise")).lower().strip()
        sign = -1.0 if direction == "counterclockwise" else 1.0
        angle = _parameter(slot, "angle", 140.0, 20.0, 270.0)
        travel = f"(1-({_ease_out_expr(p)}))" if incoming else _ease_in_expr(p)
        sign *= -1.0 if incoming else 1.0
        return f"({base})+{_num(sign * angle)}*({travel})"
    if property_name == "rotation_degrees" and effect == "wobble":
        angle = _parameter(slot, "angle", 3.5, 0.5, 10.0)
        wave = f"pow(sin(PI*({p})),2)*sin(6*PI*({p}))"
        return f"({base})+{_num(angle)}*({wave})"
    if property_name == "directional_blur_px" and effect in _BLUR_EFFECTS:
        if effect in {"whip_in", "whip_out"}:
            peak = _parameter(slot, "blur", 14.0, 0.0, 48.0)
            envelope = f"sin(PI*({p}))"
        elif effect in {"blur_in", "blur_out"}:
            peak = _parameter(slot, "blur", 16.0, 0.0, 64.0)
            envelope = f"(1-({_ease_out_expr(p)}))" if effect == "blur_in" else _ease_in_expr(p)
        return f"({base})+{_num(peak)}*({envelope})"
    if property_name == "directional_blur_angle_degrees" and effect in _BLUR_EFFECTS:
        direction = _direction(slot, "right")
        return f"({base})+{_num(_blur_angle(direction))}"
    if property_name in {"crop_left_percent", "crop_right_percent"}:
        if effect == "reveal":
            direction = _direction(slot, "left")
            applies = (property_name == "crop_left_percent" and direction == "right") or (
                property_name == "crop_right_percent" and direction != "right"
            )
            if applies:
                return f"({base})+99*(1-({smooth}))"
        if effect == "wipe_out":
            direction = _direction(slot, "right")
            applies = (property_name == "crop_right_percent" and direction == "left") or (
                property_name == "crop_left_percent" and direction != "left"
            )
            if applies:
                return f"({base})+99*({smooth})"
    return None


def title_animation_property_expression(
    title: TitleClip,
    property_name: str,
    base_expression: str,
    *,
    time_expression: str,
    fps_numerator: int,
    fps_denominator: int,
    frame_width: int,
    frame_height: int,
) -> str:
    plan = title.animation_plan(fps_numerator, fps_denominator)
    frame = (
        f"(floor(({time_expression})*{max(1, int(fps_numerator))}/"
        f"{max(1, int(fps_denominator))}+0.000001)+"
        f"{title._animation_preview_offset_frames})"
    )
    result = base_expression
    for category in ("entry", "accent", "exit"):
        slot = title.animation.slot(category)
        if slot is None or not slot.enabled:
            continue
        effect_range = _effect_range(title, plan, category, slot.effect_id)
        if effect_range is None:
            continue
        if effect_range.duration_frames <= 1:
            progress = "1"
        else:
            progress = (
                f"clip((({frame})-{effect_range.start_frame})/"
                f"{effect_range.duration_frames - 1},0,1)"
            )
        progress = _repeated_progress_expr(slot, progress)
        modified = _modifier_expression(
            title,
            slot,
            effect_range,
            property_name,
            base_expression,
            progress,
            frame_width,
            frame_height,
        )
        if modified is None:
            continue
        condition = (
            f"between({frame},{effect_range.start_frame},{effect_range.end_frame - 1})"
        )
        result = f"if({condition},{modified},{result})"
    return result


def title_animation_texture_frame_expression(
    title: TitleClip,
    frame_count: int,
    *,
    time_expression: str,
    fps_numerator: int,
    fps_denominator: int,
) -> str:
    count = max(1, int(frame_count))
    slot = title.animation.slot("entry")
    if count <= 1 or slot is None or slot.effect_id not in _TEXTURE_EFFECTS:
        return "0"
    effect_range = title.animation_plan(fps_numerator, fps_denominator).range_for("entry")
    if effect_range is None:
        return str(count - 1)
    frame = (
        f"(floor(({time_expression})*{max(1, int(fps_numerator))}/"
        f"{max(1, int(fps_denominator))}+0.000001)+"
        f"{title._animation_preview_offset_frames})"
    )
    if effect_range.duration_frames <= 1:
        during = str(count - 1)
    else:
        during = (
            f"floor(clip((({frame})-{effect_range.start_frame})/"
            f"{effect_range.duration_frames - 1},0,1)*{count - 1})"
        )
    return (
        f"if(lt({frame},{effect_range.start_frame}),0,"
        f"if(gte({frame},{effect_range.end_frame}),{count - 1},{during}))"
    )


def maximum_animation_scale_factor(title: TitleClip) -> float:
    factor = 1.0
    for category in ("entry", "accent", "exit"):
        slot = title.animation.slot(category)
        if slot is None or not slot.enabled:
            continue
        if slot.effect_id == "pop":
            factor = max(factor, 1.06)
        elif slot.effect_id == "pulse":
            factor = max(factor, 1.0 + _parameter(slot, "strength", 0.045, 0.005, 0.15))
        elif slot.effect_id == "breathing":
            factor = max(factor, 1.0 + _parameter(slot, "strength", 0.025, 0.005, 0.08))
        elif slot.effect_id == "bounce_in":
            factor = max(factor, 1.08)
        elif slot.effect_id == "bounce_out":
            factor = max(factor, 1.035)
        elif slot.effect_id == "impact":
            factor = max(factor, 1.0 + _parameter(slot, "strength", 0.075, 0.01, 0.18))
        elif slot.effect_id == "elastic_in":
            factor = max(factor, 1.09)
        elif slot.effect_id == "rubber_band":
            # Rubber Band stretches the X axis beyond the manual/keyframed
            # scale. The texture cache must reserve that overshoot as well;
            # otherwise the compositor enlarges an undersampled texture and
            # can expose clipped or soft glyph edges at the animation peak.
            factor = max(
                factor,
                1.0 + _parameter(slot, "strength", 0.065, 0.01, 0.16),
            )
    return factor
