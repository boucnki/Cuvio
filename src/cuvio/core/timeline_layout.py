from __future__ import annotations


DEFAULT_TRACK_STEP = 72.0
MIN_TRACK_ZOOM_PERCENT = 30.0
MAX_TRACK_ZOOM_PERCENT = 125.0


def track_step_from_zoom(zoom_percent: float) -> float:
    """Convert the UI's vertical track zoom percentage into lane spacing."""

    percent = max(
        MIN_TRACK_ZOOM_PERCENT,
        min(MAX_TRACK_ZOOM_PERCENT, float(zoom_percent)),
    )
    return float(round(DEFAULT_TRACK_STEP * percent / 100.0))


def track_zoom_for_height(
    viewport_height: float,
    track_count: int,
    *,
    lane_top: float = 34.0,
) -> float:
    """Best vertical zoom to expose as many tracks as the viewport allows."""

    count = max(1, int(track_count))
    available = max(1.0, float(viewport_height) - float(lane_top) - 10.0)
    requested = available / count / DEFAULT_TRACK_STEP * 100.0
    return max(
        MIN_TRACK_ZOOM_PERCENT,
        min(MAX_TRACK_ZOOM_PERCENT, requested),
    )
