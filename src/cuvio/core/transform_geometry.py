from __future__ import annotations

from math import cos, radians, sin


CROP_RATIOS: dict[str, float | None] = {
    "free": None,
    "16:9": 16 / 9,
    "9:16": 9 / 16,
    "1:1": 1.0,
    "4:5": 4 / 5,
}


def normalized_crop(
    left: float,
    right: float,
    top: float,
    bottom: float,
) -> tuple[float, float, float, float]:
    """Clamp crop percentages while preserving at least 1 % of the image."""

    left = max(0.0, min(99.0, float(left)))
    right = max(0.0, min(99.0, float(right)))
    top = max(0.0, min(99.0, float(top)))
    bottom = max(0.0, min(99.0, float(bottom)))
    horizontal = left + right
    if horizontal > 99.0:
        factor = 99.0 / horizontal
        left *= factor
        right *= factor
    vertical = top + bottom
    if vertical > 99.0:
        factor = 99.0 / vertical
        top *= factor
        bottom *= factor
    return left, right, top, bottom


def cropped_media_size(
    width: int,
    height: int,
    left: float,
    right: float,
    top: float,
    bottom: float,
) -> tuple[float, float]:
    left, right, top, bottom = normalized_crop(left, right, top, bottom)
    return (
        max(1.0, float(width) * (1.0 - (left + right) / 100.0)),
        max(1.0, float(height) * (1.0 - (top + bottom) / 100.0)),
    )


def crop_for_ratio(
    width: int,
    height: int,
    ratio_key: str,
) -> tuple[float, float, float, float]:
    """Return a centred crop matching one of Cuvio's ratio presets."""

    ratio = CROP_RATIOS.get(str(ratio_key))
    if ratio is None or width <= 0 or height <= 0:
        return 0.0, 0.0, 0.0, 0.0
    source_ratio = float(width) / float(height)
    if abs(source_ratio - ratio) < 0.000001:
        return 0.0, 0.0, 0.0, 0.0
    if source_ratio > ratio:
        kept_width = float(height) * ratio
        side = max(0.0, (float(width) - kept_width) / float(width) * 50.0)
        return side, side, 0.0, 0.0
    kept_height = float(width) / ratio
    side = max(0.0, (float(height) - kept_height) / float(height) * 50.0)
    return 0.0, 0.0, side, side


def fit_fill_scale_percent(
    media_width: float,
    media_height: float,
    frame_width: int,
    frame_height: int,
    *,
    fill: bool,
) -> float:
    if not fill or min(media_width, media_height, frame_width, frame_height) <= 0:
        return 100.0
    media_aspect = float(media_width) / float(media_height)
    frame_aspect = float(frame_width) / float(frame_height)
    return 100.0 * max(
        media_aspect / frame_aspect,
        frame_aspect / media_aspect,
    )


def fitted_size(
    media_width: float,
    media_height: float,
    frame_width: int,
    frame_height: int,
    scale_percent: float = 100.0,
) -> tuple[float, float]:
    if min(media_width, media_height, frame_width, frame_height) <= 0:
        return 1.0, 1.0
    factor = min(
        float(frame_width) / float(media_width),
        float(frame_height) / float(media_height),
    ) * max(0.01, float(scale_percent) / 100.0)
    return float(media_width) * factor, float(media_height) * factor


def rotated_point(
    x: float,
    y: float,
    center_x: float,
    center_y: float,
    angle_degrees: float,
) -> tuple[float, float]:
    angle = radians(float(angle_degrees))
    dx = float(x) - float(center_x)
    dy = float(y) - float(center_y)
    return (
        center_x + dx * cos(angle) - dy * sin(angle),
        center_y + dx * sin(angle) + dy * cos(angle),
    )

