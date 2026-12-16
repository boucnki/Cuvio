from __future__ import annotations


def centered_zoom_scroll_value(
    *,
    playhead_us: int,
    new_pixels_per_second: float,
    viewport_width: int,
    maximum_scroll: int,
) -> int:
    """Return the scroll value that centres the playhead after a zoom."""

    width = max(1, int(viewport_width))
    maximum = max(0, int(maximum_scroll))
    new_pps = max(0.000001, float(new_pixels_per_second))
    new_playhead_x = max(0, int(playhead_us)) / 1_000_000 * new_pps
    return max(0, min(round(new_playhead_x - width / 2), maximum))


def followed_scroll_value(
    *,
    playhead_x: float,
    current_scroll: int,
    viewport_width: int,
    maximum_scroll: int,
    force_visible: bool = False,
) -> int:
    """Return a page-style horizontal scroll position for the playhead.

    During normal playback the viewport changes only when the playhead reaches
    78% of its width.  The next page keeps 25% of the previous view visible so
    the cut around the page boundary remains easy to read.
    """

    width = max(1, int(viewport_width))
    maximum = max(0, int(maximum_scroll))
    current = max(0, min(int(current_scroll), maximum))
    x = max(0.0, float(playhead_x))
    left = float(current)
    right = left + width

    if force_visible:
        if x < left:
            return max(0, min(round(x - width * 0.25), maximum))
        if x > right:
            return max(0, min(round(x - width * 0.75), maximum))
        return current

    right_trigger = left + width * 0.78
    left_trigger = left + width * 0.20
    if x >= right_trigger:
        return max(0, min(round(x - width * 0.25), maximum))
    if x < left_trigger and current > 0:
        return max(0, min(round(x - width * 0.75), maximum))
    return current
