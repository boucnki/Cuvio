from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class TitleSnapResult:
    position_x: float
    position_y: float
    guide_x: float | None = None
    guide_y: float | None = None


def _snap_axis(
    position: float,
    item_extent: float,
    sequence_extent: float,
    threshold: float,
) -> tuple[float, float | None]:
    half_sequence = max(1.0, float(sequence_extent)) / 2.0
    half_item = max(0.0, min(half_sequence, float(item_extent) / 2.0))
    title_safe = half_sequence * 0.8
    candidates = (
        (0.0, 0.0),
        (-title_safe + half_item, -title_safe),
        (title_safe - half_item, title_safe),
        (-half_sequence + half_item, -half_sequence),
        (half_sequence - half_item, half_sequence),
    )
    best_position, best_guide = min(
        candidates,
        key=lambda item: abs(float(position) - item[0]),
    )
    if abs(float(position) - best_position) <= max(0.0, float(threshold)):
        return best_position, best_guide
    return float(position), None


def snap_title_position(
    position_x: float,
    position_y: float,
    *,
    item_width: float,
    item_height: float,
    sequence_width: float,
    sequence_height: float,
    threshold_x: float,
    threshold_y: float,
) -> TitleSnapResult:
    x, guide_x = _snap_axis(position_x, item_width, sequence_width, threshold_x)
    y, guide_y = _snap_axis(position_y, item_height, sequence_height, threshold_y)
    return TitleSnapResult(x, y, guide_x, guide_y)
