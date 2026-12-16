"""Video stabilisation maths (V0.7.0).

The analysis measures, for every source frame, how the picture moved since the
previous frame (translation in analysis pixels and rotation in radians, both
around the frame centre).  Rendering then follows a smoothed camera path:
each frame is rotated and shifted by ``smooth - real`` and a fixed zoom hides
the borders.  Everything here is pure computation so the preview and the
export share exactly the same numbers.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

STABILIZE_MODES: dict[str, dict[str, float]] = {
    # sigma of the Gaussian camera path (seconds) and largest automatic zoom.
    # V0.7.2: real handheld footage needs a much longer path smoothing than the
    # synthetic clips used before, and a bigger crop for strong shake.
    "douce": {"sigma_seconds": 0.8, "max_zoom": 1.12},
    "forte": {"sigma_seconds": 1.8, "max_zoom": 1.30},
    "maximale": {"sigma_seconds": 1.4, "max_zoom": 1.50},
}
MODE_LABELS = {"": "Désactivée", "douce": "Douce", "forte": "Forte", "maximale": "Maximale"}


@dataclass(frozen=True, slots=True)
class MotionAnalysis:
    width: int
    height: int
    times_us: tuple[int, ...]
    dx: tuple[float, ...]
    dy: tuple[float, ...]
    da: tuple[float, ...]

    def to_dict(self) -> dict:
        return {
            "width": self.width,
            "height": self.height,
            "times_us": list(self.times_us),
            "dx": [round(value, 4) for value in self.dx],
            "dy": [round(value, 4) for value in self.dy],
            "da": [round(value, 7) for value in self.da],
        }

    @classmethod
    def from_dict(cls, data: dict) -> "MotionAnalysis":
        times = tuple(int(value) for value in data["times_us"])
        dx = tuple(float(value) for value in data["dx"])
        dy = tuple(float(value) for value in data["dy"])
        da = tuple(float(value) for value in data["da"])
        if not (len(times) == len(dx) == len(dy) == len(da)) or not times:
            raise ValueError("analyse de mouvement incomplète")
        return cls(int(data["width"]), int(data["height"]), times, dx, dy, da)

    @property
    def frame_interval_us(self) -> float:
        if len(self.times_us) < 2:
            return 33_333.0
        steps = sorted(b - a for a, b in zip(self.times_us, self.times_us[1:]) if b > a)
        return float(steps[len(steps) // 2]) if steps else 33_333.0

    def shake_score(self) -> float:
        """Average frame-to-frame jitter, in % of the width (for messages)."""

        if len(self.dx) < 3:
            return 0.0
        total = 0.0
        for index in range(1, len(self.dx) - 1):
            total += abs(self.dx[index] - self.dx[index - 1]) + abs(
                self.dy[index] - self.dy[index - 1]
            )
        return 100.0 * total / (len(self.dx) - 2) / max(1, self.width)


@dataclass(frozen=True, slots=True)
class StabilizationPlan:
    times_us: tuple[int, ...]
    cx: tuple[float, ...]  # content shift, fraction of the width
    cy: tuple[float, ...]  # content shift, fraction of the height
    ca: tuple[float, ...]  # content rotation, radians (clockwise)
    zoom: float
    frame_interval_us: float

    @property
    def uses_rotation(self) -> bool:
        return any(abs(value) > 0.0005 for value in self.ca)


def _gaussian_smooth(values: list[float], sigma: float) -> list[float]:
    if sigma <= 0.0 or len(values) < 3:
        return list(values)
    radius = max(1, int(round(sigma * 3)))
    try:
        import numpy as np  # type: ignore
    except ImportError:  # pragma: no cover - numpy ships with OpenCV
        np = None
    if np is not None and radius < len(values):
        offsets = np.arange(-radius, radius + 1, dtype=np.float64)
        weights = np.exp(-0.5 * (offsets / sigma) ** 2)
        weights /= weights.sum()
        padded = np.pad(np.asarray(values, dtype=np.float64), radius, mode="reflect")
        return np.convolve(padded, weights[::-1], mode="valid").tolist()
    kernel = [math.exp(-0.5 * (offset / sigma) ** 2) for offset in range(-radius, radius + 1)]
    total = sum(kernel)
    kernel = [value / total for value in kernel]
    count = len(values)
    result = []
    for index in range(count):
        accumulator = 0.0
        for offset, weight in zip(range(-radius, radius + 1), kernel):
            # Mirror at the edges: the path keeps its direction instead of
            # being pulled towards a frozen first/last position.
            position = index + offset
            if position < 0:
                position = -position
            elif position >= count:
                position = 2 * (count - 1) - position
            position = max(0, min(count - 1, position))
            accumulator += weight * values[position]
        result.append(accumulator)
    return result


def _paths(analysis: MotionAnalysis) -> list[list[float]]:
    paths = []
    for deltas in (analysis.dx, analysis.dy, analysis.da):
        path, total = [], 0.0
        for value in deltas:
            total += value
            path.append(total)
        paths.append(path)
    return paths


def _sigma_frames(analysis: MotionAnalysis, mode: str) -> float:
    seconds = STABILIZE_MODES[mode]["sigma_seconds"]
    return seconds * 1_000_000 / max(1.0, analysis.frame_interval_us)


def raw_corrections(
    analysis: MotionAnalysis, mode: str
) -> tuple[list[float], list[float], list[float]]:
    """Corrections in analysis pixels / radians before any zoom limit."""

    sigma = _sigma_frames(analysis, mode)
    corrections = []
    for path in _paths(analysis):
        smooth = _gaussian_smooth(path, sigma)
        corrections.append([s - p for s, p in zip(smooth, path)])
    # V0.7.2: translation only.  Rotation estimates were noisy on real footage
    # and used up the hidden border for no visible gain.
    return corrections[0], corrections[1], [0.0] * len(corrections[0])


def _corridor_smooth(path: list[float], sigma: float, margin: float) -> list[float]:
    """Smoothest path staying within ``margin`` of the real one.

    V0.7.1: when the camera moves a lot (walking, panning), a strong smoothing
    drifts too far from the picture.  The old version then shrank the whole
    correction, tremors included, so nothing seemed stabilised.  Now each
    moment uses the strongest smoothing that still fits in the hidden border:
    big movements are followed, the small shake is still removed.
    """

    import numpy as np  # type: ignore

    count = len(path)
    real = np.asarray(path, dtype=np.float64)
    margin = max(1e-9, float(margin))
    sigmas = []
    value = max(1.0, float(sigma))
    while value > 1.0:
        sigmas.append(value)
        value *= 0.7
    sigmas.append(1.0)
    candidates = np.array([_gaussian_smooth(path, value) for value in sigmas])
    deviation = np.abs(candidates - real[None, :])
    fits = deviation <= margin * 0.95
    levels = np.full(count, float(len(sigmas) - 1))
    for index in range(len(sigmas) - 1, -1, -1):
        levels = np.where(fits[index], float(index), levels)
    # Switch to a lighter smoothing a little before it is needed.
    radius = max(1, int(round(sigmas[0])))
    padded = np.pad(levels, radius, mode="edge")
    windows = np.lib.stride_tricks.sliding_window_view(padded, 2 * radius + 1)
    levels = windows.max(axis=1)
    levels = np.clip(np.asarray(_gaussian_smooth(levels.tolist(), max(1.0, radius / 2.0))),
                     0.0, len(sigmas) - 1)
    lower = np.floor(levels).astype(int)
    upper = np.minimum(lower + 1, len(sigmas) - 1)
    fraction = levels - lower
    columns = np.arange(count)
    smooth = (candidates[lower, columns] * (1.0 - fraction)
              + candidates[upper, columns] * fraction)
    return np.clip(smooth, real - margin, real + margin).tolist()


def bounded_corrections(
    analysis: MotionAnalysis, mode: str, zoom: float
) -> tuple[list[float], list[float], list[float]]:
    """Corrections that fit inside the borders hidden by ``zoom``."""

    width, height = float(analysis.width), float(analysis.height)
    window_w, window_h = width / zoom, height / zoom
    margin_x = (width - window_w) / 2.0
    margin_y = (height - window_h) / 2.0
    # Rotation may use about a third of the room, translation the rest.
    ratio = 0.0  # V0.7.2: no rotation, the whole border serves the translation
    angle_limit = math.asin(max(0.0, ratio))
    sin_a, cos_a = math.sin(angle_limit), math.cos(angle_limit)
    room_x = margin_x - (window_h / 2.0) * sin_a - (window_w / 2.0) * (1.0 - cos_a)
    room_y = margin_y - (window_w / 2.0) * sin_a - (window_h / 2.0) * (1.0 - cos_a)
    sigma = _sigma_frames(analysis, mode)
    corrections = []
    for path, margin in zip(_paths(analysis)[:2], (room_x * 0.97, room_y * 0.97)):
        smooth = _corridor_smooth(path, sigma, margin)
        corrections.append([s - p for s, p in zip(smooth, path)])
    return corrections[0], corrections[1], [0.0] * len(corrections[0])


def _fits(cx: float, cy: float, angle: float, zoom: float, width: float, height: float) -> bool:
    """Does the crop window stay inside the rotated, shifted picture?"""

    half_w, half_h = width / 2.0, height / 2.0
    window_w, window_h = half_w / zoom, half_h / zoom
    cos_a, sin_a = math.cos(angle), math.sin(angle)
    for sx in (-1.0, 1.0):
        for sy in (-1.0, 1.0):
            # Output corner, back into the picture before the content moved.
            x = sx * window_w - cx
            y = sy * window_h - cy
            source_x = cos_a * x + sin_a * y
            source_y = -sin_a * x + cos_a * y
            if abs(source_x) > half_w + 1e-6 or abs(source_y) > half_h + 1e-6:
                return False
    return True


def _zoom_needed(cx: float, cy: float, angle: float, width: float, height: float) -> float:
    low, high = 1.0, 4.0
    if _fits(cx, cy, angle, low, width, height):
        return 1.0
    for _ in range(28):
        middle = (low + high) / 2.0
        if _fits(cx, cy, angle, middle, width, height):
            high = middle
        else:
            low = middle
    return high


def _limit(cx: float, cy: float, angle: float, zoom: float, width: float, height: float) -> float:
    """Largest factor k (0..1) so that k × correction fits with this zoom."""

    if _fits(cx, cy, angle, zoom, width, height):
        return 1.0
    low, high = 0.0, 1.0
    for _ in range(22):
        middle = (low + high) / 2.0
        if _fits(cx * middle, cy * middle, angle * middle, zoom, width, height):
            low = middle
        else:
            high = middle
    return low


def automatic_zoom(
    analysis: MotionAnalysis, mode: str, start_us: int | None = None, end_us: int | None = None
) -> float:
    """Zoom hiding the borders on [start, end], capped by the mode."""

    cx, cy, ca = raw_corrections(analysis, mode)
    needed = 1.0
    for time_us, x, y, a in zip(analysis.times_us, cx, cy, ca):
        if start_us is not None and time_us < start_us:
            continue
        if end_us is not None and time_us > end_us:
            continue
        needed = max(needed, _zoom_needed(x, y, a, analysis.width, analysis.height))
    if needed <= 1.000001:
        return 1.0
    # Rounded up: the stored zoom must never be smaller than needed.
    return min(STABILIZE_MODES[mode]["max_zoom"], math.ceil(needed * 10_000) / 10_000)


def stabilization_plan(analysis: MotionAnalysis, mode: str, zoom: float) -> StabilizationPlan:
    zoom = max(1.0, float(zoom))
    cx, cy, ca = raw_corrections(analysis, mode)
    if any(not _fits(x, y, a, zoom, analysis.width, analysis.height)
           for x, y, a in zip(cx, cy, ca)):
        cx, cy, ca = bounded_corrections(analysis, mode, zoom)
    out_x, out_y, out_a = [], [], []
    for x, y, a in zip(cx, cy, ca):
        k = _limit(x, y, a, zoom, analysis.width, analysis.height)
        out_x.append(k * x / analysis.width)
        out_y.append(k * y / analysis.height)
        out_a.append(k * a)
    return StabilizationPlan(
        analysis.times_us,
        tuple(out_x),
        tuple(out_y),
        tuple(out_a),
        zoom,
        analysis.frame_interval_us,
    )


def estimated_reduction(analysis: MotionAnalysis, mode: str, zoom: float) -> float:
    """Share (0..1) of the camera shake the plan removes (V0.7.2).

    Compares the frame-to-frame movement of the picture before and after the
    correction, in the output picture (after the zoom), so a crop too small
    for the shake shows up as a low number instead of a false promise.
    """

    plan = stabilization_plan(analysis, mode, zoom)
    if len(plan.cx) < 3:
        return 0.0
    before = after = 0.0
    for index in range(1, len(plan.cx)):
        vx = analysis.dx[index]
        vy = analysis.dy[index]
        ax = vx + (plan.cx[index] - plan.cx[index - 1]) * analysis.width
        ay = vy + (plan.cy[index] - plan.cy[index - 1]) * analysis.height
        before += vx * vx + vy * vy
        after += ax * ax + ay * ay
    if before <= 1e-9:
        return 0.0
    return max(0.0, min(1.0, 1.0 - math.sqrt(after / before)))


def command_lines(
    plan: StabilizationPlan,
    *,
    seek_start_us: int,
    first_us: int,
    last_us: int,
    name: str,
) -> list[str]:
    """``sendcmd`` lines for the frames between ``first_us`` and ``last_us``.

    Times are relative to ``seek_start_us`` (the input's ``-ss``) and fire
    half a frame early so every frame gets its own correction.
    """

    half = plan.frame_interval_us / 2.0
    window_start = first_us - 2 * plan.frame_interval_us
    window_end = last_us + 2 * plan.frame_interval_us
    entries: list[tuple[float, str]] = []
    for time_us, x, y, a in zip(plan.times_us, plan.cx, plan.cy, plan.ca):
        if time_us < window_start:
            continue
        if time_us > window_end:
            break
        command = (
            f"crop@{name} x (iw-ow)/2+({-x:.6f})*iw, "
            f"crop@{name} y (ih-oh)/2+({-y:.6f})*ih"
        )
        if plan.uses_rotation:
            command += f", rotate@{name} a {a:.7f}"
        entries.append(((time_us - seek_start_us - half) / 1_000_000, command))
    if not entries:
        return []
    # The latest correction at or before the first frame applies from 0.
    before = [command for moment, command in entries if moment <= 0.0]
    lines = [f"0.0 {before[-1] if before else entries[0][1]};"]
    lines.extend(
        f"{moment:.6f} {command};" for moment, command in entries if moment > 0.0
    )
    return lines


def render_filters(plan: StabilizationPlan, command_file: str, name: str) -> list[str]:
    """Filters placed on the source frames, before trim and speed."""

    zoom = f"{plan.zoom:.4f}"
    filters = [f"sendcmd=f='{command_file}'"]
    if plan.uses_rotation:
        filters.append(f"rotate@{name}=a=0:ow=iw:oh=ih:c=black")
    filters.append(
        f"crop@{name}=w=trunc(iw/{zoom}/2)*2:h=trunc(ih/{zoom}/2)*2:"
        "x=(iw-ow)/2:y=(ih-oh)/2"
    )
    return filters


__all__ = [
    "MODE_LABELS",
    "MotionAnalysis",
    "STABILIZE_MODES",
    "StabilizationPlan",
    "automatic_zoom",
    "command_lines",
    "raw_corrections",
    "render_filters",
    "stabilization_plan",
]
