from __future__ import annotations

from dataclasses import dataclass

from cuvio.core.keyframes import TransformKeyframe, normalized_keyframes
from cuvio.engines.ai.silence_detector import SilenceAnalysisResult
from cuvio.engines.ai.face_tracking import FaceTrackPoint, face_position_at


# A breath should not restart the camera movement, but a real sentence pause
# should.  The previous 1.8 s threshold merged practically an entire vlog take
# into one very slow, almost invisible zoom.
_SPEECH_GROUP_MERGE_GAP_US = 750_000
_FACE_FOLLOW_STRENGTH = 0.42


@dataclass(frozen=True, slots=True)
class AutoZoomConfig:
    """Controls the automatic scale animation generated from speech regions."""

    intensity_percent: float = 12.0
    minimum_speech_ms: int = 700
    transition_ms: int = 280
    face_tracking_enabled: bool = True

    def normalized(self) -> "AutoZoomConfig":
        return AutoZoomConfig(
            intensity_percent=max(0.0, min(100.0, float(self.intensity_percent))),
            minimum_speech_ms=max(250, min(10_000, int(self.minimum_speech_ms))),
            transition_ms=max(80, min(2_000, int(self.transition_ms))),
            face_tracking_enabled=bool(self.face_tracking_enabled),
        )


def speech_ranges(
    result: SilenceAnalysisResult,
    *,
    minimum_speech_ms: int = 700,
) -> list[tuple[int, int]]:
    """Return portions not classified as removable silence."""

    duration = max(0, int(result.clip_duration_us))
    cursor = 0
    ranges: list[tuple[int, int]] = []
    for silence in sorted(result.proposals, key=lambda item: item.start_us):
        start = max(cursor, min(duration, int(silence.start_us)))
        if start - cursor >= max(250, int(minimum_speech_ms)) * 1_000:
            ranges.append((cursor, start))
        cursor = max(cursor, min(duration, int(silence.end_us)))
    if duration - cursor >= max(250, int(minimum_speech_ms)) * 1_000:
        ranges.append((cursor, duration))
    return ranges


def _group_speech_ranges(
    ranges: list[tuple[int, int]],
    *,
    merge_gap_us: int = _SPEECH_GROUP_MERGE_GAP_US,
) -> list[tuple[int, int]]:
    """Join speech islands separated by only a short conversational pause.

    A VAD quite correctly reports a breath or a short pause as silence, but
    using every such boundary as a new zoom trigger makes the image pulse at
    each sentence.  Keeping groups deterministic and bounded gives the
    editor one visual movement for a thought, while genuinely long silences
    still return to the base framing.
    """

    if not ranges:
        return []
    grouped: list[tuple[int, int]] = [ranges[0]]
    threshold = max(0, int(merge_gap_us))
    for start, end in ranges[1:]:
        previous_start, previous_end = grouped[-1]
        if start - previous_end <= threshold:
            grouped[-1] = (previous_start, max(previous_end, end))
        else:
            grouped.append((start, end))
    return grouped


def build_autozoom_keyframes(
    result: SilenceAnalysisResult,
    *,
    base_position_x: float = 0.0,
    base_position_y: float = 0.0,
    base_scale_percent: float = 100.0,
    config: AutoZoomConfig | None = None,
    face_points: list[FaceTrackPoint] | tuple[FaceTrackPoint, ...] = (),
    media_width: int = 1920,
    media_height: int = 1080,
    sequence_width: int = 1920,
    sequence_height: int = 1080,
) -> list[TransformKeyframe]:
    """Create a readable camera movement per spoken phrase.

    The zoom becomes visible during the configured transition, then keeps a
    very slow drift through the phrase before returning to the neutral frame.
    This avoids both extremes seen in earlier versions: an abrupt zoom held for
    the whole clip, or a single 20-second arc that looked static for seconds.
    """

    settings = (config or AutoZoomConfig()).normalized()
    duration = max(0, int(result.clip_duration_us))
    base = max(1.0, min(400.0, float(base_scale_percent)))
    target = max(base, min(400.0, base + settings.intensity_percent))
    if duration <= 0 or target <= base:
        return []

    generated: list[TransformKeyframe] = []
    ranges = speech_ranges(result, minimum_speech_ms=settings.minimum_speech_ms)
    for start, end in _group_speech_ranges(ranges):
        segment_duration = end - start
        if segment_duration < 80_000:
            continue
        transition_us = min(
            settings.transition_ms * 1_000,
            max(80_000, round(segment_duration * 0.34)),
        )
        if segment_duration >= transition_us * 2 + 240_000:
            # Reach most of the zoom quickly enough to be perceived, continue
            # drifting gently during speech, then release at the sentence end.
            zoom_visible = start + transition_us
            release = end - transition_us
            structural_times = [start, zoom_visible, release, end]
            structural_scales = [
                base,
                base + (target - base) * 0.78,
                target,
                base,
            ]
            peak = release
        else:
            peak = start + round(segment_duration * 0.55)
            structural_times = [start, peak, end]
            structural_scales = [base, target, base]
        group: list[TransformKeyframe] = []
        for time_us, scale_percent in zip(structural_times, structural_scales):
            position = _face_position_pixels(
                face_points,
                time_us,
                media_width=media_width,
                media_height=media_height,
                sequence_width=sequence_width,
                sequence_height=sequence_height,
            )
            x, y = position or (base_position_x, base_position_y)
            group.append(
                TransformKeyframe(time_us, x, y, scale_percent, "smooth")
            )

        # Add a face-only point only when it deviates clearly from the smooth
        # path between the three structural anchors. The cap prevents a long
        # clip from creating an expensive forest of keyframes.
        tracking_candidates = _meaningful_face_turns(
            face_points,
            start,
            end,
            protected_times=set(structural_times),
            limit=1,
            minimum_spacing_us=settings.transition_ms * 1_000,
        )
        for point in tracking_candidates:
            x, y = _face_position_pixels(
                face_points,
                point.time_us,
                media_width=media_width,
                media_height=media_height,
                sequence_width=sequence_width,
                sequence_height=sequence_height,
            ) or (base_position_x, base_position_y)
            scale_percent = _scale_on_arc(
                point.time_us,
                start=start,
                peak=peak,
                end=end,
                base=base,
                target=target,
            )
            group.append(
                TransformKeyframe(point.time_us, x, y, scale_percent, "smooth")
            )
        generated.extend(sorted(group, key=lambda item: item.time_us))

    return _remove_redundant_keyframes(normalized_keyframes(generated, duration))


def _scale_on_arc(
    time_us: int,
    *,
    start: int,
    peak: int,
    end: int,
    base: float,
    target: float,
) -> float:
    if time_us <= peak:
        ratio = (time_us - start) / max(1, peak - start)
        smooth = ratio * ratio * (3.0 - 2.0 * ratio)
        return base + (target - base) * smooth
    ratio = (time_us - peak) / max(1, end - peak)
    smooth = ratio * ratio * (3.0 - 2.0 * ratio)
    return target + (base - target) * smooth


def _face_position_pixels(
    points: list[FaceTrackPoint] | tuple[FaceTrackPoint, ...],
    time_us: int,
    *,
    media_width: int,
    media_height: int,
    sequence_width: int,
    sequence_height: int,
) -> tuple[float, float] | None:
    position = face_position_at(points, time_us)
    if position is None:
        return None
    fitted_width, fitted_height = _fit_inside(
        max(1, media_width),
        max(1, media_height),
        max(1, sequence_width),
        max(1, sequence_height),
    )
    return (
        position[0] * fitted_width * _FACE_FOLLOW_STRENGTH,
        position[1] * fitted_height * _FACE_FOLLOW_STRENGTH,
    )


def _fit_inside(width: int, height: int, box_width: int, box_height: int) -> tuple[float, float]:
    ratio = min(box_width / width, box_height / height)
    return width * ratio, height * ratio


def _meaningful_face_turns(
    points: list[FaceTrackPoint] | tuple[FaceTrackPoint, ...],
    start: int,
    end: int,
    *,
    protected_times: set[int],
    limit: int,
    minimum_spacing_us: int,
) -> list[FaceTrackPoint]:
    spacing = max(300_000, int(minimum_spacing_us))
    inside = [
        point
        for point in points
        if start + spacing <= point.time_us <= end - spacing
        and point.time_us not in protected_times
        and all(abs(point.time_us - protected) >= spacing for protected in protected_times)
    ]
    if len(inside) < 2:
        return []
    selected: list[tuple[float, FaceTrackPoint]] = []
    previous = face_position_at(points, start)
    following = face_position_at(points, end)
    if previous is None or following is None:
        return []
    span = max(1, end - start)
    for point in inside:
        ratio = (point.time_us - start) / span
        expected_x = previous[0] + (following[0] - previous[0]) * ratio
        expected_y = previous[1] + (following[1] - previous[1]) * ratio
        deviation = ((point.center_x - expected_x) ** 2 + (point.center_y - expected_y) ** 2) ** 0.5
        if deviation >= 0.085:
            selected.append((deviation, point))
    strongest = sorted(selected, key=lambda item: item[0], reverse=True)[: max(0, limit)]
    return sorted((point for _score, point in strongest), key=lambda point: point.time_us)


def _remove_redundant_keyframes(
    keyframes: list[TransformKeyframe],
) -> list[TransformKeyframe]:
    if len(keyframes) < 3:
        return keyframes
    result = list(keyframes)
    changed = True
    while changed and len(result) >= 3:
        changed = False
        compact = [result[0]]
        for index in range(1, len(result) - 1):
            left = compact[-1]
            current = result[index]
            right = result[index + 1]
            span = right.time_us - left.time_us
            if span <= 0:
                compact.append(current)
                continue
            ratio = (current.time_us - left.time_us) / span
            smooth = ratio * ratio * (3.0 - 2.0 * ratio)
            expected = (
                left.position_x + (right.position_x - left.position_x) * smooth,
                left.position_y + (right.position_y - left.position_y) * smooth,
                left.scale_percent + (right.scale_percent - left.scale_percent) * smooth,
            )
            if (
                abs(current.position_x - expected[0]) < 0.75
                and abs(current.position_y - expected[1]) < 0.75
                and abs(current.scale_percent - expected[2]) < 0.15
            ):
                changed = True
                continue
            compact.append(current)
        compact.append(result[-1])
        result = compact
    return result


__all__ = ["AutoZoomConfig", "build_autozoom_keyframes", "speech_ranges"]
