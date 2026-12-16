from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from statistics import median
from typing import Any, Iterable


@dataclass(frozen=True, slots=True)
class SilenceAnalysisConfig:
    """Settings for the local voice/silence detector."""

    threshold_db: float = -38.0
    min_silence_ms: int = 500
    margin_before_ms: int = 100
    margin_after_ms: int = 150
    adaptive_threshold: bool = True

    def normalized(self) -> SilenceAnalysisConfig:
        return SilenceAnalysisConfig(
            threshold_db=max(-70.0, min(-10.0, float(self.threshold_db))),
            min_silence_ms=max(100, min(10_000, int(self.min_silence_ms))),
            margin_before_ms=max(0, min(2_000, int(self.margin_before_ms))),
            margin_after_ms=max(0, min(2_000, int(self.margin_after_ms))),
            adaptive_threshold=bool(self.adaptive_threshold),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self.normalized())

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SilenceAnalysisConfig:
        return cls(
            threshold_db=float(data.get("threshold_db", -38.0)),
            min_silence_ms=int(data.get("min_silence_ms", 500)),
            margin_before_ms=int(data.get("margin_before_ms", 100)),
            margin_after_ms=int(data.get("margin_after_ms", 150)),
            adaptive_threshold=bool(data.get("adaptive_threshold", True)),
        ).normalized()


@dataclass(frozen=True, slots=True)
class SilenceProposal:
    """A removable range relative to the selected timeline clip."""

    start_us: int
    end_us: int
    raw_start_us: int
    raw_end_us: int
    average_db: float

    @property
    def duration_us(self) -> int:
        return max(0, self.end_us - self.start_us)

    @property
    def label(self) -> str:
        return (
            f"{_short_time(self.start_us)} → {_short_time(self.end_us)}"
            f"  •  {self.duration_us / 1_000_000:.2f} s"
        )

    def to_dict(self) -> dict[str, int | float]:
        return {
            "start_us": self.start_us,
            "end_us": self.end_us,
            "raw_start_us": self.raw_start_us,
            "raw_end_us": self.raw_end_us,
            "average_db": self.average_db,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SilenceProposal:
        return cls(
            start_us=int(data["start_us"]),
            end_us=int(data["end_us"]),
            raw_start_us=int(data.get("raw_start_us", data["start_us"])),
            raw_end_us=int(data.get("raw_end_us", data["end_us"])),
            average_db=float(data.get("average_db", -120.0)),
        )


@dataclass(frozen=True, slots=True)
class SilenceAnalysisResult:
    clip_id: str
    media_id: str
    timeline_start_us: int
    source_in_us: int
    clip_duration_us: int
    effective_threshold_db: float
    noise_floor_db: float
    proposals: tuple[SilenceProposal, ...]
    engine_name: str = "VAD audio adaptatif local"
    from_cache: bool = False

    @property
    def removable_duration_us(self) -> int:
        return sum(item.duration_us for item in self.proposals)

    def to_dict(self) -> dict[str, Any]:
        return {
            "clip_id": self.clip_id,
            "media_id": self.media_id,
            "timeline_start_us": self.timeline_start_us,
            "source_in_us": self.source_in_us,
            "clip_duration_us": self.clip_duration_us,
            "effective_threshold_db": self.effective_threshold_db,
            "noise_floor_db": self.noise_floor_db,
            "engine_name": self.engine_name,
            "proposals": [item.to_dict() for item in self.proposals],
        }

    @classmethod
    def from_dict(
        cls,
        data: dict[str, Any],
        *,
        from_cache: bool = False,
    ) -> SilenceAnalysisResult:
        return cls(
            clip_id=str(data["clip_id"]),
            media_id=str(data["media_id"]),
            timeline_start_us=int(data["timeline_start_us"]),
            source_in_us=int(data["source_in_us"]),
            clip_duration_us=int(data["clip_duration_us"]),
            effective_threshold_db=float(data["effective_threshold_db"]),
            noise_floor_db=float(data["noise_floor_db"]),
            engine_name=str(data.get("engine_name", "VAD audio adaptatif local")),
            proposals=tuple(
                SilenceProposal.from_dict(item)
                for item in data.get("proposals", [])
            ),
            from_cache=bool(from_cache),
        )


def rms_dbfs(samples: Iterable[int]) -> float:
    values = list(samples)
    if not values:
        return -120.0
    mean_square = sum(float(value) * float(value) for value in values) / len(values)
    if mean_square <= 1.0:
        return -120.0
    return max(-120.0, 20.0 * math.log10(math.sqrt(mean_square) / 32_768.0))


def analyze_frame_levels(
    levels_db: list[float],
    *,
    frame_duration_us: int,
    clip_id: str,
    media_id: str,
    timeline_start_us: int,
    source_in_us: int,
    clip_duration_us: int,
    config: SilenceAnalysisConfig,
) -> SilenceAnalysisResult:
    """Turn audio energy frames into conservative removable silence ranges.

    The adaptive mode can lower the user's threshold for a very quiet
    recording, but never raises it.  That conservative rule avoids deleting
    quiet syllables when a room is noisy.
    """

    settings = config.normalized()
    if not levels_db or clip_duration_us <= 0:
        return SilenceAnalysisResult(
            clip_id=clip_id,
            media_id=media_id,
            timeline_start_us=timeline_start_us,
            source_in_us=source_in_us,
            clip_duration_us=max(0, int(clip_duration_us)),
            effective_threshold_db=settings.threshold_db,
            noise_floor_db=-120.0,
            proposals=(),
        )

    smoothed = _median_smooth(levels_db, radius=2)
    noise_floor = _percentile(smoothed, 0.20)
    effective_threshold = settings.threshold_db
    if settings.adaptive_threshold:
        adaptive = max(-70.0, min(-15.0, noise_floor + 8.0))
        effective_threshold = min(effective_threshold, adaptive)

    quiet = [level < effective_threshold for level in smoothed]
    # Ignore isolated clicks or breaths shorter than 80 ms inside a long quiet
    # section.  Real speech islands are preserved.
    _fill_short_false_runs(
        quiet,
        max_frames=max(1, round(80_000 / max(1, frame_duration_us))),
    )

    minimum_us = settings.min_silence_ms * 1_000
    proposals: list[SilenceProposal] = []
    for first, last in _true_runs(quiet):
        raw_start = min(clip_duration_us, first * frame_duration_us)
        raw_end = min(clip_duration_us, last * frame_duration_us)
        if raw_end - raw_start < minimum_us:
            continue

        remove_start = raw_start
        remove_end = raw_end
        if raw_start > frame_duration_us:
            remove_start += settings.margin_after_ms * 1_000
        if raw_end < clip_duration_us - frame_duration_us:
            remove_end -= settings.margin_before_ms * 1_000
        remove_start = max(0, min(remove_start, clip_duration_us))
        remove_end = max(remove_start, min(remove_end, clip_duration_us))
        if remove_end - remove_start < 40_000:
            continue

        average = sum(smoothed[first:last]) / max(1, last - first)
        proposals.append(
            SilenceProposal(
                start_us=remove_start,
                end_us=remove_end,
                raw_start_us=raw_start,
                raw_end_us=raw_end,
                average_db=average,
            )
        )

    return SilenceAnalysisResult(
        clip_id=clip_id,
        media_id=media_id,
        timeline_start_us=int(timeline_start_us),
        source_in_us=int(source_in_us),
        clip_duration_us=int(clip_duration_us),
        effective_threshold_db=effective_threshold,
        noise_floor_db=noise_floor,
        proposals=tuple(proposals),
    )


def _median_smooth(values: list[float], radius: int) -> list[float]:
    if radius <= 0 or len(values) < 3:
        return list(values)
    return [
        median(values[max(0, index - radius) : index + radius + 1])
        for index in range(len(values))
    ]


def _percentile(values: list[float], ratio: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return -120.0
    position = max(0.0, min(1.0, ratio)) * (len(ordered) - 1)
    lower = int(position)
    upper = min(len(ordered) - 1, lower + 1)
    weight = position - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def _fill_short_false_runs(flags: list[bool], max_frames: int) -> None:
    index = 0
    while index < len(flags):
        if flags[index]:
            index += 1
            continue
        start = index
        while index < len(flags) and not flags[index]:
            index += 1
        if (
            start > 0
            and index < len(flags)
            and flags[start - 1]
            and flags[index]
            and index - start <= max_frames
        ):
            flags[start:index] = [True] * (index - start)


def _true_runs(flags: list[bool]) -> Iterable[tuple[int, int]]:
    index = 0
    while index < len(flags):
        if not flags[index]:
            index += 1
            continue
        start = index
        while index < len(flags) and flags[index]:
            index += 1
        yield start, index


def _short_time(value_us: int) -> str:
    total_ms = max(0, round(value_us / 1_000))
    minutes, remaining_ms = divmod(total_ms, 60_000)
    seconds, milliseconds = divmod(remaining_ms, 1_000)
    return f"{minutes:02d}:{seconds:02d}.{milliseconds:03d}"
