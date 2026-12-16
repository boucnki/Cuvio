from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from cuvio.core.audio import clamp_volume_db
from cuvio.core.clip_effects import ClipEffect, effect_id_of, is_effect_property
from cuvio.core.color import COLOR_PROPERTY_NAMES, clamp_color_value
from cuvio.core.keyframes import (
    ANIMATABLE_PROPERTY_LIMITS,
    PropertyKeyframe,
    TransformKeyframe,
    normalized_property_keyframes,
    property_value_at,
    slice_property_keyframes,
)
from cuvio.core.transform_geometry import CROP_RATIOS, normalized_crop


# The manual inspector remains limited to 400 %. AI silence acceleration uses
# the same persisted/rendered clip model and needs room for the ×6 preset.
MAX_RENDER_SPEED_PERCENT = 800.0


@dataclass(slots=True)
class TimelineClip:
    id: str
    media_id: str
    timeline_start_us: int
    source_in_us: int
    source_out_us: int
    track: int = 0
    volume_db: float = 0.0
    muted: bool = False
    speed_percent: float = 100.0
    preserve_pitch: bool = True
    is_freeze_frame: bool = False
    freeze_source_us: int = 0
    freeze_duration_us: int = 0
    position_x: float = 0.0
    position_y: float = 0.0
    scale_percent: float = 100.0
    rotation_degrees: float = 0.0
    opacity_percent: float = 100.0
    color_correction_enabled: bool = True
    lut_path: str = ""
    lut_name: str = ""
    lut_enabled: bool = True
    lut_intensity_percent: float = 100.0
    exposure_ev: float = 0.0
    contrast_percent: float = 0.0
    highlights_percent: float = 0.0
    shadows_percent: float = 0.0
    whites_percent: float = 0.0
    blacks_percent: float = 0.0
    saturation_percent: float = 100.0
    vibrance_percent: float = 0.0
    temperature_percent: float = 0.0
    tint_percent: float = 0.0
    fade_percent: float = 0.0
    crop_left_percent: float = 0.0
    crop_right_percent: float = 0.0
    crop_top_percent: float = 0.0
    crop_bottom_percent: float = 0.0
    crop_ratio: str = "free"
    flip_horizontal: bool = False
    flip_vertical: bool = False
    video_fade_in_us: int = 0
    video_fade_out_us: int = 0
    audio_fade_in_us: int = 0
    audio_fade_out_us: int = 0
    # Ephemeral render offsets used only by a sliced live-preview project.
    # They are intentionally omitted from project serialization.
    preview_video_fade_in_total_us: int = 0
    preview_video_fade_in_elapsed_us: int = 0
    preview_audio_fade_in_total_us: int = 0
    preview_audio_fade_in_elapsed_us: int = 0
    voice_enhancement_enabled: bool = False
    auto_reframe: bool = False
    # V0.7.0 stabilisation: mode ("" = off, "douce", "forte"), the key of
    # the motion analysis in the cache and the fixed automatic zoom.
    stabilize_mode: str = ""
    stabilize_key: str = ""
    stabilize_zoom: float = 1.0
    # V0.8.0 face blur: analysis key in the cache, blurred face tracks, style.
    face_blur_key: str = ""
    face_blur_tracks: tuple[int, ...] = ()
    face_blur_style: str = "flou"
    property_keyframes: dict[str, list[PropertyKeyframe]] = field(
        default_factory=dict
    )
    # V0.9.1 : courbes complètes en temps de la source (µs dans le fichier),
    # conservées quand un rognage masque des images-clés. Voir
    # ``cuvio.core.keyframe_anchor``.
    keyframe_reserve: dict[str, list[PropertyKeyframe]] = field(
        default_factory=dict
    )
    # V0.10.0 : pile d'effets (dans l'ordre d'application).
    effects: list[ClipEffect] = field(default_factory=list)
    # V0.10.7 : calque. Mode de fusion avec les pistes du dessous, bordure
    # (en % du plus petit côté du clip) et coins arrondis (en % du rayon
    # maximal, la moitié du plus petit côté).
    blend_mode: str = "normal"
    border_percent: float = 0.0
    border_color: str = "#ffffff"
    corner_radius_percent: float = 0.0
    # V0.10.7.1 : clip du dessus qui laisse entendre la piste du dessous
    # (sinon, comme avant, son son remplace celui de V1 pendant sa durée).
    keep_lower_audio: bool = False
    # V0.13.3 : effets combinés posés sur ce clip (noms affichés dans
    # « Effets du clip » : leurs zooms et mouvements ne sont pas des effets
    # de la pile).
    applied_recipes: list[str] = field(default_factory=list)
    # V0.13.5 : « Voix propre » (vide : chaîne historique) et musique baissée
    # sous la voix par des images-clés de volume ; volume perçu mesuré.
    voice_settings: dict = field(default_factory=dict)
    ducked_under_voice: bool = False
    loudness_lufs: float | None = None
    # V0.10.8 : masques (core.layers.ClipMask), dans l'ordre d'application.
    masks: list = field(default_factory=list)
    # V0.10.9 : fond vert (incrustation). Couleur clé, tolérance, douceur
    # des bords et suppression du reflet vert, de 0 à 100.
    chroma_enabled: bool = False
    chroma_color: str = "#00b140"
    chroma_tolerance: float = 35.0
    chroma_softness: float = 20.0
    chroma_spill: float = 50.0
    # V0.12.0 : détourage de personne. Mode du fond ("" = pas de détourage,
    # "flou", "couleur", "transparent"), clé des masques dans le cache, force
    # du flou, couleur du fond et douceur des bords (de 0 à 100).
    subject_mode: str = ""
    subject_key: str = ""
    subject_blur: float = 50.0
    subject_color: str = "#101418"
    subject_softness: float = 25.0
    # V0.10.10 : clip son détaché d'un clip vidéo (coupes J / L).
    linked_video_id: str = ""
    # V0.19.0 : angle de la séquence multicam (index dans Timeline.multicam), −1 sinon.
    multicam_angle: int = -1

    def effect(self, effect_id: str) -> ClipEffect | None:
        return next((item for item in self.effects if item.id == str(effect_id)), None)

    def static_property_value(self, property_name: str) -> float:
        """Valeur hors animation d'une propriété (intensité pour un effet)."""

        if is_effect_property(property_name):
            effect = self.effect(effect_id_of(property_name))
            return float(effect.amount) if effect is not None else 0.0
        return float(getattr(self, property_name))

    @property
    def source_duration_us(self) -> int:
        return max(0, self.source_out_us - self.source_in_us)

    @property
    def duration_us(self) -> int:
        if self.is_freeze_frame:
            return max(0, int(self.freeze_duration_us))
        speed = max(
            25.0,
            min(MAX_RENDER_SPEED_PERCENT, float(self.speed_percent)),
        ) / 100.0
        return max(0, round(self.source_duration_us / speed))

    def timeline_to_source_offset_us(self, timeline_offset_us: int) -> int:
        if self.is_freeze_frame:
            return 0
        return round(max(0, int(timeline_offset_us)) * self.speed_percent / 100.0)

    def source_to_timeline_offset_us(self, source_offset_us: int) -> int:
        if self.is_freeze_frame:
            return 0
        return round(max(0, int(source_offset_us)) * 100.0 / max(25.0, self.speed_percent))

    @property
    def timeline_end_us(self) -> int:
        return self.timeline_start_us + self.duration_us

    def video_fade_gain_at(self, timeline_position_us: int) -> float:
        return self._fade_gain_at(
            timeline_position_us,
            self.video_fade_in_us,
            self.video_fade_out_us,
        )

    def audio_fade_gain_at(self, timeline_position_us: int) -> float:
        return self._fade_gain_at(
            timeline_position_us,
            self.audio_fade_in_us,
            self.audio_fade_out_us,
        )

    def clamp_fades(self) -> None:
        duration = self.duration_us
        self.video_fade_in_us = max(0, min(int(self.video_fade_in_us), duration))
        self.video_fade_out_us = max(0, min(int(self.video_fade_out_us), duration))
        self.audio_fade_in_us = max(0, min(int(self.audio_fade_in_us), duration))
        self.audio_fade_out_us = max(0, min(int(self.audio_fade_out_us), duration))

    def clamp_keyframes(self) -> None:
        normalized: dict[str, list[PropertyKeyframe]] = {}
        effect_ids = {item.id for item in self.effects}
        for property_name, keyframes in self.property_keyframes.items():
            if property_name not in ANIMATABLE_PROPERTY_LIMITS:
                continue
            if is_effect_property(property_name) and effect_id_of(property_name) not in effect_ids:
                continue
            values = normalized_property_keyframes(
                property_name,
                keyframes,
                self.duration_us,
            )
            if values:
                normalized[property_name] = values
        self.property_keyframes = normalized

    def clamp_visual_effects(self) -> None:
        (
            self.crop_left_percent,
            self.crop_right_percent,
            self.crop_top_percent,
            self.crop_bottom_percent,
        ) = normalized_crop(
            self.crop_left_percent,
            self.crop_right_percent,
            self.crop_top_percent,
            self.crop_bottom_percent,
        )
        if self.crop_ratio not in CROP_RATIOS:
            self.crop_ratio = "free"
        self.flip_horizontal = bool(self.flip_horizontal)
        self.flip_vertical = bool(self.flip_vertical)
        self.color_correction_enabled = bool(self.color_correction_enabled)
        self.lut_path = str(self.lut_path or "")
        self.lut_name = str(self.lut_name or "")
        self.lut_enabled = bool(self.lut_enabled)
        self.lut_intensity_percent = max(
            0.0,
            min(100.0, float(self.lut_intensity_percent)),
        )
        for property_name in COLOR_PROPERTY_NAMES:
            setattr(
                self,
                property_name,
                clamp_color_value(property_name, getattr(self, property_name)),
            )

    def keyframes_for(self, property_name: str) -> list[PropertyKeyframe]:
        return self.property_keyframes.get(property_name, [])

    def has_property_animation(self, property_name: str) -> bool:
        return bool(self.keyframes_for(property_name))

    def property_changes_over_time(self, property_name: str) -> bool:
        """Return whether a curve contains an actual value change.

        A global Cuvio point stores a value for every supported property.
        Constant curves are still useful for selecting and editing that point,
        but treating them as motion makes FFmpeg run costly per-frame filters
        for properties the user never changed.
        """

        keyframes = self.keyframes_for(property_name)
        if len(keyframes) < 2:
            return False
        first = float(keyframes[0].value)
        return any(abs(float(item.value) - first) > 0.000001 for item in keyframes[1:])

    def property_value_at(
        self,
        property_name: str,
        timeline_position_us: int,
    ) -> float:
        if property_name not in ANIMATABLE_PROPERTY_LIMITS:
            raise ValueError(f"Unsupported animated property: {property_name}")
        return property_value_at(
            self.keyframes_for(property_name),
            int(timeline_position_us) - self.timeline_start_us,
            fallback=self.static_property_value(property_name),
        )

    @property
    def keyframe_times(self) -> list[int]:
        # V0.9.1 : les images-clés voisines hors du clip ne sont pas des points
        # éditables (ni affichées, ni atteintes par « point suivant »).
        duration = self.duration_us
        return sorted(
            {
                keyframe.time_us
                for keyframes in self.property_keyframes.values()
                for keyframe in keyframes
                if 0 <= keyframe.time_us <= duration
            }
        )

    @property
    def transform_keyframes(self) -> list[TransformKeyframe]:
        """Compatibility view used by autozoom and legacy project readers."""

        names = ("position_x", "position_y", "scale_percent")
        times = sorted(
            {
                keyframe.time_us
                for name in names
                for keyframe in self.keyframes_for(name)
            }
        )
        values: list[TransformKeyframe] = []
        for time_us in times:
            interpolation = "smooth"
            for name in names:
                exact = next(
                    (
                        item
                        for item in self.keyframes_for(name)
                        if item.time_us == time_us
                    ),
                    None,
                )
                if exact is not None:
                    interpolation = exact.interpolation
                    break
            values.append(
                TransformKeyframe(
                    time_us=time_us,
                    position_x=property_value_at(
                        self.keyframes_for("position_x"),
                        time_us,
                        fallback=self.position_x,
                    ),
                    position_y=property_value_at(
                        self.keyframes_for("position_y"),
                        time_us,
                        fallback=self.position_y,
                    ),
                    scale_percent=property_value_at(
                        self.keyframes_for("scale_percent"),
                        time_us,
                        fallback=self.scale_percent,
                    ),
                    interpolation=interpolation,
                )
            )
        return values

    @transform_keyframes.setter
    def transform_keyframes(self, values: list[TransformKeyframe]) -> None:
        """Migrate the former grouped transform curve into three properties."""

        for name in ("position_x", "position_y", "scale_percent"):
            self.property_keyframes.pop(name, None)
        if not values:
            return
        attributes = {
            "position_x": "position_x",
            "position_y": "position_y",
            "scale_percent": "scale_percent",
        }
        for property_name, attribute in attributes.items():
            self.property_keyframes[property_name] = [
                PropertyKeyframe(
                    item.time_us,
                    float(getattr(item, attribute)),
                    item.interpolation,
                )
                for item in values
            ]
        self.clamp_keyframes()

    def sliced_property_keyframes(
        self,
        start_us: int,
        end_us: int,
    ) -> dict[str, list[PropertyKeyframe]]:
        result: dict[str, list[PropertyKeyframe]] = {}
        for property_name, keyframes in self.property_keyframes.items():
            sliced = slice_property_keyframes(
                property_name,
                keyframes,
                start_us,
                end_us,
                fallback=self.static_property_value(property_name),
            )
            if sliced:
                result[property_name] = sliced
        return result

    def transform_at(
        self, timeline_position_us: int
    ) -> tuple[float, float, float]:
        return (
            self.property_value_at("position_x", timeline_position_us),
            self.property_value_at("position_y", timeline_position_us),
            self.property_value_at("scale_percent", timeline_position_us),
        )

    def _fade_gain_at(
        self,
        timeline_position_us: int,
        fade_in_us: int,
        fade_out_us: int,
    ) -> float:
        elapsed = int(timeline_position_us) - self.timeline_start_us
        if elapsed < 0 or elapsed >= self.duration_us:
            return 0.0
        gain = 1.0
        if fade_in_us > 0:
            gain = min(gain, elapsed / fade_in_us)
        remaining = self.duration_us - elapsed
        if fade_out_us > 0:
            gain = min(gain, remaining / fade_out_us)
        return max(0.0, min(1.0, gain))

    def clamp_layer(self) -> None:
        from cuvio.core.layers import BLEND_MODE_KEYS, normalized_color

        if self.blend_mode not in BLEND_MODE_KEYS:
            self.blend_mode = "normal"
        self.border_percent = max(0.0, min(20.0, float(self.border_percent)))
        self.corner_radius_percent = max(0.0, min(100.0, float(self.corner_radius_percent)))
        self.border_color = normalized_color(self.border_color)
        self.chroma_enabled = bool(self.chroma_enabled)
        self.chroma_color = normalized_color(self.chroma_color, "#00b140")
        for name in ("chroma_tolerance", "chroma_softness", "chroma_spill"):
            setattr(self, name, max(0.0, min(100.0, float(getattr(self, name)))))
        if self.subject_mode not in ("flou", "couleur", "transparent", "original"):
            self.subject_mode = ""
        self.subject_key = re.sub(r"[^0-9a-f]", "", str(self.subject_key or ""))[:64]
        self.subject_color = normalized_color(self.subject_color, "#101418")
        for name in ("subject_blur", "subject_softness"):
            setattr(self, name, max(0.0, min(100.0, float(getattr(self, name)))))

    @property
    def has_frame_style(self) -> bool:
        """Bordure ou coins arrondis à dessiner (V0.10.7)."""

        return (
            self.border_percent > 0.0001
            or self.corner_radius_percent > 0.0001
            or bool(self.masks)
        )

    def _layer_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {}
        if self.blend_mode != "normal":
            data["blend_mode"] = self.blend_mode
        if self.border_percent > 0:
            data["border_percent"] = round(float(self.border_percent), 4)
            data["border_color"] = self.border_color
        if self.corner_radius_percent > 0:
            data["corner_radius_percent"] = round(float(self.corner_radius_percent), 4)
        if self.keep_lower_audio:
            data["keep_lower_audio"] = True
        if self.applied_recipes:
            data["applied_recipes"] = list(self.applied_recipes)
        if self.voice_settings:
            data["voice_settings"] = dict(self.voice_settings)
        if self.ducked_under_voice:
            data["ducked_under_voice"] = True
        if self.loudness_lufs is not None:
            data["loudness_lufs"] = round(float(self.loudness_lufs), 2)
        if self.masks:
            data["masks"] = [mask.to_dict() for mask in self.masks]
        if self.linked_video_id:
            data["linked_video_id"] = self.linked_video_id
        if self.multicam_angle >= 0:
            data["multicam_angle"] = int(self.multicam_angle)
        if self.chroma_enabled:
            data.update(
                chroma_enabled=True, chroma_color=self.chroma_color,
                chroma_tolerance=round(float(self.chroma_tolerance), 3),
                chroma_softness=round(float(self.chroma_softness), 3),
                chroma_spill=round(float(self.chroma_spill), 3),
            )
        if self.subject_key or self.subject_mode:
            data.update(
                subject_mode=self.subject_mode, subject_key=self.subject_key,
                subject_blur=round(float(self.subject_blur), 3),
                subject_color=self.subject_color,
                subject_softness=round(float(self.subject_softness), 3),
            )
        return data

    def copy_layer_style_from(self, other: "TimelineClip") -> None:
        """Recopie effets et réglages de calque (coupe d'un clip, V0.10.7)."""

        from copy import deepcopy

        self.effects = deepcopy(other.effects)
        self.blend_mode = other.blend_mode
        self.border_percent = other.border_percent
        self.border_color = other.border_color
        self.corner_radius_percent = other.corner_radius_percent
        self.keep_lower_audio = other.keep_lower_audio
        self.applied_recipes = list(other.applied_recipes)
        self.voice_settings = dict(other.voice_settings)
        self.ducked_under_voice = other.ducked_under_voice
        self.loudness_lufs = other.loudness_lufs
        self.multicam_angle = other.multicam_angle
        self.masks = deepcopy(other.masks)
        for name in ("chroma_enabled", "chroma_color", "chroma_tolerance",
                     "chroma_softness", "chroma_spill", "subject_mode", "subject_key",
                     "subject_blur", "subject_color", "subject_softness"):
            setattr(self, name, getattr(other, name))

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "media_id": self.media_id,
            "timeline_start_us": self.timeline_start_us,
            "source_in_us": self.source_in_us,
            "source_out_us": self.source_out_us,
            "duration_us": self.duration_us,
            "track": self.track,
            "volume_db": self.volume_db,
            "muted": self.muted,
            "speed_percent": self.speed_percent,
            "preserve_pitch": self.preserve_pitch,
            "is_freeze_frame": self.is_freeze_frame,
            "freeze_source_us": self.freeze_source_us,
            "freeze_duration_us": self.freeze_duration_us,
            "position_x": self.position_x,
            "position_y": self.position_y,
            "scale_percent": self.scale_percent,
            "rotation_degrees": self.rotation_degrees,
            "opacity_percent": self.opacity_percent,
            "color_correction_enabled": self.color_correction_enabled,
            "lut_path": self.lut_path,
            "lut_name": self.lut_name,
            "lut_enabled": self.lut_enabled,
            "lut_intensity_percent": self.lut_intensity_percent,
            "exposure_ev": self.exposure_ev,
            "contrast_percent": self.contrast_percent,
            "highlights_percent": self.highlights_percent,
            "shadows_percent": self.shadows_percent,
            "whites_percent": self.whites_percent,
            "blacks_percent": self.blacks_percent,
            "saturation_percent": self.saturation_percent,
            "vibrance_percent": self.vibrance_percent,
            "temperature_percent": self.temperature_percent,
            "tint_percent": self.tint_percent,
            "fade_percent": self.fade_percent,
            "crop_left_percent": self.crop_left_percent,
            "crop_right_percent": self.crop_right_percent,
            "crop_top_percent": self.crop_top_percent,
            "crop_bottom_percent": self.crop_bottom_percent,
            "crop_ratio": self.crop_ratio,
            "flip_horizontal": self.flip_horizontal,
            "flip_vertical": self.flip_vertical,
            "video_fade_in_us": self.video_fade_in_us,
            "video_fade_out_us": self.video_fade_out_us,
            "audio_fade_in_us": self.audio_fade_in_us,
            "audio_fade_out_us": self.audio_fade_out_us,
            "voice_enhancement_enabled": self.voice_enhancement_enabled,
            "auto_reframe": self.auto_reframe,
            **(
                {
                    "stabilize_mode": self.stabilize_mode,
                    "stabilize_key": self.stabilize_key,
                    "stabilize_zoom": round(float(self.stabilize_zoom), 4),
                }
                if self.stabilize_mode
                else {}
            ),
            **(
                {
                    "face_blur_key": self.face_blur_key,
                    "face_blur_tracks": [int(item) for item in self.face_blur_tracks],
                    "face_blur_style": self.face_blur_style,
                }
                if self.face_blur_tracks
                else {}
            ),
            "property_keyframes": {
                property_name: [item.to_dict() for item in keyframes]
                for property_name, keyframes in self.property_keyframes.items()
            },
            **(
                {
                    "keyframe_reserve": {
                        name: [item.to_dict() for item in keyframes]
                        for name, keyframes in self.keyframe_reserve.items()
                    }
                }
                if self.keyframe_reserve
                else {}
            ),
            **(
                {"effects": [item.to_dict() for item in self.effects]}
                if self.effects
                else {}
            ),
            **self._layer_dict(),
            # Kept so V0.3 projects/tools can still understand transform motion.
            "transform_keyframes": [
                keyframe.to_dict() for keyframe in self.transform_keyframes
            ],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TimelineClip:
        property_keyframes: dict[str, list[PropertyKeyframe]] = {}
        raw_properties = data.get("property_keyframes", {})
        if isinstance(raw_properties, dict):
            for property_name, raw_keyframes in raw_properties.items():
                if (
                    property_name not in ANIMATABLE_PROPERTY_LIMITS
                    or not isinstance(raw_keyframes, list)
                ):
                    continue
                property_keyframes[property_name] = [
                    PropertyKeyframe.from_dict(item, property_name)
                    for item in raw_keyframes
                    if isinstance(item, dict)
                ]
        clip = cls(
            id=str(data["id"]),
            media_id=str(data["media_id"]),
            timeline_start_us=int(data["timeline_start_us"]),
            source_in_us=int(data["source_in_us"]),
            source_out_us=int(data["source_out_us"]),
            track=int(data.get("track", 0)),
            volume_db=clamp_volume_db(float(data.get("volume_db", 0.0))),
            muted=bool(data.get("muted", False)),
            speed_percent=max(
                25.0,
                min(MAX_RENDER_SPEED_PERCENT, float(data.get("speed_percent", 100.0))),
            ),
            preserve_pitch=bool(data.get("preserve_pitch", True)),
            is_freeze_frame=bool(data.get("is_freeze_frame", False)),
            freeze_source_us=max(0, int(data.get("freeze_source_us", data.get("source_in_us", 0)))),
            freeze_duration_us=max(0, int(data.get("freeze_duration_us", 0))),
            position_x=float(data.get("position_x", 0.0)),
            position_y=float(data.get("position_y", 0.0)),
            scale_percent=max(1.0, min(400.0, float(data.get("scale_percent", 100.0)))),
            rotation_degrees=max(-180.0, min(180.0, float(data.get("rotation_degrees", 0.0)))),
            opacity_percent=max(0.0, min(100.0, float(data.get("opacity_percent", 100.0)))),
            color_correction_enabled=bool(
                data.get("color_correction_enabled", True)
            ),
            lut_path=str(data.get("lut_path", "") or ""),
            lut_name=str(data.get("lut_name", "") or ""),
            lut_enabled=bool(data.get("lut_enabled", True)),
            lut_intensity_percent=max(
                0.0,
                min(100.0, float(data.get("lut_intensity_percent", 100.0))),
            ),
            exposure_ev=clamp_color_value(
                "exposure_ev", data.get("exposure_ev", 0.0)
            ),
            contrast_percent=clamp_color_value(
                "contrast_percent", data.get("contrast_percent", 0.0)
            ),
            highlights_percent=clamp_color_value(
                "highlights_percent", data.get("highlights_percent", 0.0)
            ),
            shadows_percent=clamp_color_value(
                "shadows_percent", data.get("shadows_percent", 0.0)
            ),
            whites_percent=clamp_color_value(
                "whites_percent", data.get("whites_percent", 0.0)
            ),
            blacks_percent=clamp_color_value(
                "blacks_percent", data.get("blacks_percent", 0.0)
            ),
            saturation_percent=clamp_color_value(
                "saturation_percent", data.get("saturation_percent", 100.0)
            ),
            vibrance_percent=clamp_color_value(
                "vibrance_percent", data.get("vibrance_percent", 0.0)
            ),
            temperature_percent=clamp_color_value(
                "temperature_percent", data.get("temperature_percent", 0.0)
            ),
            tint_percent=clamp_color_value(
                "tint_percent", data.get("tint_percent", 0.0)
            ),
            fade_percent=clamp_color_value(
                "fade_percent", data.get("fade_percent", 0.0)
            ),
            crop_left_percent=float(data.get("crop_left_percent", 0.0)),
            crop_right_percent=float(data.get("crop_right_percent", 0.0)),
            crop_top_percent=float(data.get("crop_top_percent", 0.0)),
            crop_bottom_percent=float(data.get("crop_bottom_percent", 0.0)),
            crop_ratio=str(data.get("crop_ratio", "free")),
            flip_horizontal=bool(data.get("flip_horizontal", False)),
            flip_vertical=bool(data.get("flip_vertical", False)),
            video_fade_in_us=max(0, int(data.get("video_fade_in_us", 0))),
            video_fade_out_us=max(0, int(data.get("video_fade_out_us", 0))),
            audio_fade_in_us=max(0, int(data.get("audio_fade_in_us", 0))),
            audio_fade_out_us=max(0, int(data.get("audio_fade_out_us", 0))),
            voice_enhancement_enabled=bool(
                data.get("voice_enhancement_enabled", False)
            ),
            auto_reframe=bool(data.get("auto_reframe", False)),
            stabilize_mode=(
                str(data.get("stabilize_mode", ""))
                if str(data.get("stabilize_mode", "")) in ("douce", "forte", "maximale")
                else ""
            ),
            stabilize_key=re.sub(r"[^0-9a-f]", "", str(data.get("stabilize_key", "")))[:64],
            stabilize_zoom=max(1.0, min(2.0, float(data.get("stabilize_zoom", 1.0) or 1.0))),
            face_blur_key=re.sub(r"[^0-9a-f]", "", str(data.get("face_blur_key", "")))[:64],
            face_blur_tracks=tuple(
                sorted({int(item) for item in data.get("face_blur_tracks", []) or []
                        if str(item).lstrip("-").isdigit() and int(item) > 0})
            ),
            face_blur_style=(
                str(data.get("face_blur_style", "flou"))
                if str(data.get("face_blur_style", "flou")) in ("flou", "flou_fort")
                else "flou"
            ),
            property_keyframes=property_keyframes,
        )
        raw_reserve = data.get("keyframe_reserve", {})
        if isinstance(raw_reserve, dict):
            for property_name, raw_keyframes in raw_reserve.items():
                if property_name in ANIMATABLE_PROPERTY_LIMITS and isinstance(raw_keyframes, list):
                    values = [
                        PropertyKeyframe.from_dict(item, property_name)
                        for item in raw_keyframes
                        if isinstance(item, dict)
                    ]
                    if values:
                        clip.keyframe_reserve[property_name] = sorted(
                            values, key=lambda item: item.time_us
                        )
        legacy_transform = [
            TransformKeyframe.from_dict(item)
            for item in data.get("transform_keyframes", [])
            if isinstance(item, dict)
        ]
        if legacy_transform and not any(
            clip.keyframes_for(name)
            for name in ("position_x", "position_y", "scale_percent")
        ):
            clip.transform_keyframes = legacy_transform
        for raw_effect in data.get("effects", []) or []:
            if isinstance(raw_effect, dict):
                effect = ClipEffect.from_dict(raw_effect)
                if effect is not None and clip.effect(effect.id) is None:
                    clip.effects.append(effect)
        clip.blend_mode = str(data.get("blend_mode", "normal") or "normal")
        clip.border_percent = _float(data.get("border_percent"), 0.0)
        clip.border_color = str(data.get("border_color", "#ffffff") or "#ffffff")
        clip.corner_radius_percent = _float(data.get("corner_radius_percent"), 0.0)
        clip.keep_lower_audio = bool(data.get("keep_lower_audio", False))
        clip.applied_recipes = [
            str(item) for item in (data.get("applied_recipes") or []) if str(item).strip()
        ][:20]
        raw_voice = data.get("voice_settings")
        if isinstance(raw_voice, dict) and raw_voice:
            from cuvio.core.audio_enhancement import normalized_voice_settings

            clip.voice_settings = normalized_voice_settings(raw_voice)
        clip.ducked_under_voice = bool(data.get("ducked_under_voice", False))
        loudness = data.get("loudness_lufs")
        clip.loudness_lufs = None if loudness is None else _float(loudness, 0.0)
        from cuvio.core.layers import MAX_MASKS, ClipMask

        clip.masks = [
            mask for mask in (
                ClipMask.from_dict(item) for item in (data.get("masks") or [])
                if isinstance(item, dict)
            ) if mask is not None
        ][:MAX_MASKS]
        clip.linked_video_id = str(data.get("linked_video_id", "") or "")
        try:
            clip.multicam_angle = int(data.get("multicam_angle", -1))
        except (TypeError, ValueError):
            clip.multicam_angle = -1
        clip.chroma_enabled = bool(data.get("chroma_enabled", False))
        clip.chroma_color = str(data.get("chroma_color", "#00b140") or "#00b140")
        clip.chroma_tolerance = _float(data.get("chroma_tolerance"), 35.0)
        clip.chroma_softness = _float(data.get("chroma_softness"), 20.0)
        clip.chroma_spill = _float(data.get("chroma_spill"), 50.0)
        clip.subject_mode = str(data.get("subject_mode", "") or "")
        clip.subject_key = str(data.get("subject_key", "") or "")
        clip.subject_blur = _float(data.get("subject_blur"), 50.0)
        clip.subject_color = str(data.get("subject_color", "#101418") or "#101418")
        clip.subject_softness = _float(data.get("subject_softness"), 25.0)
        clip.clamp_layer()
        clip.clamp_fades()
        clip.clamp_visual_effects()
        clip.clamp_keyframes()
        return clip


def _float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default
