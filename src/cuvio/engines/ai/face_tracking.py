from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class FaceTrackPoint:
    """One stabilized face centre in clip-relative normalized coordinates."""

    time_us: int
    center_x: float
    center_y: float

    def normalized(self, duration_us: int) -> "FaceTrackPoint":
        return FaceTrackPoint(
            time_us=max(0, min(int(self.time_us), max(0, int(duration_us)))),
            center_x=max(-0.5, min(0.5, float(self.center_x))),
            center_y=max(-0.5, min(0.5, float(self.center_y))),
        )

    def to_dict(self) -> dict[str, float | int]:
        return {
            "time_us": self.time_us,
            "center_x": self.center_x,
            "center_y": self.center_y,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "FaceTrackPoint":
        return cls(
            time_us=int(data["time_us"]),
            center_x=float(data["center_x"]),
            center_y=float(data["center_y"]),
        )


@dataclass(frozen=True, slots=True)
class FaceTrackingResult:
    clip_id: str
    points: tuple[FaceTrackPoint, ...]
    sampled_frames: int
    detected_frames: int
    from_cache: bool = False
    available: bool = True
    detail: str = ""
    maximum_faces: int = 0
    face_switches: int = 0

    @property
    def has_face(self) -> bool:
        return bool(self.points and self.detected_frames)

    def to_dict(self) -> dict:
        return {
            "clip_id": self.clip_id,
            "points": [point.to_dict() for point in self.points],
            "sampled_frames": self.sampled_frames,
            "detected_frames": self.detected_frames,
            "available": self.available,
            "detail": self.detail,
            "maximum_faces": self.maximum_faces,
            "face_switches": self.face_switches,
        }

    @classmethod
    def from_dict(cls, data: dict, *, from_cache: bool = False) -> "FaceTrackingResult":
        return cls(
            clip_id=str(data["clip_id"]),
            points=tuple(FaceTrackPoint.from_dict(item) for item in data.get("points", [])),
            sampled_frames=max(0, int(data.get("sampled_frames", 0))),
            detected_frames=max(0, int(data.get("detected_frames", 0))),
            from_cache=bool(from_cache),
            available=bool(data.get("available", True)),
            detail=str(data.get("detail", "")),
            maximum_faces=max(0, int(data.get("maximum_faces", 0))),
            face_switches=max(0, int(data.get("face_switches", 0))),
        )


def stabilize_face_track(
    points: list[FaceTrackPoint],
    *,
    duration_us: int,
    smoothing: float = 0.16,
    minimum_movement: float = 0.018,
) -> list[FaceTrackPoint]:
    """Reject jitter and smooth a selected face without introducing latency spikes."""

    if not points:
        return []
    ordered = sorted(
        (point.normalized(duration_us) for point in points),
        key=lambda point: point.time_us,
    )
    unique: list[FaceTrackPoint] = []
    for point in ordered:
        if unique and unique[-1].time_us == point.time_us:
            unique[-1] = point
        else:
            unique.append(point)

    alpha = max(0.05, min(1.0, float(smoothing)))
    stabilized: list[FaceTrackPoint] = [unique[0]]
    filtered_x = unique[0].center_x
    filtered_y = unique[0].center_y
    for point in unique[1:]:
        # A single wildly different detection is usually another person or a
        # false positive. Limit the per-sample jump before low-pass smoothing.
        delta_x = max(-0.09, min(0.09, point.center_x - filtered_x))
        delta_y = max(-0.07, min(0.07, point.center_y - filtered_y))
        filtered_x += delta_x * alpha
        filtered_y += delta_y * alpha
        previous = stabilized[-1]
        if (
            abs(filtered_x - previous.center_x) < minimum_movement
            and abs(filtered_y - previous.center_y) < minimum_movement
        ):
            continue
        stabilized.append(FaceTrackPoint(point.time_us, filtered_x, filtered_y))

    if stabilized[-1].time_us != unique[-1].time_us:
        stabilized.append(
            FaceTrackPoint(unique[-1].time_us, filtered_x, filtered_y)
        )
    return stabilized


def face_position_at(
    points: list[FaceTrackPoint] | tuple[FaceTrackPoint, ...],
    time_us: int,
) -> tuple[float, float] | None:
    """Linearly interpolate the stabilized face centre at one clip time."""

    if not points:
        return None
    ordered = sorted(points, key=lambda point: point.time_us)
    target = int(time_us)
    if target <= ordered[0].time_us:
        return ordered[0].center_x, ordered[0].center_y
    if target >= ordered[-1].time_us:
        return ordered[-1].center_x, ordered[-1].center_y
    for left, right in zip(ordered, ordered[1:]):
        if left.time_us <= target <= right.time_us:
            span = max(1, right.time_us - left.time_us)
            ratio = (target - left.time_us) / span
            return (
                left.center_x + (right.center_x - left.center_x) * ratio,
                left.center_y + (right.center_y - left.center_y) * ratio,
            )
    return ordered[-1].center_x, ordered[-1].center_y


__all__ = [
    "FaceTrackPoint",
    "FaceTrackingResult",
    "face_position_at",
    "stabilize_face_track",
]
