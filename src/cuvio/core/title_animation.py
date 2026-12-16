from __future__ import annotations

from dataclasses import dataclass, field
from math import floor, isfinite
from typing import Any, Mapping


TITLE_ANIMATION_CATEGORIES = ("entry", "accent", "exit")
TITLE_ANIMATION_SCHEMA_VERSION = 1
MIN_ANIMATION_DURATION_FRAMES = 1
MAX_ANIMATION_DURATION_FRAMES = 600


def _clean_parameter(value: object, *, depth: int = 0) -> Any:
    """Return a bounded, JSON-safe copy of one preset parameter.

    Animation presets are project data, not executable payloads. Keeping their
    parameters deliberately small and scalar also makes future preset packs
    independent from Python object identity.
    """

    if depth > 6:
        raise ValueError("Les paramètres d'animation sont trop imbriqués.")
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        if not isfinite(value):
            raise ValueError("Un paramètre d'animation doit être fini.")
        return value
    if isinstance(value, str):
        return value[:1024]
    if isinstance(value, (list, tuple)):
        return [_clean_parameter(item, depth=depth + 1) for item in value[:64]]
    if isinstance(value, Mapping):
        return {
            str(key)[:128]: _clean_parameter(item, depth=depth + 1)
            for key, item in list(value.items())[:64]
        }
    raise TypeError("Type de paramètre d'animation non pris en charge.")


def normalized_animation_parameters(value: object) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise TypeError("Les paramètres d'animation doivent former un objet.")
    return _clean_parameter(value)


@dataclass(slots=True)
class TitleAnimationSlot:
    effect_id: str
    duration_frames: int = 12
    enabled: bool = True
    parameters: dict[str, Any] = field(default_factory=dict)

    def clamp(self) -> None:
        self.effect_id = str(self.effect_id).strip()[:128]
        if not self.effect_id:
            raise ValueError("Une animation doit posséder un identifiant.")
        self.duration_frames = max(
            MIN_ANIMATION_DURATION_FRAMES,
            min(MAX_ANIMATION_DURATION_FRAMES, int(self.duration_frames)),
        )
        self.enabled = bool(self.enabled)
        self.parameters = normalized_animation_parameters(self.parameters)

    def to_dict(self) -> dict[str, Any]:
        self.clamp()
        return {
            "effect_id": self.effect_id,
            "duration_frames": self.duration_frames,
            "enabled": self.enabled,
            "parameters": normalized_animation_parameters(self.parameters),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> TitleAnimationSlot | None:
        effect_id = str(data.get("effect_id", "")).strip()
        if not effect_id:
            return None
        try:
            parameters = normalized_animation_parameters(data.get("parameters", {}))
        except (TypeError, ValueError):
            parameters = {}
        try:
            duration_frames = int(data.get("duration_frames", 12))
        except (TypeError, ValueError, OverflowError):
            duration_frames = 12
        slot = cls(
            effect_id=effect_id,
            duration_frames=duration_frames,
            enabled=bool(data.get("enabled", True)),
            parameters=parameters,
        )
        slot.clamp()
        return slot


@dataclass(slots=True)
class TitleAnimationComposition:
    entry: TitleAnimationSlot | None = None
    accent: TitleAnimationSlot | None = None
    exit: TitleAnimationSlot | None = None
    schema_version: int = TITLE_ANIMATION_SCHEMA_VERSION

    def slot(self, category: str) -> TitleAnimationSlot | None:
        category = str(category).lower().strip()
        if category not in TITLE_ANIMATION_CATEGORIES:
            raise ValueError(f"Catégorie d'animation inconnue : {category!r}.")
        return getattr(self, category)

    def set_slot(self, category: str, slot: TitleAnimationSlot | None) -> None:
        category = str(category).lower().strip()
        if category not in TITLE_ANIMATION_CATEGORIES:
            raise ValueError(f"Catégorie d'animation inconnue : {category!r}.")
        if slot is not None:
            slot.clamp()
            # Rebuild from JSON-safe data so callers cannot mutate a title by
            # retaining a reference to the supplied parameter dictionary.
            slot = TitleAnimationSlot.from_dict(slot.to_dict())
        setattr(self, category, slot)

    @property
    def is_empty(self) -> bool:
        return not any(self.slot(category) for category in TITLE_ANIMATION_CATEGORIES)

    def clamp(self) -> None:
        self.schema_version = TITLE_ANIMATION_SCHEMA_VERSION
        for category in TITLE_ANIMATION_CATEGORIES:
            slot = self.slot(category)
            if slot is not None:
                slot.clamp()

    def to_dict(self) -> dict[str, Any]:
        self.clamp()
        return {
            "schema_version": TITLE_ANIMATION_SCHEMA_VERSION,
            **{
                category: (
                    self.slot(category).to_dict()
                    if self.slot(category) is not None
                    else None
                )
                for category in TITLE_ANIMATION_CATEGORIES
            },
        }

    @classmethod
    def from_dict(cls, data: object) -> TitleAnimationComposition:
        if not isinstance(data, Mapping):
            return cls()
        composition = cls()
        for category in TITLE_ANIMATION_CATEGORIES:
            raw = data.get(category)
            if isinstance(raw, Mapping):
                composition.set_slot(category, TitleAnimationSlot.from_dict(raw))
        composition.clamp()
        return composition


@dataclass(frozen=True, slots=True)
class TitleAnimationRange:
    category: str
    start_frame: int
    end_frame: int
    requested_duration_frames: int

    @property
    def duration_frames(self) -> int:
        return max(0, self.end_frame - self.start_frame)

    def contains(self, frame: int) -> bool:
        return self.start_frame <= int(frame) < self.end_frame

    def progress(self, frame: int) -> float:
        """Return normalized recipe time for a frame inside this range."""

        if self.duration_frames <= 1:
            return 1.0 if int(frame) >= self.start_frame else 0.0
        return max(
            0.0,
            min(1.0, (int(frame) - self.start_frame) / (self.duration_frames - 1)),
        )


@dataclass(frozen=True, slots=True)
class TitleAnimationPlan:
    total_frames: int
    ranges: tuple[TitleAnimationRange, ...] = ()
    suppressed_categories: tuple[str, ...] = ()

    def range_for(self, category: str) -> TitleAnimationRange | None:
        category = str(category).lower().strip()
        return next((item for item in self.ranges if item.category == category), None)


@dataclass(frozen=True, slots=True)
class TitleAnimationContribution:
    """Relative output of a recipe, composed over manual title properties.

    Recipes never own or replace the user's static values/keyframes. Position,
    rotation, crop and blur are offsets; scales and opacity are multipliers.
    The identity contribution therefore restores the exact manual result.
    """

    position_x_offset: float = 0.0
    position_y_offset: float = 0.0
    scale_factor: float = 1.0
    scale_x_factor: float = 1.0
    scale_y_factor: float = 1.0
    rotation_offset_degrees: float = 0.0
    opacity_factor: float = 1.0
    crop_left_offset_percent: float = 0.0
    crop_right_offset_percent: float = 0.0
    directional_blur_offset_px: float = 0.0
    directional_blur_angle_offset_degrees: float = 0.0


def effective_title_property(
    property_name: str,
    manual_value: float,
    contribution: TitleAnimationContribution,
) -> float:
    """Compose one semantic recipe value over the manual/keyframed baseline."""

    name = str(property_name)
    value = float(manual_value)
    if name == "position_x":
        return value + contribution.position_x_offset
    if name == "position_y":
        return value + contribution.position_y_offset
    if name == "scale_percent":
        return value * contribution.scale_factor
    if name == "scale_x_percent":
        return value * contribution.scale_x_factor
    if name == "scale_y_percent":
        return value * contribution.scale_y_factor
    if name == "rotation_degrees":
        return value + contribution.rotation_offset_degrees
    if name == "opacity_percent":
        return value * contribution.opacity_factor
    if name == "crop_left_percent":
        return value + contribution.crop_left_offset_percent
    if name == "crop_right_percent":
        return value + contribution.crop_right_offset_percent
    if name == "directional_blur_px":
        return value + contribution.directional_blur_offset_px
    if name == "directional_blur_angle_degrees":
        return value + contribution.directional_blur_angle_offset_degrees
    raise ValueError(f"Propriété de titre animée inconnue : {name!r}.")


def duration_us_to_frames(
    duration_us: int,
    fps_numerator: int,
    fps_denominator: int = 1,
) -> int:
    """Convert a half-open timeline duration to its covering frame count."""

    duration = max(0, int(duration_us))
    numerator = max(1, int(fps_numerator))
    denominator = max(1, int(fps_denominator)) * 1_000_000
    if duration == 0:
        return 0
    return max(1, (duration * numerator + denominator - 1) // denominator)


def time_us_to_frame_index(
    time_us: int,
    fps_numerator: int,
    fps_denominator: int = 1,
) -> int:
    numerator = max(1, int(fps_numerator))
    denominator = max(1, int(fps_denominator)) * 1_000_000
    # Frame times are whole microseconds: frame 4 at 30 i/s starts at
    # 133 333 µs, i.e. 3.99999 frames.  One microsecond of tolerance keeps
    # each frame on its own index (V0.4.9.0; it was showing frame 3 twice).
    return max(0, (int(time_us) + 1) * numerator // denominator)


def _compressed_durations(
    requested: dict[str, int], total_frames: int
) -> tuple[dict[str, int], tuple[str, ...]]:
    if total_frames <= 0 or not requested:
        return {}, tuple(requested)

    # If even one frame per slot is impossible, keep the edit readable by
    # preferring the two edge semantics, then the middle accent.
    priority = ("entry", "exit", "accent")
    if total_frames < len(requested):
        kept = [name for name in priority if name in requested][:total_frames]
        return (
            {name: 1 for name in kept},
            tuple(name for name in TITLE_ANIMATION_CATEGORIES if name in requested and name not in kept),
        )

    requested_total = sum(requested.values())
    if requested_total <= total_frames:
        return dict(requested), ()

    scale = total_frames / requested_total
    allocations = {
        name: max(1, floor(duration * scale))
        for name, duration in requested.items()
    }
    fractions = sorted(
        requested,
        key=lambda name: (requested[name] * scale - floor(requested[name] * scale), -TITLE_ANIMATION_CATEGORIES.index(name)),
        reverse=True,
    )
    while sum(allocations.values()) < total_frames:
        for name in fractions:
            if sum(allocations.values()) >= total_frames:
                break
            allocations[name] += 1
    while sum(allocations.values()) > total_frames:
        for name in reversed(fractions):
            if allocations[name] > 1:
                allocations[name] -= 1
                break
        else:  # defensive: the minimum allocation already equals the budget
            break
    return allocations, ()


def plan_title_animations(
    composition: TitleAnimationComposition,
    total_frames: int,
) -> TitleAnimationPlan:
    """Place Entry at the head, Exit at the tail and Accent in the middle.

    Ranges are half-open and never overlap. Requested slot durations remain
    untouched; only this transient execution plan is compressed.
    """

    total = max(0, int(total_frames))
    requested = {
        category: max(
            MIN_ANIMATION_DURATION_FRAMES,
            min(MAX_ANIMATION_DURATION_FRAMES, int(slot.duration_frames)),
        )
        for category in TITLE_ANIMATION_CATEGORIES
        if (slot := composition.slot(category)) is not None and slot.enabled
    }
    allocations, suppressed = _compressed_durations(requested, total)
    entry_duration = allocations.get("entry", 0)
    exit_duration = allocations.get("exit", 0)
    middle_start = entry_duration
    middle_end = max(middle_start, total - exit_duration)
    ranges: list[TitleAnimationRange] = []
    if entry_duration:
        ranges.append(
            TitleAnimationRange("entry", 0, entry_duration, requested["entry"])
        )
    accent_duration = min(allocations.get("accent", 0), middle_end - middle_start)
    if accent_duration:
        accent_start = middle_start + (middle_end - middle_start - accent_duration) // 2
        ranges.append(
            TitleAnimationRange(
                "accent",
                accent_start,
                accent_start + accent_duration,
                requested["accent"],
            )
        )
    if exit_duration:
        ranges.append(
            TitleAnimationRange(
                "exit", total - exit_duration, total, requested["exit"]
            )
        )
    return TitleAnimationPlan(total, tuple(ranges), suppressed)
