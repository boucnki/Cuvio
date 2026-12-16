from __future__ import annotations

from collections.abc import Sequence
from math import ceil, cos, log10, pi, sin

from cuvio.core.keyframes import (
    EASE_MODES,
    PropertyKeyframe,
    TransformKeyframe,
    ease_exponent,
    parse_interpolation,
)


# Au-delà de ce nombre de segments, l'expression est un arbre équilibré :
# FFmpeg refuse les ``if(...)`` imbriqués trop profondément (V0.8.3, suivi de sujet).
BALANCED_FROM_SEGMENTS = 16


def _chain_segments(time: str, segments: list[tuple[float, str]], tail: str) -> str:
    """``if(lt(t,fin0),seg0,if(lt(t,fin1),seg1,...tail))`` (arbre au-delà de 16 segments)."""

    if len(segments) <= BALANCED_FROM_SEGMENTS:
        result = tail
        for end, segment in reversed(segments):
            result = f"if(lt({time},{_number(end)}),{segment},{result})"
        return result

    def build(low: int, high: int) -> str:
        if high - low == 1:
            end, segment = segments[low]
            return f"if(lt({time},{_number(end)}),{segment},{tail})"
        middle = (low + high) // 2
        boundary = segments[middle - 1][0]
        return f"if(lt({time},{_number(boundary)}),{build(low, middle)},{build(middle, high)})"

    return build(0, len(segments))


def property_keyframe_expression(
    keyframes: Sequence[PropertyKeyframe],
    *,
    time_expression: str = "t",
    value_scale: float = 1.0,
) -> str:
    """Build an FFmpeg expression for any independently animated property."""

    ordered = sorted(keyframes, key=lambda item: item.time_us)
    if not ordered:
        raise ValueError("At least one keyframe is required")
    scaled_values = [float(item.value) * value_scale for item in ordered]
    if max(scaled_values) - min(scaled_values) < 0.000000001:
        return _number(scaled_values[0])
    time = f"({time_expression})"
    tail = _number(scaled_values[-1])
    segments: list[tuple[float, str]] = []
    for left, right in zip(ordered, ordered[1:]):
        start = left.time_us / 1_000_000
        end = right.time_us / 1_000_000
        segments.append((end, _segment_expression(
            left.interpolation,
            time,
            start,
            end,
            float(left.value) * value_scale,
            float(right.value) * value_scale,
        )))
    tail = _chain_segments(time, segments, tail)
    first_time = ordered[0].time_us / 1_000_000
    if first_time > 0:
        tail = (
            f"if(lt({time},{_number(first_time)}),"
            f"{_number(scaled_values[0])},{tail})"
        )
    return tail


def keyframe_expression(
    keyframes: Sequence[TransformKeyframe],
    attribute: str,
    *,
    time_expression: str = "t",
    value_scale: float = 1.0,
) -> str:
    """Build one FFmpeg expression matching Cuvio's interpolation rules."""

    if attribute not in {"position_x", "position_y", "scale_percent"}:
        raise ValueError(f"Unsupported keyframe attribute: {attribute}")
    ordered = sorted(keyframes, key=lambda item: item.time_us)
    if not ordered:
        raise ValueError("At least one keyframe is required")

    scaled_values = [
        float(getattr(keyframe, attribute)) * value_scale
        for keyframe in ordered
    ]
    # FFmpeg evaluates these expressions for every frame. Position often stays
    # unchanged during an auto-zoom, so avoid building and evaluating a large
    # nested expression when the answer is simply a constant.
    if max(scaled_values) - min(scaled_values) < 0.000000001:
        return _number(scaled_values[0])

    def value(keyframe: TransformKeyframe) -> str:
        return _number(float(getattr(keyframe, attribute)) * value_scale)

    time = f"({time_expression})"
    tail = value(ordered[-1])
    segments = []
    for left, right in zip(ordered, ordered[1:]):
        start = left.time_us / 1_000_000
        end = right.time_us / 1_000_000
        left_value = float(getattr(left, attribute)) * value_scale
        right_value = float(getattr(right, attribute)) * value_scale
        segments.append((end, _segment_expression(
            left.interpolation,
            time,
            start,
            end,
            left_value,
            right_value,
        )))
    tail = _chain_segments(time, segments, tail)
    first_time = ordered[0].time_us / 1_000_000
    if first_time > 0:
        tail = (
            f"if(lt({time},{_number(first_time)}),"
            f"{value(ordered[0])},{tail})"
        )
    return tail


def animated_opacity_filters(
    keyframes: Sequence[PropertyKeyframe],
    *,
    duration_us: int,
    instance_name: str,
) -> list[str]:
    """Animate alpha without evaluating a per-pixel ``geq`` filter."""

    ordered = sorted(keyframes, key=lambda item: item.time_us)
    if not ordered:
        return []
    target = "".join(character for character in instance_name if character.isalnum())
    if not target:
        target = "opacity"
    end_us = max(1, int(duration_us))
    commands: list[str] = []

    def add_interval(start_us: int, stop_us: int, expression: str) -> None:
        if stop_us <= start_us:
            return
        commands.append(
            f"{_number(start_us / 1_000_000)}-"
            f"{_number(stop_us / 1_000_000)} [expr] "
            f"colorchannelmixer@{target} aa {expression}"
        )

    first_time = max(0, min(end_us, int(ordered[0].time_us)))
    first_value = float(ordered[0].value) * 0.01
    add_interval(0, first_time, _number(first_value))
    for left, right in zip(ordered, ordered[1:]):
        start_us = max(0, min(end_us, int(left.time_us)))
        stop_us = max(0, min(end_us, int(right.time_us)))
        left_value = float(left.value) * 0.01
        right_value = float(right.value) * 0.01
        if (
            parse_interpolation(left.interpolation)[0] == "hold"
            or stop_us <= start_us
            or abs(right_value - left_value) < 0.000000001
        ):
            expression = _number(left_value)
        else:
            # V0.9.1 : un segment peut commencer avant le clip ou finir après
            # (image-clé voisine hors du clip) : TI parcourt la partie visible,
            # on retrouve la position dans le segment entier.
            span = max(1, int(right.time_us) - int(left.time_us))
            offset = (start_us - int(left.time_us)) / span
            width = (stop_us - start_us) / span
            ratio = (
                "TI" if abs(offset) < 1e-12 and abs(width - 1.0) < 1e-12
                else f"({_number(offset)}+{_number(width)}*TI)"
            )
            factor = interpolation_factor_expression(left.interpolation, ratio, comma_free=True)
            expression = (
                f"({_number(left_value)}+"
                f"{_number(right_value - left_value)}*{factor})"
            )
        add_interval(start_us, stop_us, expression)
    last_time = max(0, min(end_us, int(ordered[-1].time_us)))
    last_value = float(ordered[-1].value) * 0.01
    add_interval(last_time, end_us, _number(last_value))
    if not commands:
        return [f"colorchannelmixer@{target}=aa={_number(first_value)}"]
    return [
        "sendcmd=c='" + ";".join(commands) + "'",
        f"colorchannelmixer@{target}=aa={_number(first_value)}",
    ]


def zoompan_scale_plan(
    keyframes: Sequence[TransformKeyframe],
    duration_us: int | None = None,
) -> tuple[float, str, int]:
    """Return a compact zoom plan supporting animated scales below 100 %.

    ``zoompan`` itself accepts zoom factors from 1 to 10. The source is first
    reduced to the smallest requested scale and centred on a transparent
    sequence-sized canvas. Very large ranges are distributed over up to three
    consecutive zoom stages, which covers Cuvio's complete 1–400 % range.
    """

    if not keyframes:
        raise ValueError("At least one keyframe is required")
    if duration_us is None:
        reached = [float(item.scale_percent) for item in keyframes]
    else:
        # V0.9.1 : seules les échelles atteintes dans le clip comptent (une
        # image-clé voisine hors du clip ne doit pas faire réduire l'image).
        from cuvio.core.keyframes import transform_values_at

        end = max(0, int(duration_us))
        reached = [
            float(item.scale_percent) for item in keyframes if 0 <= item.time_us <= end
        ] + [
            transform_values_at(keyframes, 0)[2],
            transform_values_at(keyframes, end)[2],
        ]
    scales = [max(0.01, value / 100.0) for value in reached]
    base_scale = min(1.0, min(scales))
    ratio = max(scales) / base_scale
    stage_count = max(1, min(3, ceil(log10(max(1.0, ratio)))))
    expression = keyframe_expression(
        keyframes,
        "scale_percent",
        time_expression="it",
        value_scale=0.01 / base_scale,
    )
    if stage_count > 1:
        expression = f"pow(({expression}),{_number(1.0 / stage_count)})"
    return base_scale, expression, stage_count


def fitted_media_size(
    source_width: int,
    source_height: int,
    frame_width: int,
    frame_height: int,
    *,
    scale: float = 1.0,
) -> tuple[int, int]:
    """Approximate FFmpeg's aspect-preserving fit and Cuvio scale stage."""

    source_width = max(1, int(source_width))
    source_height = max(1, int(source_height))
    frame_width = max(2, int(frame_width))
    frame_height = max(2, int(frame_height))
    fit = min(frame_width / source_width, frame_height / source_height)
    width = max(2, round(source_width * fit))
    height = max(2, round(source_height * fit))
    return (
        _even_dimension(width * max(0.01, float(scale))),
        _even_dimension(height * max(0.01, float(scale))),
    )


def rotation_cover_scale(
    angle_degrees: float,
    width: int,
    height: int,
) -> float:
    """Scale required to rotate while keeping a rectangular frame covered."""

    width = max(1, int(width))
    height = max(1, int(height))
    angle = float(angle_degrees) * pi / 180.0
    cosine = abs(cos(angle))
    sine = abs(sin(angle))
    return max(
        cosine + (height / width) * sine,
        cosine + (width / height) * sine,
    )


def rotation_cover_expression(
    angle_expression: str,
    width: int,
    height: int,
) -> str:
    """FFmpeg equivalent of :func:`rotation_cover_scale`."""

    width = max(1, int(width))
    height = max(1, int(height))
    radians = f"(({angle_expression})*PI/180)"
    cosine = f"abs(cos({radians}))"
    sine = f"abs(sin({radians}))"
    return (
        "max("
        f"{cosine}+{_number(height / width)}*{sine},"
        f"{cosine}+{_number(width / height)}*{sine}"
        ")"
    )


def rotation_scaled_size(
    angle_degrees: float,
    width: int,
    height: int,
) -> tuple[int, int]:
    cover = rotation_cover_scale(angle_degrees, width, height)
    return _even_dimension(width * cover), _even_dimension(height * cover)


def _segment_expression(
    mode: str,
    time: str,
    start: float,
    end: float,
    left_value: float,
    right_value: float,
) -> str:
    left = _number(left_value)
    delta = _number(right_value - left_value)
    if mode == "hold" or end <= start or abs(right_value - left_value) < 0.000000001:
        return left
    ratio = f"(({time}-{_number(start)})/{_number(end - start)})"
    factor = interpolation_factor_expression(mode, ratio)
    return f"({left}+{delta}*{factor})"


def interpolation_factor_expression(mode: str, ratio: str, *, comma_free: bool = False) -> str:
    """Expression FFmpeg identique à ``keyframes.interpolation_factor``.

    ``comma_free`` : pour ``sendcmd`` (la virgule y sépare les commandes) ;
    ``ratio`` doit alors rester dans [0, 1].
    """

    base, strength = parse_interpolation(mode)
    if base == "hold":
        return "0"
    if base == "linear":
        return ratio
    if base in EASE_MODES and comma_free:
        power = _number(ease_exponent(strength))
        r = f"({ratio})"

        def pw(x: str) -> str:
            return f"exp({power}*log({x}))"

        if base == "ease_in":
            return pw(r)
        if base == "ease_out":
            return f"(1-{pw(f'(1-{r})')})"
        upper = f"((1+sgn({r}-0.5))/2)"
        return (
            f"((0.5*{pw(f'(2*{r})')})*(1-{upper})"
            f"+(1-0.5*{pw(f'(2-2*{r})')})*{upper})"
        )
    if base in EASE_MODES:
        power = _number(ease_exponent(strength))
        r = f"clip({ratio},0,1)"
        if base == "ease_in":
            return f"pow({r},{power})"
        if base == "ease_out":
            return f"(1-pow(1-{r},{power}))"
        return (
            f"if(lt({r},0.5),0.5*pow(2*{r},{power}),"
            f"1-0.5*pow(2-2*{r},{power}))"
        )
    return f"(({ratio})*({ratio})*(3-2*({ratio})))"


def _number(value: float) -> str:
    text = f"{float(value):.9f}".rstrip("0").rstrip(".")
    return "0" if text in {"", "-0"} else text


def _even_dimension(value: float) -> int:
    return max(2, int(float(value) / 2.0) * 2)
