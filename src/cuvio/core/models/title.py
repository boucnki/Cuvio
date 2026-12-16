from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from cuvio.core.keyframes import (
    PropertyKeyframe,
    normalized_property_keyframes,
    property_value_at,
    slice_property_keyframes,
)
from cuvio.core.title_animation import (
    TitleAnimationComposition,
    TitleAnimationPlan,
    duration_us_to_frames,
    plan_title_animations,
    time_us_to_frame_index,
)


# Titles may legitimately need much more enlargement than a video clip (for
# example one or two glyphs stretched across the frame). Keep the media limit
# at 400 %, but allow title transforms to reach the safe 4K compositor ceiling.
TITLE_SCALE_MAX_PERCENT = 1000.0

TITLE_ANIMATABLE_LIMITS: dict[str, tuple[float, float]] = {
    "position_x": (-10_000.0, 10_000.0),
    "position_y": (-10_000.0, 10_000.0),
    "scale_percent": (1.0, TITLE_SCALE_MAX_PERCENT),
    "scale_x_percent": (1.0, TITLE_SCALE_MAX_PERCENT),
    "scale_y_percent": (1.0, TITLE_SCALE_MAX_PERCENT),
    "rotation_degrees": (-180.0, 180.0),
    "opacity_percent": (0.0, 100.0),
    "crop_left_percent": (0.0, 99.0),
    "crop_right_percent": (0.0, 99.0),
    "directional_blur_px": (0.0, 128.0),
    "directional_blur_angle_degrees": (-180.0, 180.0),
}
TITLE_ANIMATABLE_PROPERTIES = frozenset(TITLE_ANIMATABLE_LIMITS)


def _color(value: object, fallback: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return fallback
    return tuple(max(0.0, min(1.0, float(channel))) for channel in value)  # type: ignore[return-value]


@dataclass(slots=True)
class TitleStyle:
    font_family: str = "Segoe UI"
    font_size_px: float = 96.0
    font_weight: int = 400
    italic: bool = False
    alignment: str = "center"
    fill_rgba: tuple[float, float, float, float] = (1.0, 1.0, 1.0, 1.0)
    outline_rgba: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    outline_width_px: float = 0.0
    shadow_rgba: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    shadow_offset_x_px: float = 0.0
    shadow_offset_y_px: float = 0.0
    shadow_blur_px: float = 0.0
    background_rgba: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    background_padding_x_px: float = 0.0
    background_padding_y_px: float = 0.0
    background_radius_px: float = 0.0
    line_spacing_multiplier: float = 1.0
    maximum_width_percent: float = 80.0
    letter_spacing_px: float = 0.0
    text_case: str = "normal"
    fill_gradient_enabled: bool = False
    fill_gradient_rgba: tuple[float, float, float, float] = (1.0, 1.0, 1.0, 1.0)
    fill_gradient_angle_degrees: float = 0.0
    secondary_outline_rgba: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    secondary_outline_width_px: float = 0.0
    extrusion_rgba: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    extrusion_depth_px: float = 0.0
    extrusion_angle_degrees: float = 45.0
    glow_rgba: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    glow_radius_px: float = 0.0
    decoration_line_enabled: bool = False
    decoration_line_position: str = "bottom"
    decoration_line_rgba: tuple[float, float, float, float] = (1.0, 1.0, 1.0, 1.0)
    decoration_line_width_px: float = 4.0
    decoration_line_length_percent: float = 100.0
    decoration_line_offset_px: float = 12.0

    def clamp(self) -> None:
        self.font_family = str(self.font_family or "Segoe UI")
        self.font_size_px = max(4.0, min(1000.0, float(self.font_size_px)))
        self.font_weight = max(1, min(999, int(self.font_weight)))
        self.italic = bool(self.italic)
        if self.alignment not in {"left", "center", "right"}:
            self.alignment = "center"
        self.fill_rgba = _color(self.fill_rgba, (1.0, 1.0, 1.0, 1.0))
        self.outline_rgba = _color(self.outline_rgba, (0.0, 0.0, 0.0, 0.0))
        self.outline_width_px = max(0.0, min(64.0, float(self.outline_width_px)))
        self.shadow_rgba = _color(self.shadow_rgba, (0.0, 0.0, 0.0, 0.0))
        self.shadow_offset_x_px = max(-500.0, min(500.0, float(self.shadow_offset_x_px)))
        self.shadow_offset_y_px = max(-500.0, min(500.0, float(self.shadow_offset_y_px)))
        self.shadow_blur_px = max(0.0, min(128.0, float(self.shadow_blur_px)))
        self.background_rgba = _color(self.background_rgba, (0.0, 0.0, 0.0, 0.0))
        self.background_padding_x_px = max(0.0, min(500.0, float(self.background_padding_x_px)))
        self.background_padding_y_px = max(0.0, min(500.0, float(self.background_padding_y_px)))
        self.background_radius_px = max(0.0, min(500.0, float(self.background_radius_px)))
        self.line_spacing_multiplier = max(0.5, min(4.0, float(self.line_spacing_multiplier)))
        self.maximum_width_percent = max(5.0, min(100.0, float(self.maximum_width_percent)))
        self.letter_spacing_px = max(-50.0, min(200.0, float(self.letter_spacing_px)))
        if self.text_case not in {"normal", "uppercase", "lowercase"}:
            self.text_case = "normal"
        self.fill_gradient_enabled = bool(self.fill_gradient_enabled)
        self.fill_gradient_rgba = _color(self.fill_gradient_rgba, self.fill_rgba)
        self.fill_gradient_angle_degrees = max(
            -180.0, min(180.0, float(self.fill_gradient_angle_degrees))
        )
        self.secondary_outline_rgba = _color(
            self.secondary_outline_rgba, (0.0, 0.0, 0.0, 0.0)
        )
        self.secondary_outline_width_px = max(
            0.0, min(128.0, float(self.secondary_outline_width_px))
        )
        self.extrusion_rgba = _color(self.extrusion_rgba, (0.0, 0.0, 0.0, 0.0))
        self.extrusion_depth_px = max(0.0, min(256.0, float(self.extrusion_depth_px)))
        self.extrusion_angle_degrees = max(
            -180.0, min(180.0, float(self.extrusion_angle_degrees))
        )
        self.glow_rgba = _color(self.glow_rgba, (0.0, 0.0, 0.0, 0.0))
        self.glow_radius_px = max(0.0, min(256.0, float(self.glow_radius_px)))
        self.decoration_line_enabled = bool(self.decoration_line_enabled)
        if self.decoration_line_position not in {"top", "bottom", "left", "right"}:
            self.decoration_line_position = "bottom"
        self.decoration_line_rgba = _color(
            self.decoration_line_rgba, (1.0, 1.0, 1.0, 1.0)
        )
        self.decoration_line_width_px = max(
            1.0, min(128.0, float(self.decoration_line_width_px))
        )
        self.decoration_line_length_percent = max(
            5.0, min(200.0, float(self.decoration_line_length_percent))
        )
        self.decoration_line_offset_px = max(
            -256.0, min(256.0, float(self.decoration_line_offset_px))
        )

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["fill_rgba"] = list(self.fill_rgba)
        result["outline_rgba"] = list(self.outline_rgba)
        result["shadow_rgba"] = list(self.shadow_rgba)
        result["background_rgba"] = list(self.background_rgba)
        result["fill_gradient_rgba"] = list(self.fill_gradient_rgba)
        result["secondary_outline_rgba"] = list(self.secondary_outline_rgba)
        result["extrusion_rgba"] = list(self.extrusion_rgba)
        result["glow_rgba"] = list(self.glow_rgba)
        result["decoration_line_rgba"] = list(self.decoration_line_rgba)
        return result

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TitleStyle:
        style = cls(
            font_family=str(data.get("font_family", "Segoe UI")),
            font_size_px=float(data.get("font_size_px", 96.0)),
            font_weight=int(data.get("font_weight", 400)),
            italic=bool(data.get("italic", False)),
            alignment=str(data.get("alignment", "center")),
            fill_rgba=_color(data.get("fill_rgba"), (1.0, 1.0, 1.0, 1.0)),
            outline_rgba=_color(data.get("outline_rgba"), (0.0, 0.0, 0.0, 0.0)),
            outline_width_px=float(data.get("outline_width_px", 0.0)),
            shadow_rgba=_color(data.get("shadow_rgba"), (0.0, 0.0, 0.0, 0.0)),
            shadow_offset_x_px=float(data.get("shadow_offset_x_px", 0.0)),
            shadow_offset_y_px=float(data.get("shadow_offset_y_px", 0.0)),
            shadow_blur_px=float(data.get("shadow_blur_px", 0.0)),
            background_rgba=_color(data.get("background_rgba"), (0.0, 0.0, 0.0, 0.0)),
            background_padding_x_px=float(data.get("background_padding_x_px", 0.0)),
            background_padding_y_px=float(data.get("background_padding_y_px", 0.0)),
            background_radius_px=float(data.get("background_radius_px", 0.0)),
            line_spacing_multiplier=float(data.get("line_spacing_multiplier", 1.0)),
            maximum_width_percent=float(data.get("maximum_width_percent", 80.0)),
            letter_spacing_px=float(data.get("letter_spacing_px", 0.0)),
            text_case=str(data.get("text_case", "normal")),
            fill_gradient_enabled=bool(data.get("fill_gradient_enabled", False)),
            fill_gradient_rgba=_color(
                data.get("fill_gradient_rgba"),
                _color(data.get("fill_rgba"), (1.0, 1.0, 1.0, 1.0)),
            ),
            fill_gradient_angle_degrees=float(
                data.get("fill_gradient_angle_degrees", 0.0)
            ),
            secondary_outline_rgba=_color(
                data.get("secondary_outline_rgba"), (0.0, 0.0, 0.0, 0.0)
            ),
            secondary_outline_width_px=float(
                data.get("secondary_outline_width_px", 0.0)
            ),
            extrusion_rgba=_color(
                data.get("extrusion_rgba"), (0.0, 0.0, 0.0, 0.0)
            ),
            extrusion_depth_px=float(data.get("extrusion_depth_px", 0.0)),
            extrusion_angle_degrees=float(
                data.get("extrusion_angle_degrees", 45.0)
            ),
            glow_rgba=_color(data.get("glow_rgba"), (0.0, 0.0, 0.0, 0.0)),
            glow_radius_px=float(data.get("glow_radius_px", 0.0)),
            decoration_line_enabled=bool(
                data.get("decoration_line_enabled", False)
            ),
            decoration_line_position=str(
                data.get("decoration_line_position", "bottom")
            ),
            decoration_line_rgba=_color(
                data.get("decoration_line_rgba"), (1.0, 1.0, 1.0, 1.0)
            ),
            decoration_line_width_px=float(
                data.get("decoration_line_width_px", 4.0)
            ),
            decoration_line_length_percent=float(
                data.get("decoration_line_length_percent", 100.0)
            ),
            decoration_line_offset_px=float(
                data.get("decoration_line_offset_px", 12.0)
            ),
        )
        style.clamp()
        return style


@dataclass(slots=True)
class TitleClip:
    id: str
    text: str = "Titre"
    timeline_start_us: int = 0
    duration_us: int = 5_000_000
    track: int = 1
    style: TitleStyle = field(default_factory=TitleStyle)
    position_x: float = 0.0
    position_y: float = 0.0
    scale_percent: float = 100.0
    scale_x_percent: float = 100.0
    scale_y_percent: float = 100.0
    rotation_degrees: float = 0.0
    opacity_percent: float = 100.0
    crop_left_percent: float = 0.0
    crop_right_percent: float = 0.0
    directional_blur_px: float = 0.0
    directional_blur_angle_degrees: float = 0.0
    property_keyframes: dict[str, list[PropertyKeyframe]] = field(default_factory=dict)
    animation: TitleAnimationComposition = field(
        default_factory=TitleAnimationComposition
    )
    # V0.12.2 : titre posé derrière la personne détourée (le sujet passe devant).
    behind_subject: bool = False
    # Runtime-only values used when live preview renders a slice beginning in
    # the middle of a title. They are intentionally absent from project JSON.
    _animation_preview_offset_frames: int = field(default=0, repr=False)
    _animation_preview_source_frames: int = field(default=0, repr=False)
    # Runtime-only (V0.4.8.4): word-by-word subtitle state rendered by
    # services.subtitle_word_render.  Never serialised.
    _subtitle_render: Any = field(default=None, repr=False)

    @property
    def timeline_end_us(self) -> int:
        return self.timeline_start_us + self.duration_us

    def keyframes_for(self, property_name: str) -> list[PropertyKeyframe]:
        return self.property_keyframes.get(property_name, [])

    def has_property_animation(self, property_name: str) -> bool:
        return bool(self.keyframes_for(property_name))

    @property
    def keyframe_times(self) -> list[int]:
        return sorted(
            {
                keyframe.time_us
                for keyframes in self.property_keyframes.values()
                for keyframe in keyframes
            }
        )

    def property_changes_over_time(self, property_name: str) -> bool:
        values = self.keyframes_for(property_name)
        if len(values) < 2:
            return False
        first = float(values[0].value)
        return any(abs(float(item.value) - first) > 0.000001 for item in values[1:])

    def property_value_at(self, property_name: str, timeline_position_us: int) -> float:
        if property_name not in TITLE_ANIMATABLE_PROPERTIES:
            raise ValueError(f"Unsupported animated title property: {property_name}")
        return property_value_at(
            self.keyframes_for(property_name),
            int(timeline_position_us) - self.timeline_start_us,
            fallback=float(getattr(self, property_name)),
        )

    def animation_plan(
        self, fps_numerator: int, fps_denominator: int = 1
    ) -> TitleAnimationPlan:
        total_frames = self._animation_preview_source_frames or duration_us_to_frames(
            self.duration_us, fps_numerator, fps_denominator
        )
        return plan_title_animations(self.animation, total_frames)

    def animation_frame_at(
        self,
        timeline_position_us: int,
        fps_numerator: int,
        fps_denominator: int = 1,
    ) -> int:
        local_us = max(0, int(timeline_position_us) - self.timeline_start_us)
        frame = self._animation_preview_offset_frames + time_us_to_frame_index(
            local_us, fps_numerator, fps_denominator
        )
        total = self.animation_plan(fps_numerator, fps_denominator).total_frames
        return max(0, min(max(0, total - 1), frame))

    def clamp(self) -> None:
        self.text = str(self.text)
        self.timeline_start_us = max(0, int(self.timeline_start_us))
        self.duration_us = max(40_000, int(self.duration_us))
        self.track = int(self.track)
        self.position_x = float(self.position_x)
        self.position_y = float(self.position_y)
        self.scale_percent = max(
            1.0, min(TITLE_SCALE_MAX_PERCENT, float(self.scale_percent))
        )
        self.scale_x_percent = max(
            1.0, min(TITLE_SCALE_MAX_PERCENT, float(self.scale_x_percent))
        )
        self.scale_y_percent = max(
            1.0, min(TITLE_SCALE_MAX_PERCENT, float(self.scale_y_percent))
        )
        self.rotation_degrees = max(-180.0, min(180.0, float(self.rotation_degrees)))
        self.opacity_percent = max(0.0, min(100.0, float(self.opacity_percent)))
        self.crop_left_percent = max(0.0, min(99.0, float(self.crop_left_percent)))
        self.crop_right_percent = max(
            0.0,
            min(99.0 - self.crop_left_percent, float(self.crop_right_percent)),
        )
        self.directional_blur_px = max(
            0.0, min(128.0, float(self.directional_blur_px))
        )
        self.directional_blur_angle_degrees = max(
            -180.0, min(180.0, float(self.directional_blur_angle_degrees))
        )
        self.style.clamp()
        self.animation.clamp()
        self._animation_preview_offset_frames = max(
            0, int(self._animation_preview_offset_frames)
        )
        self._animation_preview_source_frames = max(
            0, int(self._animation_preview_source_frames)
        )
        normalized: dict[str, list[PropertyKeyframe]] = {}
        for name, keyframes in self.property_keyframes.items():
            if name not in TITLE_ANIMATABLE_PROPERTIES:
                continue
            values = normalized_property_keyframes(
                name,
                keyframes,
                self.duration_us,
                limits=TITLE_ANIMATABLE_LIMITS,
            )
            if values:
                normalized[name] = values
        self.property_keyframes = normalized

    def sliced_property_keyframes(
        self, start_us: int, end_us: int
    ) -> dict[str, list[PropertyKeyframe]]:
        result: dict[str, list[PropertyKeyframe]] = {}
        for name, keyframes in self.property_keyframes.items():
            values = slice_property_keyframes(
                name,
                keyframes,
                start_us,
                end_us,
                fallback=float(getattr(self, name)),
                limits=TITLE_ANIMATABLE_LIMITS,
            )
            if values:
                result[name] = values
        return result

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "text": self.text,
            "timeline_start_us": self.timeline_start_us,
            "duration_us": self.duration_us,
            "track": self.track,
            "style": self.style.to_dict(),
            "position_x": self.position_x,
            "position_y": self.position_y,
            "scale_percent": self.scale_percent,
            "scale_x_percent": self.scale_x_percent,
            "scale_y_percent": self.scale_y_percent,
            "rotation_degrees": self.rotation_degrees,
            "opacity_percent": self.opacity_percent,
            "crop_left_percent": self.crop_left_percent,
            "crop_right_percent": self.crop_right_percent,
            "directional_blur_px": self.directional_blur_px,
            "directional_blur_angle_degrees": self.directional_blur_angle_degrees,
            "property_keyframes": {
                name: [item.to_dict() for item in keyframes]
                for name, keyframes in self.property_keyframes.items()
            },
            "animation": self.animation.to_dict(),
            **({"behind_subject": True} if self.behind_subject else {}),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TitleClip:
        raw_keyframes = data.get("property_keyframes", {})
        keyframes: dict[str, list[PropertyKeyframe]] = {}
        if isinstance(raw_keyframes, dict):
            for name, values in raw_keyframes.items():
                if name not in TITLE_ANIMATABLE_PROPERTIES or not isinstance(values, list):
                    continue
                keyframes[name] = [
                    PropertyKeyframe.from_dict(
                        item,
                        name,
                        limits=TITLE_ANIMATABLE_LIMITS,
                    )
                    for item in values
                    if isinstance(item, dict)
                ]
        style_data = data.get("style", {})
        title = cls(
            id=str(data.get("id", "")),
            text=str(data.get("text", "")),
            timeline_start_us=int(data.get("timeline_start_us", 0)),
            duration_us=int(data.get("duration_us", 5_000_000)),
            track=int(data.get("track", 1)),
            style=TitleStyle.from_dict(style_data if isinstance(style_data, dict) else {}),
            position_x=float(data.get("position_x", 0.0)),
            position_y=float(data.get("position_y", 0.0)),
            scale_percent=float(data.get("scale_percent", 100.0)),
            scale_x_percent=float(data.get("scale_x_percent", 100.0)),
            scale_y_percent=float(data.get("scale_y_percent", 100.0)),
            rotation_degrees=float(data.get("rotation_degrees", 0.0)),
            opacity_percent=float(data.get("opacity_percent", 100.0)),
            crop_left_percent=float(data.get("crop_left_percent", 0.0)),
            crop_right_percent=float(data.get("crop_right_percent", 0.0)),
            directional_blur_px=float(data.get("directional_blur_px", 0.0)),
            directional_blur_angle_degrees=float(
                data.get("directional_blur_angle_degrees", 0.0)
            ),
            property_keyframes=keyframes,
            animation=TitleAnimationComposition.from_dict(data.get("animation", {})),
            behind_subject=bool(data.get("behind_subject", False)),
        )
        title.clamp()
        return title
