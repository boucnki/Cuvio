from __future__ import annotations

from dataclasses import asdict, dataclass
from math import sqrt
from statistics import median
from typing import Any, Iterable


@dataclass(frozen=True, slots=True)
class SceneDetectionConfig:
    """User-facing settings for visual shot-change detection."""

    sensitivity_percent: int = 55
    minimum_interval_ms: int = 500

    def normalized(self) -> SceneDetectionConfig:
        return SceneDetectionConfig(
            sensitivity_percent=max(1, min(100, int(self.sensitivity_percent))),
            minimum_interval_ms=max(100, min(10_000, int(self.minimum_interval_ms))),
        )

    @property
    def composition_threshold(self) -> float:
        """Minimum durable composition distance used by the hybrid detector."""

        # V0.3.9.1: make neighbouring framings a little easier to separate.
        # The temporal persistence checks below still reject a hand, blur or
        # other short obstruction even at the more permissive default.
        value = 0.215 - self.normalized().sensitivity_percent * 0.00220
        return max(0.035, min(0.19, value))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self.normalized())

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SceneDetectionConfig:
        return cls(
            sensitivity_percent=int(data.get("sensitivity_percent", 55)),
            minimum_interval_ms=int(data.get("minimum_interval_ms", 500)),
        ).normalized()


@dataclass(frozen=True, slots=True)
class SceneCut:
    """One cut point, relative to the selected clip."""

    time_us: int

    @property
    def label(self) -> str:
        return _short_time(self.time_us)

    def to_dict(self) -> dict[str, int]:
        return {"time_us": int(self.time_us)}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SceneCut:
        return cls(time_us=int(data["time_us"]))


@dataclass(frozen=True, slots=True)
class SceneDetectionResult:
    clip_id: str
    media_id: str
    timeline_start_us: int
    source_in_us: int
    clip_duration_us: int
    threshold: float
    cuts: tuple[SceneCut, ...]
    engine_name: str = "Détection des cadrages durables"
    from_cache: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "clip_id": self.clip_id,
            "media_id": self.media_id,
            "timeline_start_us": self.timeline_start_us,
            "source_in_us": self.source_in_us,
            "clip_duration_us": self.clip_duration_us,
            "threshold": self.threshold,
            "engine_name": self.engine_name,
            "cuts": [item.to_dict() for item in self.cuts],
        }

    @classmethod
    def from_dict(
        cls,
        data: dict[str, Any],
        *,
        from_cache: bool = False,
    ) -> SceneDetectionResult:
        return cls(
            clip_id=str(data["clip_id"]),
            media_id=str(data["media_id"]),
            timeline_start_us=int(data["timeline_start_us"]),
            source_in_us=int(data["source_in_us"]),
            clip_duration_us=int(data["clip_duration_us"]),
            threshold=float(data["threshold"]),
            engine_name=str(data.get("engine_name", "Détection des cadrages durables")),
            cuts=tuple(SceneCut.from_dict(item) for item in data.get("cuts", [])),
            from_cache=bool(from_cache),
        )


def normalized_scene_times(
    times_us: Iterable[int],
    *,
    clip_duration_us: int,
    minimum_interval_us: int,
    edge_margin_us: int = 40_000,
) -> tuple[int, ...]:
    """Sort and de-duplicate cut points while protecting tiny edge segments."""

    duration = max(0, int(clip_duration_us))
    edge = max(1, int(edge_margin_us))
    interval = max(edge, int(minimum_interval_us))
    accepted: list[int] = []
    for value in sorted({max(0, int(item)) for item in times_us}):
        if value < edge or duration - value < edge:
            continue
        if accepted and value - accepted[-1] < interval:
            continue
        accepted.append(value)
    return tuple(accepted)


def frame_composition_signature(
    frame: bytes,
    *,
    width: int,
    height: int,
    sample_step: int = 2,
) -> tuple[float, ...]:
    """Build a small spatial colour/texture signature from one RGB frame.

    The 4x3 grid keeps enough layout information to distinguish two camera
    framings while remaining cheap to compute in pure Python.  Sampling every
    second pixel makes long phone clips practical without adding a new runtime
    dependency to the scene detector.
    """

    width = max(1, int(width))
    height = max(1, int(height))
    step = max(1, int(sample_step))
    expected = width * height * 3
    if len(frame) < expected:
        raise ValueError("L’image RGB est incomplète.")

    columns = 4
    rows = 3
    cell_count = columns * rows
    counts = [0] * cell_count
    red = [0.0] * cell_count
    green = [0.0] * cell_count
    blue = [0.0] * cell_count
    luma = [0.0] * cell_count
    luma_squared = [0.0] * cell_count
    edge = [0.0] * cell_count
    edge_counts = [0] * cell_count

    pixels = memoryview(frame)
    for y in range(0, height, step):
        row_cell = min(rows - 1, y * rows // height)
        previous_luma = -1
        previous_cell = -1
        for x in range(0, width, step):
            offset = (y * width + x) * 3
            r = int(pixels[offset])
            g = int(pixels[offset + 1])
            b = int(pixels[offset + 2])
            cell = row_cell * columns + min(columns - 1, x * columns // width)
            value = (77 * r + 150 * g + 29 * b) >> 8
            counts[cell] += 1
            red[cell] += r
            green[cell] += g
            blue[cell] += b
            luma[cell] += value
            luma_squared[cell] += value * value
            if previous_luma >= 0 and previous_cell == cell:
                edge[cell] += abs(value - previous_luma)
                edge_counts[cell] += 1
            previous_luma = value
            previous_cell = cell

    signature: list[float] = []
    for index in range(cell_count):
        count = max(1, counts[index])
        mean_luma = luma[index] / count
        variance = max(0.0, luma_squared[index] / count - mean_luma * mean_luma)
        signature.extend(
            (
                red[index] / count / 255.0,
                green[index] / count / 255.0,
                blue[index] / count / 255.0,
                sqrt(variance) / 255.0,
                edge[index] / max(1, edge_counts[index]) / 255.0,
            )
        )
    return tuple(signature)


def composition_distance(
    first: tuple[float, ...],
    second: tuple[float, ...],
) -> float:
    """Return a normalized distance between two composition signatures."""

    if len(first) != len(second) or len(first) % 5:
        raise ValueError("Les signatures visuelles sont incompatibles.")
    cell_scores: list[float] = []
    for offset in range(0, len(first), 5):
        colour = sum(
            abs(first[offset + channel] - second[offset + channel])
            for channel in range(3)
        ) / 3.0
        texture = abs(first[offset + 3] - second[offset + 3])
        detail = abs(first[offset + 4] - second[offset + 4])
        cell_scores.append(colour * 0.72 + texture * 0.18 + detail * 0.10)
    return sum(cell_scores) / max(1, len(cell_scores))


def detect_persistent_scene_changes(
    signatures: Iterable[tuple[float, ...]],
    *,
    sample_fps: float,
    sensitivity_percent: int,
    minimum_interval_ms: int,
    diagnostics: list[dict[str, Any]] | None = None,
) -> tuple[int, ...]:
    """Detect durable framing changes and reject brief occlusions.

    Each candidate compares stable image windows separated by a short ignored
    gap.  The gap absorbs a passing hand, motion blur and the fastest part of a
    camera move.  A second future window rejects a temporary obstruction that
    simply returns to the preceding composition.
    """

    frames = tuple(signatures)
    fps = max(1.0, float(sample_fps))
    if len(frames) < 8:
        return ()
    threshold = SceneDetectionConfig(
        sensitivity_percent=sensitivity_percent,
        minimum_interval_ms=minimum_interval_ms,
    ).composition_threshold
    window = max(2, round(fps * 0.50))
    gap = max(1, round(fps * 0.25))
    earliest = window + gap
    latest = len(frames) - window - gap
    if latest <= earliest:
        return ()

    scored: list[tuple[int, float, float]] = []
    near_misses: list[tuple[int, float, float]] = []
    temporary_obstructions: list[tuple[int, float, float]] = []
    for boundary in range(earliest, latest + 1):
        left_frames = frames[boundary - gap - window : boundary - gap]
        right_frames = frames[boundary + gap : boundary + gap + window]
        before = _median_signature(left_frames)
        after = _median_signature(right_frames)
        between = composition_distance(before, after)
        left_noise = median(
            composition_distance(item, before) for item in left_frames
        )
        right_noise = median(
            composition_distance(item, after) for item in right_frames
        )
        score = between - 0.55 * (left_noise + right_noise)
        if score < threshold:
            if score >= threshold * 0.68:
                near_misses.append((boundary, score, between))
            continue

        late_start = boundary + gap + window
        late_end = late_start + window
        if late_end <= len(frames):
            later = _median_signature(frames[late_start:late_end])
            returned_to_before = composition_distance(before, later)
            moved_away_from_after = composition_distance(after, later)
            if (
                returned_to_before < max(threshold * 0.58, between * 0.48)
                and moved_away_from_after > threshold * 0.70
            ):
                temporary_obstructions.append((boundary, score, between))
                continue
        scored.append((boundary, score, between))

    # A temporary full-frame obstruction can create one apparent boundary on
    # each side of the occluded frames.  Once the return to the former framing
    # is proven, suppress the complete local pair rather than only its centre.
    if temporary_obstructions and scored:
        obstruction_indices = tuple(item[0] for item in temporary_obstructions)
        obstruction_radius = window + 2 * gap
        retained: list[tuple[int, float, float]] = []
        for candidate in scored:
            if any(
                abs(candidate[0] - index) <= obstruction_radius
                for index in obstruction_indices
            ):
                temporary_obstructions.append(candidate)
            else:
                retained.append(candidate)
        scored = retained

    _record_candidate_peaks(
        diagnostics,
        near_misses,
        fps=fps,
        threshold=threshold,
        status="sous_seuil",
    )
    _record_candidate_peaks(
        diagnostics,
        temporary_obstructions,
        fps=fps,
        threshold=threshold,
        status="obstruction_temporaire",
    )

    if not scored:
        return ()

    # A pan creates a broad hill of scores.  Keep only the strongest point of
    # each hill before enforcing the user-facing minimum interval.
    clusters: list[list[tuple[int, float, float]]] = []
    for candidate in scored:
        if clusters and candidate[0] - clusters[-1][-1][0] <= 1:
            clusters[-1].append(candidate)
        else:
            clusters.append([candidate])
    peaks: list[tuple[int, float, float]] = []
    for cluster in clusters:
        best_score = max(item[1] for item in cluster)
        contenders = [item for item in cluster if item[1] >= best_score - 0.004]
        peaks.append(contenders[len(contenders) // 2])
    minimum_frames = max(1, round(fps * max(100, minimum_interval_ms) / 1_000))
    accepted: list[tuple[int, float, float]] = []
    for candidate in sorted(peaks, key=lambda item: item[1], reverse=True):
        if all(abs(candidate[0] - other[0]) >= minimum_frames for other in accepted):
            accepted.append(candidate)
            _record_candidate(
                diagnostics,
                candidate,
                fps=fps,
                threshold=threshold,
                status="accepte",
            )
        else:
            _record_candidate(
                diagnostics,
                candidate,
                fps=fps,
                threshold=threshold,
                status="trop_proche",
            )
    return tuple(
        round(index / fps * 1_000_000)
        for index, _score, _between in sorted(accepted)
    )


def _record_candidate_peaks(
    diagnostics: list[dict[str, Any]] | None,
    candidates: list[tuple[int, float, float]],
    *,
    fps: float,
    threshold: float,
    status: str,
) -> None:
    """Keep one concise diagnostic entry per neighbouring score hill."""

    if diagnostics is None or not candidates:
        return
    clusters: list[list[tuple[int, float, float]]] = []
    for candidate in candidates:
        if clusters and candidate[0] - clusters[-1][-1][0] <= 1:
            clusters[-1].append(candidate)
        else:
            clusters.append([candidate])
    for cluster in clusters:
        _record_candidate(
            diagnostics,
            max(cluster, key=lambda item: item[1]),
            fps=fps,
            threshold=threshold,
            status=status,
        )


def _record_candidate(
    diagnostics: list[dict[str, Any]] | None,
    candidate: tuple[int, float, float],
    *,
    fps: float,
    threshold: float,
    status: str,
) -> None:
    if diagnostics is None or len(diagnostics) >= 120:
        return
    index, score, difference = candidate
    diagnostics.append(
        {
            "time_us": round(index / fps * 1_000_000),
            "score": round(score, 5),
            "difference": round(difference, 5),
            "threshold": round(threshold, 5),
            "status": status,
        }
    )


def _median_signature(
    signatures: Iterable[tuple[float, ...]],
) -> tuple[float, ...]:
    values = tuple(signatures)
    if not values:
        raise ValueError("La fenêtre visuelle est vide.")
    return tuple(median(item[index] for item in values) for index in range(len(values[0])))


def _short_time(value_us: int) -> str:
    total_ms = max(0, round(value_us / 1_000))
    minutes, remaining_ms = divmod(total_ms, 60_000)
    seconds, milliseconds = divmod(remaining_ms, 1_000)
    return f"{minutes:02d}:{seconds:02d}.{milliseconds:03d}"
