from __future__ import annotations

from collections.abc import Iterable
from copy import deepcopy
from uuid import uuid4

from cuvio.core.audio import MAX_VOLUME_DB, MIN_VOLUME_DB, clamp_volume_db
from cuvio.core.exceptions import TimelineError
from cuvio.core.keyframe_anchor import apply_source_curves, source_curves
from cuvio.core.clip_effects import EFFECT_CATALOG, ClipEffect, clamp_amount
from cuvio.core.keyframes import (
    ANIMATABLE_PROPERTY_LIMITS,
    INTERPOLATION_MODES,
    PropertyKeyframe,
    TransformKeyframe,
    normalized_keyframes,
    normalized_property_keyframes,
    slice_property_keyframes,
)
from cuvio.core.models import (
    MediaAsset,
    Project,
    Timeline,
    TimelineClip,
    TimelineTransition,
    TITLE_SCALE_MAX_PERCENT,
    TitleClip,
    TitleStyle,
    TitleAnimationSlot,
)
from cuvio.core.models.clip import MAX_RENDER_SPEED_PERCENT
from cuvio.core.models.media import DEFAULT_IMAGE_DURATION_US
from cuvio.core.models.timeline import (
    AUDIO_TRACK_FIRST,
    MAX_AUDIO_TRACKS,
    MAX_VIDEO_TRACKS,
    video_track_id,
    video_track_number,
)
from cuvio.core.transform_geometry import CROP_RATIOS, normalized_crop
from cuvio.core.models.transition import (
    MIN_TRANSITION_DURATION_US,
    TRANSITION_KINDS,
    default_transition_alignment,
)
from cuvio.core.transitions import (
    choose_nonrepeating_alignment,
    normalized_transition_duration,
    transition_capacity_us,
)
from cuvio.core.transition_package import transition_package
from cuvio.core.title_animation_catalog import title_animation_definition


class TimelineEngine:
    """Owns every mutation of the non-overlapping per-track timeline."""

    MIN_CLIP_DURATION_US = 40_000

    def __init__(
        self,
        timeline: Timeline | None = None,
        *,
        transition_tolerance_us: int = 0,
    ) -> None:
        self.timeline = timeline if timeline is not None else Timeline()
        self.transition_tolerance_us = max(0, int(transition_tolerance_us))

    def set_timeline(
        self,
        timeline: Timeline,
        *,
        transition_tolerance_us: int | None = None,
    ) -> None:
        self.timeline = timeline
        if transition_tolerance_us is not None:
            self.transition_tolerance_us = max(0, int(transition_tolerance_us))
        self.sort()
        self.validate()

    def insert_media(
        self,
        media: MediaAsset,
        timeline_start_us: int | None = None,
        ripple_on_collision: bool = False,
        track: int = 0,
        clip_duration_us: int | None = None,
    ) -> TimelineClip:
        if media.duration_us < self.MIN_CLIP_DURATION_US:
            raise TimelineError(
                "Ce média est trop court pour être ajouté à la timeline."
            )
        target_track = self._normalized_track(track)
        self._ensure_tracks_unlocked({target_track})
        track_end = max(
            (
                item.timeline_end_us
                for item in self.timeline.clips
                if item.track == target_track
            ),
            default=0,
        )
        start = (
            track_end
            if timeline_start_us is None
            else max(0, int(timeline_start_us))
        )
        source_out_us = (
            min(DEFAULT_IMAGE_DURATION_US, media.duration_us)
            if media.is_image
            else media.duration_us
        )
        if clip_duration_us is not None:
            source_out_us = max(
                self.MIN_CLIP_DURATION_US,
                min(int(clip_duration_us), int(media.duration_us)),
            )
        clip = TimelineClip(
            id=str(uuid4()),
            media_id=media.id,
            timeline_start_us=start,
            source_in_us=0,
            source_out_us=source_out_us,
            track=target_track,
        )
        if self._collisions_for(clip):
            if not ripple_on_collision:
                raise TimelineError(
                    "Le clip chevauche un autre segment. Déplacez-le dans un espace libre."
                )
            if any(
                other.timeline_start_us < start < other.timeline_end_us
                for other in self.timeline.clips
                if other.track == target_track
            ):
                # V0.15.1 : lâché au milieu d'un clip vidéo, le média se pose
                # par-dessus (première piste libre au-dessus), comme on s'y attend.
                above = self._free_track_above(target_track, start, start + clip.duration_us)
                if above is None:
                    raise TimelineError("Déposez le média entre deux clips pour l’insérer.")
                self._ensure_tracks_unlocked({above})
                clip.track = above
                self.timeline.clips.append(clip)
                self.sort()
                self.validate()
                return clip
            for other in self.timeline.clips:
                if other.track == target_track and other.timeline_start_us >= start:
                    other.timeline_start_us += clip.duration_us
        self.timeline.clips.append(clip)
        self.sort()
        self.validate()
        return clip

    def _free_track_above(self, track: int, start_us: int, end_us: int) -> int | None:
        """Première piste vidéo au-dessus de ``track`` libre sur [début, fin]
        (créée si besoin), ou None pour une piste son."""

        if not self.timeline.is_video_track(track):
            return None
        ids = list(self.timeline.video_track_ids)
        for candidate in ids[ids.index(track) + 1:] if track in ids else []:
            if self.timeline.track_state(candidate).locked:
                continue
            busy = any(
                item.track == candidate and item.timeline_start_us < end_us
                and start_us < item.timeline_end_us
                for item in [*self.timeline.clips, *self.timeline.title_clips]
            )
            if not busy:
                return candidate
        if self.timeline.video_track_count >= MAX_VIDEO_TRACKS:
            return None
        return self.add_video_track()

    def insert_title(
        self,
        text: str = "Titre",
        timeline_start_us: int = 0,
        duration_us: int = 5_000_000,
        track: int | None = None,
        style: TitleStyle | None = None,
    ) -> TitleClip:
        """Insert a native title on a dedicated graphic video track."""
        if track is None:
            start = max(0, int(timeline_start_us))
            end = start + max(self.MIN_CLIP_DURATION_US, int(duration_us))

            def available(candidate: int) -> bool:
                return not any(
                    title.track == candidate
                    and start < title.timeline_end_us
                    and title.timeline_start_us < end
                    for title in self.timeline.title_clips
                )

            graphic_tracks = [
                item for item in reversed(self.timeline.video_track_ids)
                if self.timeline.track_state(item).graphic and available(item)
            ]
            empty_tracks = [
                item for item in reversed(self.timeline.video_track_ids)
                if not any(clip.track == item for clip in self.timeline.clips)
                and not any(title.track == item for title in self.timeline.title_clips)
            ]
            if graphic_tracks:
                target_track = graphic_tracks[0]
            elif empty_tracks:
                target_track = empty_tracks[0]
            else:
                target_track = self.add_video_track()
        else:
            target_track = self._normalized_track(track)
        if not self.timeline.is_video_track(target_track):
            raise TimelineError("Un titre doit être placé sur une piste vidéo graphique.")
        self._ensure_tracks_unlocked({target_track})
        title = TitleClip(
            id=str(uuid4()),
            text=str(text),
            timeline_start_us=max(0, int(timeline_start_us)),
            duration_us=max(self.MIN_CLIP_DURATION_US, int(duration_us)),
            track=target_track,
            style=deepcopy(style) if style is not None else TitleStyle(),
        )
        title.clamp()
        if self._title_collisions_for(title):
            raise TimelineError("Le titre chevauche un autre titre sur cette piste.")
        self.timeline.track_state(target_track).graphic = True
        self.timeline.title_clips.append(title)
        self.sort()
        self.validate()
        return title

    def remove_title(self, title_id: str) -> TitleClip:
        index = self.timeline.title_clip_index(title_id)
        if index < 0:
            raise TimelineError("Ce titre n’existe plus.")
        title = self.timeline.title_clips[index]
        self._ensure_tracks_unlocked({title.track})
        return self.timeline.title_clips.pop(index)

    def move_title(
        self,
        title_id: str,
        timeline_start_us: int,
        track: int | None = None,
    ) -> TitleClip:
        index = self.timeline.title_clip_index(title_id)
        if index < 0:
            raise TimelineError("Ce titre n’existe plus.")
        title = self.timeline.title_clips[index]
        target_track = title.track if track is None else self._normalized_track(track)
        if not self.timeline.is_video_track(target_track):
            raise TimelineError("Un titre doit rester sur une piste vidéo graphique.")
        self._ensure_tracks_unlocked({title.track, target_track})
        old = (title.timeline_start_us, title.track)
        title.timeline_start_us = max(0, int(timeline_start_us))
        title.track = target_track
        if self._title_collisions_for(title):
            title.timeline_start_us, title.track = old
            raise TimelineError("Le titre chevauche un autre titre sur cette piste.")
        self.timeline.track_state(target_track).graphic = True
        self.sort()
        self.validate()
        return title

    def set_title_duration(self, title_id: str, duration_us: int) -> TitleClip:
        index = self.timeline.title_clip_index(title_id)
        if index < 0:
            raise TimelineError("Ce titre n’existe plus.")
        title = self.timeline.title_clips[index]
        self._ensure_tracks_unlocked({title.track})
        previous = title.duration_us
        title.duration_us = max(self.MIN_CLIP_DURATION_US, int(duration_us))
        title.clamp()
        if self._title_collisions_for(title):
            title.duration_us = previous
            raise TimelineError("La nouvelle durée chevauche un autre titre.")
        self.validate()
        return title

    def set_title_properties(
        self, title_id: str, values: dict[str, object]
    ) -> TitleClip:
        index = self.timeline.title_clip_index(title_id)
        if index < 0:
            raise TimelineError("Ce titre n’existe plus.")
        title = self.timeline.title_clips[index]
        self._ensure_tracks_unlocked({title.track})
        previous = TitleClip.from_dict(title.to_dict())
        try:
            for name in (
                "text", "position_x", "position_y", "scale_percent",
                "scale_x_percent", "scale_y_percent", "rotation_degrees",
                "opacity_percent", "crop_left_percent", "crop_right_percent",
                "directional_blur_px", "directional_blur_angle_degrees",
            ):
                if name in values:
                    setattr(title, name, values[name])
            if "duration_us" in values:
                title.duration_us = int(values["duration_us"])
            if "behind_subject" in values:
                title.behind_subject = bool(values["behind_subject"])
            style_values = values.get("style")
            if isinstance(style_values, dict):
                for name in (
                    "font_family", "font_size_px", "font_weight", "italic",
                    "alignment", "fill_rgba", "line_spacing_multiplier",
                    "maximum_width_percent", "outline_rgba", "outline_width_px",
                    "shadow_rgba", "shadow_offset_x_px", "shadow_offset_y_px",
                    "shadow_blur_px", "background_rgba",
                    "background_padding_x_px", "background_padding_y_px",
                    "background_radius_px", "letter_spacing_px", "text_case",
                    "fill_gradient_enabled", "fill_gradient_rgba",
                    "fill_gradient_angle_degrees", "secondary_outline_rgba",
                    "secondary_outline_width_px", "extrusion_rgba",
                    "extrusion_depth_px", "extrusion_angle_degrees",
                    "glow_rgba", "glow_radius_px", "decoration_line_enabled",
                    "decoration_line_position", "decoration_line_rgba",
                    "decoration_line_width_px", "decoration_line_length_percent",
                    "decoration_line_offset_px",
                ):
                    if name in style_values:
                        setattr(title.style, name, style_values[name])
            title.clamp()
            if self._title_collisions_for(title):
                raise TimelineError("Le titre chevauche un autre titre sur cette piste.")
            self.validate()
        except (TimelineError, TypeError, ValueError):
            self.timeline.title_clips[index] = previous
            raise
        return title

    def set_title_property_keyframe(
        self,
        title_id: str,
        property_name: str,
        time_us: int,
        value: float,
        interpolation: str = "smooth",
    ) -> TitleClip:
        from cuvio.core.models import TITLE_ANIMATABLE_LIMITS

        index = self.timeline.title_clip_index(title_id)
        if index < 0:
            raise TimelineError("Ce titre n’existe plus.")
        title = self.timeline.title_clips[index]
        self._ensure_tracks_unlocked({title.track})
        if property_name not in TITLE_ANIMATABLE_LIMITS:
            raise TimelineError("Cette propriété de titre ne peut pas être animée.")
        mode = str(interpolation).lower()
        if mode not in INTERPOLATION_MODES:
            raise TimelineError("Ce mode d’interpolation n’existe pas.")
        time_us = max(0, min(int(time_us), title.duration_us))
        replacement = PropertyKeyframe(time_us, value, mode).normalized(
            property_name,
            title.duration_us,
            limits=TITLE_ANIMATABLE_LIMITS,
        )
        title.property_keyframes[property_name] = normalized_property_keyframes(
            property_name,
            [
                item
                for item in title.keyframes_for(property_name)
                if item.time_us != time_us
            ]
            + [replacement],
            title.duration_us,
            limits=TITLE_ANIMATABLE_LIMITS,
        )
        return title

    def remove_title_property_keyframe(
        self,
        title_id: str,
        property_name: str,
        time_us: int,
    ) -> TitleClip:
        index = self.timeline.title_clip_index(title_id)
        if index < 0:
            raise TimelineError("Ce titre n’existe plus.")
        title = self.timeline.title_clips[index]
        self._ensure_tracks_unlocked({title.track})
        values = title.keyframes_for(property_name)
        retained = [item for item in values if item.time_us != int(time_us)]
        if len(retained) == len(values):
            raise TimelineError("Aucune keyframe ne se trouve à cet endroit.")
        if retained:
            title.property_keyframes[property_name] = retained
        else:
            title.property_keyframes.pop(property_name, None)
        return title

    def set_title_property_keyframe_interpolation(
        self,
        title_id: str,
        property_name: str,
        time_us: int,
        interpolation: str,
    ) -> TitleClip:
        index = self.timeline.title_clip_index(title_id)
        if index < 0:
            raise TimelineError("Ce titre n’existe plus.")
        title = self.timeline.title_clips[index]
        self._ensure_tracks_unlocked({title.track})
        mode = str(interpolation).lower()
        if mode not in INTERPOLATION_MODES:
            raise TimelineError("Ce mode d’interpolation n’existe pas.")
        keyframe = next(
            (
                item
                for item in title.keyframes_for(property_name)
                if item.time_us == int(time_us)
            ),
            None,
        )
        if keyframe is None:
            raise TimelineError("Aucune keyframe ne se trouve à cet endroit.")
        keyframe.interpolation = mode
        return title

    def clear_title_property_keyframes(
        self,
        title_id: str,
        property_name: str,
    ) -> TitleClip:
        index = self.timeline.title_clip_index(title_id)
        if index < 0:
            raise TimelineError("Ce titre n’existe plus.")
        title = self.timeline.title_clips[index]
        self._ensure_tracks_unlocked({title.track})
        title.property_keyframes.pop(property_name, None)
        return title

    def set_title_animation(
        self,
        title_id: str,
        category: str,
        effect_id: str,
        duration_frames: int = 12,
        parameters: dict[str, object] | None = None,
        *,
        enabled: bool = True,
    ) -> TitleClip:
        """Replace one semantic slot without touching manual keyframes."""

        index = self.timeline.title_clip_index(title_id)
        if index < 0:
            raise TimelineError("Ce titre n’existe plus.")
        title = self.timeline.title_clips[index]
        self._ensure_tracks_unlocked({title.track})
        try:
            definition = title_animation_definition(effect_id)
            normalized_category = str(category).lower().strip()
            if definition is None or definition.category != normalized_category:
                raise ValueError("Cette animation n’existe pas dans cette catégorie.")
            title.animation.set_slot(
                normalized_category,
                TitleAnimationSlot(
                    effect_id=str(effect_id),
                    duration_frames=int(duration_frames),
                    enabled=bool(enabled),
                    parameters=dict(parameters or {}),
                ),
            )
        except (TypeError, ValueError) as error:
            raise TimelineError(str(error)) from error
        return title

    def remove_title_animation(self, title_id: str, category: str) -> TitleClip:
        """Remove one semantic slot without baking or deleting user curves."""

        index = self.timeline.title_clip_index(title_id)
        if index < 0:
            raise TimelineError("Ce titre n’existe plus.")
        title = self.timeline.title_clips[index]
        self._ensure_tracks_unlocked({title.track})
        try:
            title.animation.set_slot(category, None)
        except ValueError as error:
            raise TimelineError(str(error)) from error
        return title

    def paste_clips(
        self,
        clipboard_items: list[dict[str, object]],
        timeline_start_us: int,
    ) -> list[TimelineClip]:
        start = max(0, int(timeline_start_us))
        pasted: list[TimelineClip] = []
        for item in clipboard_items:
            payload = dict(item)
            payload.update(
                {
                    "id": str(uuid4()),
                    "timeline_start_us": start + int(item["offset_us"]),
                    "track": self._normalized_track(int(item.get("track", 0))),
                }
            )
            pasted.append(TimelineClip.from_dict(payload))
        for clip in pasted:
            clip.clamp_fades()
            clip.clamp_keyframes()
        self._ensure_tracks_unlocked({clip.track for clip in pasted})
        for clip in pasted:
            if (
                clip.timeline_start_us < 0
                or clip.duration_us < self.MIN_CLIP_DURATION_US
            ):
                raise TimelineError("Le contenu copié est invalide.")
            if self._collisions_for(clip, extra=pasted, ignore_ids={clip.id}):
                raise TimelineError(
                    "Impossible de coller ici : un clip occupe déjà cet emplacement."
                )
        self.timeline.clips.extend(pasted)
        self.sort()
        self.validate()
        return pasted

    def split_clip(
        self, clip_id: str, timeline_position_us: int
    ) -> tuple[TimelineClip, TimelineClip]:
        _, clip = self._required_clip(clip_id)
        self._ensure_tracks_unlocked({clip.track})
        offset_us = int(timeline_position_us) - clip.timeline_start_us
        if offset_us < self.MIN_CLIP_DURATION_US:
            raise TimelineError("La coupe est trop proche du début du clip.")
        if clip.duration_us - offset_us < self.MIN_CLIP_DURATION_US:
            raise TimelineError("La coupe est trop proche de la fin du clip.")

        if clip.is_freeze_frame:
            right_clip = TimelineClip.from_dict(clip.to_dict())
            right_clip.id = str(uuid4())
            right_clip.timeline_start_us = int(timeline_position_us)
            right_clip.freeze_duration_us = clip.duration_us - offset_us
            right_clip.property_keyframes = clip.sliced_property_keyframes(
                offset_us, clip.duration_us
            )
            clip.freeze_duration_us = offset_us
            clip.property_keyframes = clip.sliced_property_keyframes(0, offset_us)
            clip.clamp_fades()
            right_clip.clamp_fades()
            self.timeline.clips.append(right_clip)
            self.sort()
            self.validate()
            return clip, right_clip

        split_source_us = clip.source_in_us + clip.timeline_to_source_offset_us(offset_us)
        curves = source_curves(clip)  # V0.9.1 : chaque moitié garde toute la courbe
        original_keyframes = deepcopy(clip.property_keyframes)
        left_keyframes = clip.sliced_property_keyframes(0, offset_us)
        right_keyframes = clip.sliced_property_keyframes(
            offset_us, clip.duration_us
        )
        right_clip = TimelineClip(
            id=str(uuid4()),
            media_id=clip.media_id,
            timeline_start_us=int(timeline_position_us),
            source_in_us=split_source_us,
            source_out_us=clip.source_out_us,
            track=clip.track,
            volume_db=clip.volume_db,
            muted=clip.muted,
            speed_percent=clip.speed_percent,
            preserve_pitch=clip.preserve_pitch,
            position_x=clip.position_x,
            position_y=clip.position_y,
            scale_percent=clip.scale_percent,
            rotation_degrees=clip.rotation_degrees,
            opacity_percent=clip.opacity_percent,
            color_correction_enabled=clip.color_correction_enabled,
            lut_path=clip.lut_path,
            lut_name=clip.lut_name,
            lut_enabled=clip.lut_enabled,
            lut_intensity_percent=clip.lut_intensity_percent,
            exposure_ev=clip.exposure_ev,
            contrast_percent=clip.contrast_percent,
            highlights_percent=clip.highlights_percent,
            shadows_percent=clip.shadows_percent,
            whites_percent=clip.whites_percent,
            blacks_percent=clip.blacks_percent,
            saturation_percent=clip.saturation_percent,
            vibrance_percent=clip.vibrance_percent,
            temperature_percent=clip.temperature_percent,
            tint_percent=clip.tint_percent,
            fade_percent=clip.fade_percent,
            crop_left_percent=clip.crop_left_percent,
            crop_right_percent=clip.crop_right_percent,
            crop_top_percent=clip.crop_top_percent,
            crop_bottom_percent=clip.crop_bottom_percent,
            crop_ratio=clip.crop_ratio,
            flip_horizontal=clip.flip_horizontal,
            flip_vertical=clip.flip_vertical,
            video_fade_in_us=0,
            video_fade_out_us=clip.video_fade_out_us,
            audio_fade_in_us=0,
            audio_fade_out_us=clip.audio_fade_out_us,
            voice_enhancement_enabled=clip.voice_enhancement_enabled,
            auto_reframe=clip.auto_reframe,
            stabilize_mode=clip.stabilize_mode,
            stabilize_key=clip.stabilize_key,
            stabilize_zoom=clip.stabilize_zoom,
            face_blur_key=clip.face_blur_key,
            face_blur_tracks=clip.face_blur_tracks,
            face_blur_style=clip.face_blur_style,
            property_keyframes=right_keyframes,
        )
        right_clip.copy_layer_style_from(clip)  # V0.10.7 : effets gardés
        original_video_fade_in = clip.video_fade_in_us
        original_audio_fade_in = clip.audio_fade_in_us
        clip.source_out_us = split_source_us
        clip.video_fade_in_us = original_video_fade_in
        clip.video_fade_out_us = 0
        clip.audio_fade_in_us = original_audio_fade_in
        clip.audio_fade_out_us = 0
        clip.property_keyframes = left_keyframes
        if curves:
            apply_source_curves(clip, deepcopy(curves))
            apply_source_curves(right_clip, deepcopy(curves))
        clip.clamp_fades()
        right_clip.clamp_fades()
        self.timeline.clips.append(right_clip)
        self.sort()
        self.validate()
        return clip, right_clip

    def split_clip_at_offsets(
        self,
        clip_id: str,
        offsets_us: Iterable[int],
    ) -> list[TimelineClip]:
        """Split one clip at several relative offsets as one atomic mutation."""

        _, clip = self._required_clip(clip_id)
        self._ensure_tracks_unlocked({clip.track})
        points = sorted({int(value) for value in offsets_us})
        if not points:
            raise TimelineError("Aucun point de coupe n’est sélectionné.")
        boundaries = [0, *points, clip.duration_us]
        if any(
            right - left < self.MIN_CLIP_DURATION_US
            for left, right in zip(boundaries, boundaries[1:])
        ):
            raise TimelineError(
                "Deux changements de scène sont trop proches pour créer des clips valides."
            )

        original_clips = deepcopy(self.timeline.clips)
        replacement: list[TimelineClip] = []
        for index, (start, end) in enumerate(zip(boundaries, boundaries[1:])):
            segment = TimelineClip(
                id=clip.id if index == 0 else str(uuid4()),
                media_id=clip.media_id,
                timeline_start_us=clip.timeline_start_us + start,
                source_in_us=clip.source_in_us + clip.timeline_to_source_offset_us(start),
                source_out_us=clip.source_in_us + clip.timeline_to_source_offset_us(end),
                track=clip.track,
                volume_db=clip.volume_db,
                muted=clip.muted,
                speed_percent=clip.speed_percent,
                preserve_pitch=clip.preserve_pitch,
                position_x=clip.position_x,
                position_y=clip.position_y,
                scale_percent=clip.scale_percent,
                rotation_degrees=clip.rotation_degrees,
                opacity_percent=clip.opacity_percent,
                color_correction_enabled=clip.color_correction_enabled,
                lut_path=clip.lut_path,
                lut_name=clip.lut_name,
                lut_enabled=clip.lut_enabled,
                lut_intensity_percent=clip.lut_intensity_percent,
                exposure_ev=clip.exposure_ev,
                contrast_percent=clip.contrast_percent,
                highlights_percent=clip.highlights_percent,
                shadows_percent=clip.shadows_percent,
                whites_percent=clip.whites_percent,
                blacks_percent=clip.blacks_percent,
                saturation_percent=clip.saturation_percent,
                vibrance_percent=clip.vibrance_percent,
                temperature_percent=clip.temperature_percent,
                tint_percent=clip.tint_percent,
                fade_percent=clip.fade_percent,
                crop_left_percent=clip.crop_left_percent,
                crop_right_percent=clip.crop_right_percent,
                crop_top_percent=clip.crop_top_percent,
                crop_bottom_percent=clip.crop_bottom_percent,
                crop_ratio=clip.crop_ratio,
                flip_horizontal=clip.flip_horizontal,
                flip_vertical=clip.flip_vertical,
                video_fade_in_us=(clip.video_fade_in_us if index == 0 else 0),
                video_fade_out_us=(
                    clip.video_fade_out_us
                    if index == len(boundaries) - 2
                    else 0
                ),
                audio_fade_in_us=(clip.audio_fade_in_us if index == 0 else 0),
                audio_fade_out_us=(
                    clip.audio_fade_out_us
                    if index == len(boundaries) - 2
                    else 0
                ),
                voice_enhancement_enabled=clip.voice_enhancement_enabled,
                auto_reframe=clip.auto_reframe,
                stabilize_mode=clip.stabilize_mode,
                stabilize_key=clip.stabilize_key,
                stabilize_zoom=clip.stabilize_zoom,
                face_blur_key=clip.face_blur_key,
                face_blur_tracks=clip.face_blur_tracks,
                face_blur_style=clip.face_blur_style,
                property_keyframes=clip.sliced_property_keyframes(start, end),
                keyframe_reserve=source_curves(clip),
            )
            segment.copy_layer_style_from(clip)  # V0.10.7
            apply_source_curves(segment, source_curves(clip))  # V0.9.1
            segment.clamp_fades()
            replacement.append(segment)

        self.timeline.clips = [
            *[item for item in self.timeline.clips if item.id != clip.id],
            *replacement,
        ]
        try:
            self.sort()
            self.validate()
        except TimelineError:
            self.timeline.clips = original_clips
            self.sort()
            raise
        return replacement

    def apply_silence_cuts(
        self,
        clip_id: str,
        ranges_us: Iterable[tuple[int, int]],
        *,
        close_gaps: bool = True,
    ) -> tuple[list[TimelineClip], int]:
        """Remove clip-relative ranges in one atomic timeline mutation.

        Computing every segment from the original clip avoids the cumulative
        position drift caused by repeatedly splitting and ripple-deleting an
        already modified clip.
        """

        _, clip = self._required_clip(clip_id)
        self._ensure_tracks_unlocked({clip.track})
        removals = self._normalized_removal_ranges(ranges_us, clip.duration_us)
        if not removals:
            raise TimelineError("Aucun silence sélectionné ne peut être supprimé.")

        keeps: list[tuple[int, int]] = []
        cursor = 0
        for start, end in removals:
            if start > cursor:
                keeps.append((cursor, start))
            cursor = max(cursor, end)
        if cursor < clip.duration_us:
            keeps.append((cursor, clip.duration_us))
        # A sub-frame remnant is not a useful editable clip. Treat it as part
        # of the adjacent removal instead of leaving invalid 1–39 ms segments.
        keeps = [
            (start, end)
            for start, end in keeps
            if end - start >= self.MIN_CLIP_DURATION_US
        ]
        kept_duration = sum(end - start for start, end in keeps)
        removed_duration = clip.duration_us - kept_duration
        if removed_duration <= 0:
            raise TimelineError("Les silences sélectionnés sont trop courts.")

        original_clips = deepcopy(self.timeline.clips)
        original_end = clip.timeline_end_us
        replacement: list[TimelineClip] = []
        compressed_cursor = clip.timeline_start_us
        for index, (keep_start, keep_end) in enumerate(keeps):
            segment = TimelineClip(
                id=clip.id if index == 0 else str(uuid4()),
                media_id=clip.media_id,
                timeline_start_us=(
                    compressed_cursor
                    if close_gaps
                    else clip.timeline_start_us + keep_start
                ),
                source_in_us=clip.source_in_us + keep_start,
                source_out_us=clip.source_in_us + keep_end,
                track=clip.track,
                volume_db=clip.volume_db,
                muted=clip.muted,
                speed_percent=clip.speed_percent,
                preserve_pitch=clip.preserve_pitch,
                position_x=clip.position_x,
                position_y=clip.position_y,
                scale_percent=clip.scale_percent,
                rotation_degrees=clip.rotation_degrees,
                opacity_percent=clip.opacity_percent,
                color_correction_enabled=clip.color_correction_enabled,
                lut_path=clip.lut_path,
                lut_name=clip.lut_name,
                lut_enabled=clip.lut_enabled,
                lut_intensity_percent=clip.lut_intensity_percent,
                exposure_ev=clip.exposure_ev,
                contrast_percent=clip.contrast_percent,
                highlights_percent=clip.highlights_percent,
                shadows_percent=clip.shadows_percent,
                whites_percent=clip.whites_percent,
                blacks_percent=clip.blacks_percent,
                saturation_percent=clip.saturation_percent,
                vibrance_percent=clip.vibrance_percent,
                temperature_percent=clip.temperature_percent,
                tint_percent=clip.tint_percent,
                fade_percent=clip.fade_percent,
                crop_left_percent=clip.crop_left_percent,
                crop_right_percent=clip.crop_right_percent,
                crop_top_percent=clip.crop_top_percent,
                crop_bottom_percent=clip.crop_bottom_percent,
                crop_ratio=clip.crop_ratio,
                flip_horizontal=clip.flip_horizontal,
                flip_vertical=clip.flip_vertical,
                video_fade_in_us=(clip.video_fade_in_us if index == 0 else 0),
                video_fade_out_us=(
                    clip.video_fade_out_us if index == len(keeps) - 1 else 0
                ),
                audio_fade_in_us=(clip.audio_fade_in_us if index == 0 else 0),
                audio_fade_out_us=(
                    clip.audio_fade_out_us if index == len(keeps) - 1 else 0
                ),
                voice_enhancement_enabled=clip.voice_enhancement_enabled,
                auto_reframe=clip.auto_reframe,
                stabilize_mode=clip.stabilize_mode,
                stabilize_key=clip.stabilize_key,
                stabilize_zoom=clip.stabilize_zoom,
                face_blur_key=clip.face_blur_key,
                face_blur_tracks=clip.face_blur_tracks,
                face_blur_style=clip.face_blur_style,
                property_keyframes=clip.sliced_property_keyframes(
                    keep_start,
                    keep_end,
                ),
                keyframe_reserve=source_curves(clip),
            )
            segment.copy_layer_style_from(clip)  # V0.10.7
            apply_source_curves(segment, source_curves(clip))  # V0.9.1
            segment.clamp_fades()
            replacement.append(segment)
            compressed_cursor += segment.duration_us

        remaining = [item for item in self.timeline.clips if item.id != clip.id]
        if close_gaps:
            for item in remaining:
                if item.track == clip.track and item.timeline_start_us >= original_end:
                    item.timeline_start_us -= removed_duration
        self.timeline.clips = [*remaining, *replacement]
        try:
            self.sort()
            self.validate()
        except TimelineError:
            self.timeline.clips = original_clips
            self.sort()
            raise
        return replacement, removed_duration

    def remove_time_ranges(self, ranges_us: Iterable[tuple[int, int]]) -> int:
        """V0.13.1 : retire des passages de TOUTE la timeline (montage par le
        texte) et recolle la suite, sur toutes les pistes non verrouillées.

        Chaque passage est traité de la fin vers le début : les coupes et les
        décalages d'un passage ne touchent jamais ceux d'avant. Les titres qui
        chevauchent un passage sont raccourcis. Une étape atomique : en cas
        d'erreur, la timeline revient à son état d'origine. Renvoie la durée
        retirée.
        """

        merged: list[list[int]] = []
        for start, end in sorted((max(0, int(a)), max(0, int(b))) for a, b in ranges_us):
            if end - start < self.MIN_CLIP_DURATION_US:
                continue
            if merged and start <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], end)
            else:
                merged.append([start, end])
        if not merged:
            raise TimelineError("Aucun passage assez long à couper.")
        locked = {
            track for track in (*self.timeline.video_track_ids, *self.timeline.audio_track_ids)
            if self.timeline.track_state(track).locked
        }
        original = (deepcopy(self.timeline.clips), deepcopy(self.timeline.title_clips),
                    deepcopy(self.timeline.transitions))
        margin = self.MIN_CLIP_DURATION_US
        removed_total = 0
        try:
            for start, end in reversed(merged):
                length = end - start
                for point in (start, end):
                    for clip in list(self.timeline.clips):
                        if clip.track in locked:
                            continue
                        if clip.timeline_start_us + margin <= point <= clip.timeline_end_us - margin:
                            self.split_clip(clip.id, point)
                kept = []
                for clip in self.timeline.clips:
                    inside = (clip.timeline_start_us >= start - margin
                              and clip.timeline_end_us <= end + margin)
                    if clip.track in locked or not inside:
                        kept.append(clip)
                for clip in kept:
                    if clip.track not in locked and clip.timeline_start_us >= end - margin:
                        clip.timeline_start_us = max(start, clip.timeline_start_us - length)
                self.timeline.clips = kept
                titles = []
                for title in self.timeline.title_clips:
                    t_start, t_end = title.timeline_start_us, title.timeline_end_us
                    if title.track in locked:
                        titles.append(title)
                        continue
                    if t_start >= end:
                        title.timeline_start_us = t_start - length
                    elif t_end <= start:
                        pass
                    else:
                        overlap = min(end, t_end) - max(start, t_start)
                        if t_end - t_start - overlap < self.MIN_CLIP_DURATION_US:
                            continue   # titre entièrement dans le passage
                        title.timeline_start_us = min(t_start, start)
                        title.duration_us = t_end - t_start - overlap
                    titles.append(title)
                self.timeline.title_clips = titles
                removed_total += length
            self.sort()
            self.validate()
        except TimelineError:
            self.timeline.clips, self.timeline.title_clips, self.timeline.transitions = original
            self.sort()
            raise
        return removed_total

    def apply_silence_speedup(
        self,
        clip_id: str,
        ranges_us: Iterable[tuple[int, int]],
        *,
        speed_factor: float = 4.0,
    ) -> tuple[list[TimelineClip], int, int]:
        """Accelerate quiet ranges without rendering or replacing the media."""

        _, clip = self._required_clip(clip_id)
        self._ensure_tracks_unlocked({clip.track})
        if clip.is_freeze_frame:
            raise TimelineError("Un arrêt sur image ne contient aucun silence à accélérer.")

        factor = max(1.5, min(8.0, float(speed_factor)))
        accelerated_speed = factor * 100.0
        if accelerated_speed <= clip.speed_percent + 0.000001:
            raise TimelineError(
                "La vitesse des silences doit dépasser la vitesse actuelle du clip."
            )
        ranges = self._normalized_speed_ranges(ranges_us, clip.duration_us, factor)
        if not ranges:
            raise TimelineError(
                "Les silences sélectionnés sont trop courts pour cette vitesse."
            )

        regions: list[tuple[int, int, bool]] = []
        cursor = 0
        for start, end in ranges:
            if start > cursor:
                regions.append((cursor, start, False))
            regions.append((start, end, True))
            cursor = end
        if cursor < clip.duration_us:
            regions.append((cursor, clip.duration_us, False))

        original_clips = deepcopy(self.timeline.clips)
        original_end = clip.timeline_end_us
        replacement: list[TimelineClip] = []
        compressed_cursor = clip.timeline_start_us
        accelerated_count = 0
        for index, (start, end, accelerated) in enumerate(regions):
            segment = TimelineClip.from_dict(clip.to_dict())
            segment.id = clip.id if index == 0 else str(uuid4())
            segment.timeline_start_us = compressed_cursor
            segment.source_in_us = (
                clip.source_in_us + clip.timeline_to_source_offset_us(start)
            )
            segment.source_out_us = (
                clip.source_in_us + clip.timeline_to_source_offset_us(end)
            )
            segment.speed_percent = accelerated_speed if accelerated else clip.speed_percent
            segment.preserve_pitch = True if accelerated else clip.preserve_pitch
            segment.property_keyframes = clip.sliced_property_keyframes(start, end)
            source_time_ratio = segment.duration_us / max(1, end - start)
            segment.keyframe_reserve = {}
            segment.copy_layer_style_from(clip)  # V0.10.7
            apply_source_curves(segment, source_curves(clip))  # V0.9.1
            segment.video_fade_in_us = (
                round(clip.video_fade_in_us * source_time_ratio) if index == 0 else 0
            )
            segment.audio_fade_in_us = (
                round(clip.audio_fade_in_us * source_time_ratio) if index == 0 else 0
            )
            segment.video_fade_out_us = (
                round(clip.video_fade_out_us * source_time_ratio)
                if index == len(regions) - 1
                else 0
            )
            segment.audio_fade_out_us = (
                round(clip.audio_fade_out_us * source_time_ratio)
                if index == len(regions) - 1
                else 0
            )
            segment.clamp_keyframes()
            segment.clamp_fades()
            replacement.append(segment)
            compressed_cursor += segment.duration_us
            accelerated_count += int(accelerated)

        saved_duration = clip.duration_us - sum(item.duration_us for item in replacement)
        if saved_duration <= 0:
            raise TimelineError("L’accélération sélectionnée ne réduit pas ce clip.")

        remaining = [item for item in self.timeline.clips if item.id != clip.id]
        for item in remaining:
            if item.track == clip.track and item.timeline_start_us >= original_end:
                item.timeline_start_us -= saved_duration
        self.timeline.clips = [*remaining, *replacement]
        try:
            self.sort()
            self.validate()
        except TimelineError:
            self.timeline.clips = original_clips
            self.sort()
            raise
        return replacement, saved_duration, accelerated_count

    def delete_clips(
        self, clip_ids: Iterable[str], ripple: bool = False
    ) -> list[TimelineClip]:
        ids = set(clip_ids)
        if not ids:
            raise TimelineError("Aucun clip n’est sélectionné.")
        removed = [clip for clip in self.timeline.clips if clip.id in ids]
        if len(removed) != len(ids):
            raise TimelineError("Un ou plusieurs clips sélectionnés n’existent plus.")
        self._ensure_tracks_unlocked({clip.track for clip in removed})
        removed.sort(key=lambda clip: clip.timeline_start_us)
        remaining = [clip for clip in self.timeline.clips if clip.id not in ids]
        if ripple:
            for clip in remaining:
                shift = sum(
                    deleted.duration_us
                    for deleted in removed
                    if deleted.track == clip.track
                    if deleted.timeline_start_us < clip.timeline_start_us
                )
                clip.timeline_start_us = max(0, clip.timeline_start_us - shift)
        self.timeline.clips = remaining
        self.sort()
        self.validate()
        return removed

    def delete_clip(self, clip_id: str, ripple: bool = False) -> TimelineClip:
        return self.delete_clips([clip_id], ripple=ripple)[0]

    def move_clips(
        self,
        clip_ids: Iterable[str],
        anchor_clip_id: str,
        new_anchor_start_us: int,
        new_anchor_track: int | None = None,
    ) -> int:
        ids = set(clip_ids)
        if anchor_clip_id not in ids:
            ids.add(anchor_clip_id)
        _, anchor = self._required_clip(anchor_clip_id)
        selected = [clip for clip in self.timeline.clips if clip.id in ids]
        if len(selected) != len(ids):
            raise TimelineError("Un ou plusieurs clips sélectionnés n’existent plus.")
        self._ensure_tracks_unlocked({clip.track for clip in selected})
        delta_us = int(new_anchor_start_us) - anchor.timeline_start_us
        target_track = (
            anchor.track
            if new_anchor_track is None
            else self._normalized_track(new_anchor_track)
        )
        anchor_is_video = self.timeline.is_video_track(anchor.track)
        target_is_video = self.timeline.is_video_track(target_track)
        if anchor_is_video != target_is_video:
            raise TimelineError("Impossible de déplacer un clip entre une piste vidéo et une piste audio.")
        anchor_group = (
            self.timeline.video_track_ids if anchor_is_video else self.timeline.audio_track_ids
        )
        target_group = (
            self.timeline.video_track_ids if target_is_video else self.timeline.audio_track_ids
        )
        track_delta = target_group.index(target_track) - anchor_group.index(anchor.track)
        mapped_tracks: dict[str, int] = {}
        for clip in selected:
            clip_is_video = self.timeline.is_video_track(clip.track)
            if clip_is_video != anchor_is_video:
                if track_delta:
                    raise TimelineError(
                        "Une sélection mêlant pistes vidéo et audio ne peut pas changer de piste."
                    )
                mapped_tracks[clip.id] = clip.track
                continue
            shifted = self.timeline.shifted_track(clip.track, track_delta)
            if shifted is None:
                raise TimelineError("Ce déplacement sortirait des pistes disponibles.")
            mapped_tracks[clip.id] = shifted
        new_tracks = set(mapped_tracks.values())
        self._ensure_tracks_unlocked(new_tracks)
        if any(clip.timeline_start_us + delta_us < 0 for clip in selected):
            raise TimelineError(
                "Un clip ne peut pas être placé avant le début du montage."
            )

        old_positions = {clip.id: clip.timeline_start_us for clip in selected}
        old_tracks = {clip.id: clip.track for clip in selected}
        for clip in selected:
            clip.timeline_start_us += delta_us
            clip.track = mapped_tracks[clip.id]
        try:
            self.sort()
            self.validate()
        except TimelineError:
            for clip in selected:
                clip.timeline_start_us = old_positions[clip.id]
                clip.track = old_tracks[clip.id]
            self.sort()
            raise TimelineError(
                "Déplacement impossible : les clips se chevaucheraient."
            ) from None
        return delta_us

    def move_clip(self, clip_id: str, new_start_us: int) -> int:
        return self.move_clips([clip_id], clip_id, new_start_us)

    def nudge_clips(self, clip_ids: Iterable[str], delta_us: int) -> int:
        ids = list(dict.fromkeys(clip_ids))
        if not ids:
            raise TimelineError("Aucun clip n’est sélectionné.")
        _, anchor = self._required_clip(ids[0])
        return self.move_clips(ids, anchor.id, anchor.timeline_start_us + int(delta_us))

    def trim_start(
        self, clip_id: str, new_source_in_us: int, media_duration_us: int
    ) -> TimelineClip:
        _, clip = self._required_clip(clip_id)
        self._ensure_tracks_unlocked({clip.track})
        new_value = max(0, int(new_source_in_us))
        max_value = min(
            media_duration_us, clip.source_out_us - self.MIN_CLIP_DURATION_US
        )
        if new_value > max_value:
            raise TimelineError("Le point d’entrée dépasse la fin du clip.")
        if new_value < clip.source_in_us:
            # V0.10.9.1 : allonger le début s'arrête au début du montage ou au
            # clip précédent de la piste (avant : refus et message faux).
            previous_end = max(
                (other.timeline_end_us for other in self.timeline.clips
                 if other.track == clip.track and other.id != clip.id
                 and other.timeline_end_us <= clip.timeline_start_us),
                default=0,
            )
            room_us = max(0, clip.timeline_start_us - previous_end)
            new_value = max(new_value, clip.source_in_us - clip.timeline_to_source_offset_us(room_us))
            if new_value >= clip.source_in_us:
                raise TimelineError(
                    "Allongement impossible : le début du clip touche déjà "
                    + ("le clip précédent." if previous_end > 0 else "le début du montage.")
                )
        source_delta_us = new_value - clip.source_in_us
        delta_us = clip.source_to_timeline_offset_us(source_delta_us) if source_delta_us >= 0 else -clip.source_to_timeline_offset_us(-source_delta_us)
        old_start = clip.timeline_start_us
        old_in = clip.source_in_us
        old_fades = self._clip_fades(clip)
        old_keyframes = deepcopy(clip.property_keyframes)
        old_reserve = deepcopy(clip.keyframe_reserve)
        curves = source_curves(clip)  # V0.9.1 : animation collée à la source
        clip.source_in_us = new_value
        clip.timeline_start_us += delta_us
        apply_source_curves(clip, curves)
        clip.clamp_fades()
        try:
            self.sort()
            self.validate()
        except TimelineError:
            clip.timeline_start_us = old_start
            clip.source_in_us = old_in
            clip.property_keyframes = old_keyframes
            clip.keyframe_reserve = old_reserve
            self._restore_clip_fades(clip, old_fades)
            self.sort()
            raise TimelineError(
                "Raccourcissement impossible : le clip toucherait un autre segment."
            ) from None
        return clip

    def trim_end(
        self, clip_id: str, new_source_out_us: int, media_duration_us: int
    ) -> TimelineClip:
        _, clip = self._required_clip(clip_id)
        self._ensure_tracks_unlocked({clip.track})
        new_value = min(max(0, int(new_source_out_us)), int(media_duration_us))
        if new_value < clip.source_in_us + self.MIN_CLIP_DURATION_US:
            raise TimelineError("Le point de sortie précède le début du clip.")
        if new_value > clip.source_out_us and not clip.is_freeze_frame:
            # V0.10.9.1 : allonger la fin s'arrête au clip suivant de la piste.
            next_start = min(
                (other.timeline_start_us for other in self.timeline.clips
                 if other.track == clip.track and other.id != clip.id
                 and other.timeline_start_us >= clip.timeline_end_us),
                default=None,
            )
            if next_start is not None:
                room_us = max(0, next_start - clip.timeline_end_us)
                new_value = min(
                    new_value, clip.source_out_us + clip.timeline_to_source_offset_us(room_us)
                )
                if new_value <= clip.source_out_us:
                    raise TimelineError(
                        "Allongement impossible : la fin du clip touche déjà le clip suivant."
                    )
        old_out = clip.source_out_us
        old_fades = self._clip_fades(clip)
        old_keyframes = deepcopy(clip.property_keyframes)
        old_reserve = deepcopy(clip.keyframe_reserve)
        curves = source_curves(clip)  # V0.9.1
        clip.source_out_us = new_value
        apply_source_curves(clip, curves)
        clip.clamp_fades()
        try:
            self.sort()
            self.validate()
        except TimelineError:
            clip.source_out_us = old_out
            clip.property_keyframes = old_keyframes
            clip.keyframe_reserve = old_reserve
            self._restore_clip_fades(clip, old_fades)
            self.sort()
            raise TimelineError(
                "Allongement impossible : le clip toucherait un autre segment."
            ) from None
        return clip

    def create_freeze_frame(
        self,
        clip_id: str,
        timeline_position_us: int,
        duration_us: int,
        *,
        replace_following: bool = False,
        media_duration_us: int | None = None,
        frame_duration_us: int = 33_333,
    ) -> TimelineClip:
        """Create a still-image clip from the frame under the playhead.

        Insert mode grows the edit and moves later clips on the same track.
        Replace mode substitutes an equally-long portion of the current clip,
        keeping the rest of the timeline in place.
        """

        _, clip = self._required_clip(clip_id)
        self._ensure_tracks_unlocked({clip.track})
        if clip.is_freeze_frame:
            raise TimelineError("La tête de lecture est déjà sur un arrêt sur image.")
        position = int(timeline_position_us)
        offset_us = position - clip.timeline_start_us
        if offset_us < self.MIN_CLIP_DURATION_US:
            raise TimelineError("Placez la tête un peu après le début du clip.")
        if clip.duration_us - offset_us < self.MIN_CLIP_DURATION_US:
            raise TimelineError("Placez la tête un peu avant la fin du clip.")
        duration = max(self.MIN_CLIP_DURATION_US, int(duration_us))
        remaining = clip.timeline_end_us - position
        if replace_following and duration > remaining:
            raise TimelineError(
                "La durée de l’arrêt dépasse la partie restante du clip. "
                "Choisissez Insérer pour prolonger le montage."
            )

        source_position = clip.source_in_us + clip.timeline_to_source_offset_us(offset_us)
        # Capture every animated visual property at the exact freeze point.
        captured = TimelineClip.from_dict(clip.to_dict())
        captured.id = str(uuid4())
        captured.timeline_start_us = position
        captured.is_freeze_frame = True
        captured.freeze_source_us = source_position
        captured.freeze_duration_us = duration
        captured.speed_percent = 100.0
        captured.preserve_pitch = True
        captured.muted = True
        captured.voice_enhancement_enabled = False
        captured.auto_reframe = False
        captured.stabilize_mode = ""
        # V0.8.0: a frozen face stays blurred (face_blur_* fields are kept).
        for property_name in ANIMATABLE_PROPERTY_LIMITS:
            if hasattr(captured, property_name):
                setattr(
                    captured,
                    property_name,
                    clip.property_value_at(property_name, position),
                )
        # V0.10.1 : une intensité d'effet animée est figée à sa valeur du moment.
        for effect in captured.effects:
            effect.amount = max(
                0.0, min(100.0, clip.property_value_at(effect.property_name, position))
            )
        # Freeze the *visible* opacity as well, including an active video fade.
        captured.opacity_percent = max(
            0.0,
            min(
                100.0,
                captured.opacity_percent * clip.video_fade_gain_at(position),
            ),
        )
        captured.property_keyframes = {}
        captured.video_fade_in_us = 0
        captured.video_fade_out_us = 0
        captured.audio_fade_in_us = 0
        captured.audio_fade_out_us = 0
        frame_span = max(1, int(frame_duration_us))
        source_limit = int(media_duration_us or clip.source_out_us)
        captured.source_in_us = max(0, source_position)
        captured.source_out_us = min(
            source_limit, captured.source_in_us + frame_span
        )
        if captured.source_out_us <= captured.source_in_us:
            captured.source_out_us = captured.source_in_us + 1

        # Split first so the original clip keeps its own keyframe/fade history.
        _, right = self.split_clip(clip.id, position)
        if replace_following:
            if duration < right.duration_us:
                # Keep the tail after the portion being replaced.
                _, tail = self.split_clip(right.id, position + duration)
                self.timeline.clips = [
                    item for item in self.timeline.clips if item.id != right.id
                ]
                tail.timeline_start_us = position + duration
            else:
                self.timeline.clips = [
                    item for item in self.timeline.clips if item.id != right.id
                ]
        else:
            # The right half and every later clip on this track move together.
            for other in self.timeline.clips:
                if (
                    other.id != captured.id
                    and other.track == clip.track
                    and other.timeline_start_us >= position
                ):
                    other.timeline_start_us += duration

        self.timeline.clips.append(captured)
        self.sort()
        self.validate()
        return captured

    def set_clip_speed(
        self,
        clip_id: str,
        speed_percent: float,
        *,
        preserve_pitch: bool = True,
        ripple_following: bool = False,
    ) -> TimelineClip:
        _, clip = self._required_clip(clip_id)
        self._ensure_tracks_unlocked({clip.track})
        speed = max(25.0, min(400.0, float(speed_percent)))
        old_speed = clip.speed_percent
        old_pitch = clip.preserve_pitch
        old_duration = clip.duration_us
        old_fades = self._clip_fades(clip)
        old_keyframes = deepcopy(clip.property_keyframes)
        old_reserve = deepcopy(clip.keyframe_reserve)
        old_positions = {item.id: item.timeline_start_us for item in self.timeline.clips}
        if abs(old_speed - speed) < 0.000001 and old_pitch == bool(preserve_pitch):
            return clip
        curves = source_curves(clip)  # V0.9.1 : mêmes images source animées
        clip.speed_percent = speed
        clip.preserve_pitch = bool(preserve_pitch)
        new_duration = clip.duration_us
        ratio = new_duration / max(1, old_duration)
        if curves:
            apply_source_curves(clip, curves)
        clip.video_fade_in_us = round(clip.video_fade_in_us * ratio)
        clip.video_fade_out_us = round(clip.video_fade_out_us * ratio)
        clip.audio_fade_in_us = round(clip.audio_fade_in_us * ratio)
        clip.audio_fade_out_us = round(clip.audio_fade_out_us * ratio)
        clip.clamp_keyframes()
        clip.clamp_fades()
        delta = new_duration - old_duration
        if ripple_following and delta:
            old_end = clip.timeline_start_us + old_duration
            for other in self.timeline.clips:
                if other.id != clip.id and other.track == clip.track and other.timeline_start_us >= old_end:
                    other.timeline_start_us = max(0, other.timeline_start_us + delta)
        try:
            self.sort()
            self.validate()
        except TimelineError:
            clip.speed_percent = old_speed
            clip.preserve_pitch = old_pitch
            clip.property_keyframes = old_keyframes
            clip.keyframe_reserve = old_reserve
            self._restore_clip_fades(clip, old_fades)
            for other in self.timeline.clips:
                if other.id in old_positions:
                    other.timeline_start_us = old_positions[other.id]
            self.sort()
            raise TimelineError(
                "Le changement de vitesse créerait un chevauchement. Décalez les clips suivants."
            ) from None
        return clip

    def add_transition(
        self,
        project: Project,
        kind: str,
        outgoing_clip_id: str,
        incoming_clip_id: str,
        duration_us: int,
        alignment: str | None = None,
        easing: str = "smooth",
        recipe_parameters: dict | None = None,
        random_seed: int = 0,
    ) -> TimelineTransition:
        if kind not in TRANSITION_KINDS:
            raise TimelineError("Cette transition n’existe pas.")
        _, outgoing = self._required_clip(outgoing_clip_id)
        _, incoming = self._required_clip(incoming_clip_id)
        self._ensure_tracks_unlocked({outgoing.track, incoming.track})
        gap_us = int(incoming.timeline_start_us) - int(outgoing.timeline_end_us)
        fps_n = max(1, int(project.settings.fps_numerator))
        fps_d = max(1, int(project.settings.fps_denominator))
        cut_tolerance_us = max(1, round(500_000 * fps_d / fps_n))
        if (
            outgoing.track != incoming.track
            or not self.timeline.is_video_track(outgoing.track)
            or abs(gap_us) > cut_tolerance_us
        ):
            raise TimelineError("Une transition doit être placée sur une coupe entre deux clips vidéo adjacents.")
        existing = self.timeline.transition_for_cut(outgoing.id, incoming.id)
        # V0.4.5.31 library contract: replacing the transition on a cut keeps
        # the authored duration. A cut can own only one transition.
        if existing is not None:
            duration_us = int(existing.duration_us)
        requested_alignment = alignment or default_transition_alignment(kind)
        resolved_alignment = choose_nonrepeating_alignment(
            project, kind, outgoing, incoming, requested_alignment, int(duration_us)
        )
        actual, capacity = normalized_transition_duration(
            project, kind, outgoing, incoming, int(duration_us), resolved_alignment
        )
        if capacity < MIN_TRANSITION_DURATION_US:
            raise TimelineError("Les clips sont trop courts pour cette transition.")
        if actual < int(duration_us):
            raise TimelineError(
                f"Cette coupe autorise au maximum {capacity / 1_000_000:.2f} s de transition. "
                "Réduisez la durée de la transition."
            )
        if existing is not None:
            existing.kind = kind
            existing.duration_us = actual
            existing.alignment = resolved_alignment
            existing.easing = easing
            existing.recipe_parameters = dict(recipe_parameters or {})
            existing.random_seed = int(random_seed or 0)
            existing.preview_elapsed_us = 0
            existing.clamp()
            return existing
        transition = TimelineTransition(
            id=str(uuid4()),
            kind=kind,
            outgoing_clip_id=outgoing.id,
            incoming_clip_id=incoming.id,
            duration_us=actual,
            alignment=resolved_alignment,
            easing=easing,
            recipe_parameters=dict(recipe_parameters or {}),
            random_seed=int(random_seed or 0),
        )
        transition.clamp()
        self.timeline.transitions.append(transition)
        return transition

    def set_transition_duration(
        self,
        project: Project,
        transition_id: str,
        duration_us: int,
    ) -> TimelineTransition:
        index = self.timeline.transition_index(transition_id)
        if index < 0:
            raise TimelineError("Cette transition n’existe plus.")
        transition = self.timeline.transitions[index]
        _, outgoing = self._required_clip(transition.outgoing_clip_id)
        _, incoming = self._required_clip(transition.incoming_clip_id)
        self._ensure_tracks_unlocked({outgoing.track})
        resolved_alignment = choose_nonrepeating_alignment(
            project,
            transition.kind,
            outgoing,
            incoming,
            transition.alignment or default_transition_alignment(transition.kind),
            int(duration_us),
        )
        actual, capacity = normalized_transition_duration(
            project,
            transition.kind,
            outgoing,
            incoming,
            int(duration_us),
            resolved_alignment,
        )
        if capacity < MIN_TRANSITION_DURATION_US:
            raise TimelineError("Il n’y a plus assez d’images disponibles pour cette transition.")
        if actual < int(duration_us):
            raise TimelineError(
                f"Durée impossible : cette coupe autorise au maximum {capacity / 1_000_000:.2f} s."
            )
        transition.duration_us = actual
        transition.alignment = resolved_alignment
        transition.preview_elapsed_us = 0
        return transition

    def set_transition_properties(
        self,
        project: Project,
        transition_id: str,
        *,
        kind: str,
        duration_us: int,
        alignment: str,
        easing: str,
        recipe_parameters: dict | None = None,
        random_seed: int = 0,
    ) -> TimelineTransition:
        index = self.timeline.transition_index(transition_id)
        if index < 0:
            raise TimelineError("Cette transition n’existe plus.")
        if kind not in TRANSITION_KINDS:
            raise TimelineError("Cette transition n’existe pas.")
        transition = self.timeline.transitions[index]
        _, outgoing = self._required_clip(transition.outgoing_clip_id)
        _, incoming = self._required_clip(transition.incoming_clip_id)
        self._ensure_tracks_unlocked({outgoing.track})
        resolved_alignment = choose_nonrepeating_alignment(
            project, kind, outgoing, incoming, alignment, int(duration_us)
        )
        actual, capacity = normalized_transition_duration(
            project, kind, outgoing, incoming, int(duration_us), resolved_alignment
        )
        if capacity < MIN_TRANSITION_DURATION_US or actual < int(duration_us):
            raise TimelineError(
                f"Durée impossible : cette coupe autorise au maximum "
                f"{capacity / 1_000_000:.2f} s."
            )
        transition.kind = kind
        transition.duration_us = actual
        transition.alignment = resolved_alignment
        transition.easing = str(easing)
        transition.recipe_parameters = dict(recipe_parameters or {})
        transition.random_seed = int(random_seed or 0)
        transition.preview_elapsed_us = 0
        transition.clamp()
        return transition

    def remove_transition(self, transition_id: str) -> TimelineTransition:
        index = self.timeline.transition_index(transition_id)
        if index < 0:
            raise TimelineError("Cette transition n’existe plus.")
        transition = self.timeline.transitions[index]
        left_index = self.timeline.clip_index(transition.outgoing_clip_id)
        if left_index >= 0:
            self._ensure_tracks_unlocked({self.timeline.clips[left_index].track})
        return self.timeline.transitions.pop(index)

    def transition_capacity_us(self, project: Project, transition_id: str) -> int:
        index = self.timeline.transition_index(transition_id)
        if index < 0:
            return 0
        transition = self.timeline.transitions[index]
        left_index = self.timeline.clip_index(transition.outgoing_clip_id)
        right_index = self.timeline.clip_index(transition.incoming_clip_id)
        if left_index < 0 or right_index < 0:
            return 0
        return transition_capacity_us(
            project,
            transition.kind,
            self.timeline.clips[left_index],
            self.timeline.clips[right_index],
            transition.alignment or default_transition_alignment(transition.kind),
        )

    def set_clip_audio(
        self,
        clip_id: str,
        volume_db: float | None = None,
        muted: bool | None = None,
    ) -> TimelineClip:
        _, clip = self._required_clip(clip_id)
        self._ensure_tracks_unlocked({clip.track})
        if volume_db is not None:
            clip.volume_db = clamp_volume_db(volume_db)
        if muted is not None:
            clip.muted = bool(muted)
        return clip

    def set_voice_enhancement(
        self,
        clip_id: str,
        enabled: bool,
    ) -> TimelineClip:
        _, clip = self._required_clip(clip_id)
        self._ensure_tracks_unlocked({clip.track})
        clip.voice_enhancement_enabled = bool(enabled)
        return clip

    def set_track_state(self, track: int, field: str, value: bool) -> None:
        if not self.timeline.has_track(track):
            raise TimelineError("Cette piste n’existe pas.")
        if field not in {"locked", "muted", "solo", "visible", "graphic"}:
            raise TimelineError("Ce réglage de piste n’existe pas.")
        if not self.timeline.is_video_track(track) and field in {"visible", "graphic"}:
            return
        if field == "graphic" and not value and any(
            title.track == track for title in self.timeline.title_clips
        ):
            raise TimelineError(
                "Cette piste porte un titre : elle reste une piste graphique."
            )
        setattr(self.timeline.track_state(track), field, bool(value))

    def add_video_track(self) -> int:
        if self.timeline.video_track_count >= MAX_VIDEO_TRACKS:
            raise TimelineError(
                f"Cuvio prend en charge jusqu’à {MAX_VIDEO_TRACKS} pistes vidéo."
            )
        self.timeline.video_track_count += 1
        track = video_track_id(self.timeline.video_track_count)
        self.timeline.track_state(track)
        return track

    def remove_last_video_track(self) -> int:
        if self.timeline.video_track_count <= 1:
            raise TimelineError("La piste V1 ne peut pas être supprimée.")
        track = video_track_id(self.timeline.video_track_count)
        if any(clip.track == track for clip in self.timeline.clips) or any(
            title.track == track for title in self.timeline.title_clips
        ):
            number = video_track_number(track) or self.timeline.video_track_count
            raise TimelineError(
                f"La piste V{number} doit être vide avant d’être supprimée."
            )
        self.timeline.track_states.pop(track, None)
        self.timeline.video_track_count -= 1
        return track

    def add_audio_track(self) -> int:
        if self.timeline.audio_track_count >= MAX_AUDIO_TRACKS:
            raise TimelineError("Cuvio prend en charge jusqu’à trois pistes audio.")
        self.timeline.audio_track_count += 1
        track = AUDIO_TRACK_FIRST + self.timeline.audio_track_count - 1
        self.timeline.track_state(track)
        return track

    def remove_last_audio_track(self) -> int:
        if self.timeline.audio_track_count <= 1:
            raise TimelineError("La piste A1 ne peut pas être supprimée.")
        track = AUDIO_TRACK_FIRST + self.timeline.audio_track_count - 1
        if any(clip.track == track for clip in self.timeline.clips):
            raise TimelineError(
                f"La piste A{track - 1} doit être vide avant d’être supprimée."
            )
        self.timeline.track_states.pop(track, None)
        self.timeline.audio_track_count -= 1
        return track

    def set_clip_transform(
        self,
        clip_id: str,
        *,
        position_x: float | None = None,
        position_y: float | None = None,
        scale_percent: float | None = None,
        rotation_degrees: float | None = None,
        opacity_percent: float | None = None,
    ) -> TimelineClip:
        _, clip = self._required_clip(clip_id)
        self._ensure_tracks_unlocked({clip.track})
        if position_x is not None:
            clip.position_x = max(-10_000.0, min(10_000.0, float(position_x)))
        if position_y is not None:
            clip.position_y = max(-10_000.0, min(10_000.0, float(position_y)))
        if scale_percent is not None:
            clip.scale_percent = max(1.0, min(400.0, float(scale_percent)))
        if rotation_degrees is not None:
            clip.rotation_degrees = max(
                -180.0, min(180.0, float(rotation_degrees))
            )
        if opacity_percent is not None:
            clip.opacity_percent = max(
                0.0, min(100.0, float(opacity_percent))
            )
        return clip

    def set_clip_crop(
        self,
        clip_id: str,
        *,
        left_percent: float | None = None,
        right_percent: float | None = None,
        top_percent: float | None = None,
        bottom_percent: float | None = None,
        ratio: str | None = None,
    ) -> TimelineClip:
        _, clip = self._required_clip(clip_id)
        self._ensure_tracks_unlocked({clip.track})
        values = normalized_crop(
            clip.crop_left_percent if left_percent is None else left_percent,
            clip.crop_right_percent if right_percent is None else right_percent,
            clip.crop_top_percent if top_percent is None else top_percent,
            clip.crop_bottom_percent if bottom_percent is None else bottom_percent,
        )
        (
            clip.crop_left_percent,
            clip.crop_right_percent,
            clip.crop_top_percent,
            clip.crop_bottom_percent,
        ) = values
        if ratio is not None:
            clip.crop_ratio = str(ratio) if str(ratio) in CROP_RATIOS else "free"
        return clip

    def set_clip_color(
        self,
        clip_id: str,
        *,
        enabled: bool | None = None,
        exposure_ev: float | None = None,
        contrast_percent: float | None = None,
        highlights_percent: float | None = None,
        shadows_percent: float | None = None,
        whites_percent: float | None = None,
        blacks_percent: float | None = None,
        saturation_percent: float | None = None,
        vibrance_percent: float | None = None,
        temperature_percent: float | None = None,
        tint_percent: float | None = None,
        fade_percent: float | None = None,
    ) -> TimelineClip:
        from cuvio.core.color import clamp_color_value

        _, clip = self._required_clip(clip_id)
        self._ensure_tracks_unlocked({clip.track})
        if enabled is not None:
            clip.color_correction_enabled = bool(enabled)
        values = {
            "exposure_ev": exposure_ev,
            "contrast_percent": contrast_percent,
            "highlights_percent": highlights_percent,
            "shadows_percent": shadows_percent,
            "whites_percent": whites_percent,
            "blacks_percent": blacks_percent,
            "saturation_percent": saturation_percent,
            "vibrance_percent": vibrance_percent,
            "temperature_percent": temperature_percent,
            "tint_percent": tint_percent,
            "fade_percent": fade_percent,
        }
        for property_name, value in values.items():
            if value is not None:
                setattr(
                    clip,
                    property_name,
                    clamp_color_value(property_name, value),
                )
        return clip

    def set_clip_lut(
        self,
        clip_id: str,
        *,
        path: str | None = None,
        name: str | None = None,
        enabled: bool | None = None,
        intensity_percent: float | None = None,
    ) -> TimelineClip:
        _, clip = self._required_clip(clip_id)
        self._ensure_tracks_unlocked({clip.track})
        if path is not None:
            clip.lut_path = str(path or "")
        if name is not None:
            clip.lut_name = str(name or "")
        if enabled is not None:
            clip.lut_enabled = bool(enabled)
        if intensity_percent is not None:
            clip.lut_intensity_percent = max(
                0.0,
                min(100.0, float(intensity_percent)),
            )
        if not clip.lut_path:
            clip.lut_name = ""
        return clip

    def set_clip_flips(
        self,
        clip_id: str,
        *,
        horizontal: bool | None = None,
        vertical: bool | None = None,
    ) -> TimelineClip:
        _, clip = self._required_clip(clip_id)
        self._ensure_tracks_unlocked({clip.track})
        if horizontal is not None:
            clip.flip_horizontal = bool(horizontal)
        if vertical is not None:
            clip.flip_vertical = bool(vertical)
        return clip

    # -- V0.10.0 : pile d'effets ------------------------------------------

    def add_clip_effect(self, clip_id: str, kind: str) -> ClipEffect:
        _, clip = self._required_clip(clip_id)
        self._ensure_tracks_unlocked({clip.track})
        if kind not in EFFECT_CATALOG:
            raise TimelineError("Cet effet n’existe pas.")
        effect = ClipEffect.create(kind)
        clip.effects.append(effect)
        return effect

    def update_clip_effect(
        self,
        clip_id: str,
        effect_id: str,
        *,
        amount: float | None = None,
        enabled: bool | None = None,
    ) -> ClipEffect:
        _, clip = self._required_clip(clip_id)
        self._ensure_tracks_unlocked({clip.track})
        effect = clip.effect(effect_id)
        if effect is None:
            raise TimelineError("Cet effet n’existe plus.")
        if amount is not None:
            effect.amount = clamp_amount(amount)
        if enabled is not None:
            effect.enabled = bool(enabled)
        return effect

    def remove_clip_effect(self, clip_id: str, effect_id: str) -> None:
        _, clip = self._required_clip(clip_id)
        self._ensure_tracks_unlocked({clip.track})
        effect = clip.effect(effect_id)
        if effect is None:
            raise TimelineError("Cet effet n’existe plus.")
        clip.effects.remove(effect)
        clip.property_keyframes.pop(effect.property_name, None)
        clip.keyframe_reserve.pop(effect.property_name, None)

    def move_clip_effect(self, clip_id: str, effect_id: str, offset: int) -> None:
        _, clip = self._required_clip(clip_id)
        self._ensure_tracks_unlocked({clip.track})
        effect = clip.effect(effect_id)
        if effect is None:
            raise TimelineError("Cet effet n’existe plus.")
        index = clip.effects.index(effect)
        target = max(0, min(len(clip.effects) - 1, index + int(offset)))
        clip.effects.insert(target, clip.effects.pop(index))

    def set_clip_fades(
        self,
        clip_id: str,
        *,
        video_fade_in_us: int | None = None,
        video_fade_out_us: int | None = None,
        audio_fade_in_us: int | None = None,
        audio_fade_out_us: int | None = None,
    ) -> TimelineClip:
        _, clip = self._required_clip(clip_id)
        self._ensure_tracks_unlocked({clip.track})
        values = {
            "video_fade_in_us": video_fade_in_us,
            "video_fade_out_us": video_fade_out_us,
            "audio_fade_in_us": audio_fade_in_us,
            "audio_fade_out_us": audio_fade_out_us,
        }
        for field, value in values.items():
            if value is not None:
                setattr(clip, field, max(0, min(int(value), clip.duration_us)))
        return clip

    def set_transform_keyframe(
        self,
        clip_id: str,
        time_us: int,
        *,
        position_x: float,
        position_y: float,
        scale_percent: float,
        interpolation: str = "smooth",
    ) -> TimelineClip:
        for property_name, value in (
            ("position_x", position_x),
            ("position_y", position_y),
            ("scale_percent", scale_percent),
        ):
            self.set_property_keyframe(
                clip_id,
                property_name,
                time_us,
                value,
                interpolation,
            )
        _, clip = self._required_clip(clip_id)
        return clip

    def set_property_keyframe(
        self,
        clip_id: str,
        property_name: str,
        time_us: int,
        value: float,
        interpolation: str = "smooth",
    ) -> TimelineClip:
        _, clip = self._required_clip(clip_id)
        self._ensure_tracks_unlocked({clip.track})
        if property_name not in ANIMATABLE_PROPERTY_LIMITS:
            raise TimelineError("Cette propriété ne peut pas être animée.")
        mode = str(interpolation).lower()
        if mode not in INTERPOLATION_MODES:
            raise TimelineError("Ce mode d’interpolation n’existe pas.")
        time_us = max(0, min(int(time_us), clip.duration_us))
        replacement = PropertyKeyframe(time_us, value, mode).normalized(
            property_name,
            clip.duration_us,
        )
        clip.property_keyframes[property_name] = normalized_property_keyframes(
            property_name,
            [
                item
                for item in clip.keyframes_for(property_name)
                if item.time_us != time_us
            ]
            + [replacement],
            clip.duration_us,
        )
        return clip

    def set_transform_keyframes(
        self, clip_id: str, keyframes: Iterable[TransformKeyframe]
    ) -> TimelineClip:
        """Replace a clip's transform animation in one validated mutation."""

        _, clip = self._required_clip(clip_id)
        self._ensure_tracks_unlocked({clip.track})
        values = normalized_keyframes(keyframes, clip.duration_us)
        clip.transform_keyframes = values
        return clip


    def remove_property_keyframe(
        self,
        clip_id: str,
        property_name: str,
        time_us: int,
    ) -> TimelineClip:
        _, clip = self._required_clip(clip_id)
        self._ensure_tracks_unlocked({clip.track})
        time_us = int(time_us)
        values = clip.keyframes_for(property_name)
        retained = [item for item in values if item.time_us != time_us]
        if len(retained) == len(values):
            raise TimelineError("Aucune keyframe ne se trouve à cet endroit.")
        if retained:
            clip.property_keyframes[property_name] = retained
        else:
            clip.property_keyframes.pop(property_name, None)
        return clip

    def remove_transform_keyframe(
        self, clip_id: str, time_us: int
    ) -> TimelineClip:
        _, clip = self._required_clip(clip_id)
        self._ensure_tracks_unlocked({clip.track})
        time_us = int(time_us)
        changed = False
        for property_name in list(clip.property_keyframes):
            values = clip.keyframes_for(property_name)
            retained = [item for item in values if item.time_us != time_us]
            if len(retained) == len(values):
                continue
            changed = True
            if retained:
                clip.property_keyframes[property_name] = retained
            else:
                clip.property_keyframes.pop(property_name, None)
        if not changed:
            raise TimelineError("Aucune keyframe ne se trouve à cet endroit.")
        return clip

    def move_property_keyframe(
        self,
        clip_id: str,
        property_name: str,
        old_time_us: int,
        new_time_us: int,
    ) -> TimelineClip:
        _, clip = self._required_clip(clip_id)
        self._ensure_tracks_unlocked({clip.track})
        old_time_us = int(old_time_us)
        new_time_us = max(0, min(int(new_time_us), clip.duration_us))
        values = clip.keyframes_for(property_name)
        source = next((item for item in values if item.time_us == old_time_us), None)
        if source is None:
            raise TimelineError("Cette keyframe n’existe plus.")
        if new_time_us != old_time_us and any(
            item.time_us == new_time_us for item in values
        ):
            raise TimelineError("Une keyframe existe déjà à cet endroit.")
        source.time_us = new_time_us
        clip.property_keyframes[property_name] = normalized_property_keyframes(
            property_name,
            values,
            clip.duration_us,
        )
        return clip

    def move_transform_keyframe(
        self, clip_id: str, old_time_us: int, new_time_us: int
    ) -> TimelineClip:
        _, clip = self._required_clip(clip_id)
        self._ensure_tracks_unlocked({clip.track})
        old_time_us = int(old_time_us)
        new_time_us = max(0, min(int(new_time_us), clip.duration_us))
        properties = [
            name
            for name, values in clip.property_keyframes.items()
            if any(item.time_us == old_time_us for item in values)
        ]
        if not properties:
            raise TimelineError("Cette keyframe n’existe plus.")
        for property_name in properties:
            self.move_property_keyframe(
                clip_id,
                property_name,
                old_time_us,
                new_time_us,
            )
        return clip

    def set_property_keyframe_interpolation(
        self,
        clip_id: str,
        property_name: str,
        time_us: int,
        interpolation: str,
    ) -> TimelineClip:
        _, clip = self._required_clip(clip_id)
        self._ensure_tracks_unlocked({clip.track})
        mode = str(interpolation).lower()
        if mode not in INTERPOLATION_MODES:
            raise TimelineError("Ce mode d’interpolation n’existe pas.")
        keyframe = next(
            (
                item
                for item in clip.keyframes_for(property_name)
                if item.time_us == int(time_us)
            ),
            None,
        )
        if keyframe is None:
            raise TimelineError("Aucune keyframe ne se trouve à cet endroit.")
        keyframe.interpolation = mode
        return clip

    def set_transform_keyframe_interpolation(
        self, clip_id: str, time_us: int, interpolation: str
    ) -> TimelineClip:
        _, clip = self._required_clip(clip_id)
        self._ensure_tracks_unlocked({clip.track})
        mode = str(interpolation).lower()
        if mode not in INTERPOLATION_MODES:
            raise TimelineError("Ce mode d’interpolation n’existe pas.")
        keyframes = [
            item
            for values in clip.property_keyframes.values()
            for item in values
            if item.time_us == int(time_us)
        ]
        if not keyframes:
            raise TimelineError("Aucune keyframe ne se trouve à cet endroit.")
        for keyframe in keyframes:
            keyframe.interpolation = mode
        return clip

    def clear_property_keyframes(
        self,
        clip_id: str,
        property_name: str,
    ) -> TimelineClip:
        _, clip = self._required_clip(clip_id)
        self._ensure_tracks_unlocked({clip.track})
        clip.property_keyframes.pop(property_name, None)
        clip.keyframe_reserve.pop(property_name, None)  # V0.9.1
        return clip

    def clear_transform_keyframes(self, clip_id: str) -> TimelineClip:
        _, clip = self._required_clip(clip_id)
        self._ensure_tracks_unlocked({clip.track})
        for property_name in ("position_x", "position_y", "scale_percent"):
            clip.property_keyframes.pop(property_name, None)
            clip.keyframe_reserve.pop(property_name, None)  # V0.9.1
        return clip

    def sort(self) -> None:
        order = {track: index for index, track in enumerate(self.timeline.active_track_ids)}
        self.timeline.clips.sort(
            key=lambda clip: (order.get(clip.track, 999), clip.timeline_start_us, clip.id)
        )
        self.timeline.title_clips.sort(
            key=lambda title: (
                order.get(title.track, 999),
                title.timeline_start_us,
                title.id,
            )
        )

    def validate(self) -> None:
        seen_ids: set[str] = set()
        previous_end_by_track: dict[int, int] = {}
        previous_clip_by_track: dict[int, object] = {}
        for clip in self.timeline.sorted_clips():
            if clip.id in seen_ids:
                raise TimelineError(
                    "La timeline contient deux clips avec le même identifiant."
                )
            seen_ids.add(clip.id)
            if not self.timeline.has_track(clip.track):
                raise TimelineError(
                    "Ce clip se trouve sur une piste qui n’existe pas."
                )
            if clip.timeline_start_us < 0:
                raise TimelineError("Un clip commence avant le début du montage.")
            if clip.source_in_us < 0 or clip.source_out_us <= clip.source_in_us:
                raise TimelineError(
                    "Les points d’entrée et de sortie d’un clip sont invalides."
                )
            if not MIN_VOLUME_DB <= clip.volume_db <= MAX_VOLUME_DB:
                raise TimelineError("Le volume d’un clip est invalide.")
            if not 25.0 <= clip.speed_percent <= MAX_RENDER_SPEED_PERCENT:
                raise TimelineError("La vitesse d’un clip est invalide.")
            if not 1.0 <= clip.scale_percent <= 400.0:
                raise TimelineError("L’échelle d’un clip est invalide.")
            if not -180.0 <= clip.rotation_degrees <= 180.0:
                raise TimelineError("La rotation d’un clip est invalide.")
            if not 0.0 <= clip.opacity_percent <= 100.0:
                raise TimelineError("L’opacité d’un clip est invalide.")
            if not all(
                0.0 <= value <= 99.0
                for value in (
                    clip.crop_left_percent,
                    clip.crop_right_percent,
                    clip.crop_top_percent,
                    clip.crop_bottom_percent,
                )
            ):
                raise TimelineError("Le recadrage d’un clip est invalide.")
            if (
                clip.crop_left_percent + clip.crop_right_percent > 99.000001
                or clip.crop_top_percent + clip.crop_bottom_percent > 99.000001
            ):
                raise TimelineError("Le recadrage masque toute l’image.")
            if clip.crop_ratio not in CROP_RATIOS:
                raise TimelineError("Le ratio de recadrage est inconnu.")
            for property_name, keyframes in clip.property_keyframes.items():
                if property_name not in ANIMATABLE_PROPERTY_LIMITS:
                    raise TimelineError("Une propriété animée est inconnue.")
                low, high = ANIMATABLE_PROPERTY_LIMITS[property_name]
                previous_keyframe_time = None
                # V0.9.1 : une seule image-clé voisine permise de chaque côté
                # hors du clip (elle garde la forme de la courbe au bord).
                outside_before = sum(1 for k in keyframes if k.time_us < 0)
                outside_after = sum(1 for k in keyframes if k.time_us > clip.duration_us)
                if outside_before > 1 or outside_after > 1:
                    raise TimelineError("La position d’une keyframe est invalide.")
                for keyframe in keyframes:
                    if previous_keyframe_time is not None and keyframe.time_us <= previous_keyframe_time:
                        raise TimelineError("Les keyframes d’un clip sont invalides.")
                    if keyframe.interpolation not in INTERPOLATION_MODES:
                        raise TimelineError(
                            "L’interpolation d’une keyframe est invalide."
                        )
                    if not low <= keyframe.value <= high:
                        raise TimelineError("La valeur d’une keyframe est invalide.")
                    previous_keyframe_time = keyframe.time_us
            fades = (
                clip.video_fade_in_us,
                clip.video_fade_out_us,
                clip.audio_fade_in_us,
                clip.audio_fade_out_us,
            )
            if any(value < 0 or value > clip.duration_us for value in fades):
                raise TimelineError("La durée d’un fondu est invalide.")
            if clip.duration_us < self.MIN_CLIP_DURATION_US:
                raise TimelineError("Un clip est trop court.")
            previous_end = previous_end_by_track.get(clip.track, 0)
            if clip.timeline_start_us < previous_end:
                # V0.18.8 : dire lesquels (Claude devait deviner en découpant).
                previous = previous_clip_by_track.get(clip.track)
                try:
                    label = self.timeline.track_label(clip.track)
                except Exception:  # noqa: BLE001
                    label = str(clip.track)
                raise TimelineError(
                    f"Deux clips se chevauchent sur la piste {label} : "
                    f"{getattr(previous, 'id', '?')} (finit à {previous_end / 1e6:.3f} s) et "
                    f"{clip.id} (commence à {clip.timeline_start_us / 1e6:.3f} s)."
                )
            previous_end_by_track[clip.track] = clip.timeline_end_us
            previous_clip_by_track[clip.track] = clip

        title_ids: set[str] = set()
        previous_title_end_by_track: dict[int, int] = {}
        for title in self.timeline.sorted_title_clips():
            if not title.id or title.id in title_ids or title.id in seen_ids:
                raise TimelineError("La timeline contient un identifiant de titre invalide.")
            title_ids.add(title.id)
            if not self.timeline.is_video_track(title.track):
                raise TimelineError("Un titre se trouve sur une piste non vidéo.")
            if not self.timeline.track_state(title.track).graphic:
                # V0.15.1 : une piste qui porte un titre reste graphique (le
                # bouton G retiré par erreur bloquait toute modification).
                self.timeline.track_state(title.track).graphic = True
            if title.timeline_start_us < 0 or title.duration_us < self.MIN_CLIP_DURATION_US:
                raise TimelineError("La durée ou la position d’un titre est invalide.")
            if not 1.0 <= title.scale_percent <= TITLE_SCALE_MAX_PERCENT:
                raise TimelineError("L’échelle d’un titre est invalide.")
            if not -180.0 <= title.rotation_degrees <= 180.0:
                raise TimelineError("La rotation d’un titre est invalide.")
            if not 0.0 <= title.opacity_percent <= 100.0:
                raise TimelineError("L’opacité d’un titre est invalide.")
            previous_end = previous_title_end_by_track.get(title.track, 0)
            if title.timeline_start_us < previous_end:
                raise TimelineError("Deux titres se chevauchent sur la même piste graphique.")
            previous_title_end_by_track[title.track] = title.timeline_end_us

        # Only prune stale transitions after all clip geometry has validated.
        # Failed moves/trims can therefore roll back without accidentally
        # losing a transition as a side effect of the failed validation.
        clips_by_id = {clip.id: clip for clip in self.timeline.clips}
        valid_transitions: list[TimelineTransition] = []
        seen_cuts: set[tuple[str, str]] = set()
        for transition in self.timeline.transitions:
            left = clips_by_id.get(transition.outgoing_clip_id)
            right = clips_by_id.get(transition.incoming_clip_id)
            cut_key = (transition.outgoing_clip_id, transition.incoming_clip_id)
            if (
                left is None
                or right is None
                or left.track != right.track
                or not self.timeline.is_video_track(left.track)
                or abs(int(right.timeline_start_us) - int(left.timeline_end_us))
                    > self.transition_tolerance_us
                or transition.kind not in TRANSITION_KINDS
                or cut_key in seen_cuts
            ):
                continue
            transition.clamp()
            seen_cuts.add(cut_key)
            valid_transitions.append(transition)
        self.timeline.transitions = valid_transitions

    def _collisions_for(
        self,
        candidate: TimelineClip,
        extra: Iterable[TimelineClip] = (),
        ignore_ids: set[str] | None = None,
    ) -> list[TimelineClip]:
        ignored = ignore_ids or set()
        collisions: list[TimelineClip] = []
        for other in [*self.timeline.clips, *extra]:
            if other.id == candidate.id or other.id in ignored:
                continue
            if other.track != candidate.track:
                continue
            if (
                candidate.timeline_start_us < other.timeline_end_us
                and other.timeline_start_us < candidate.timeline_end_us
            ):
                collisions.append(other)
        return collisions

    def _title_collisions_for(self, candidate: TitleClip) -> list[TitleClip]:
        return [
            other
            for other in self.timeline.title_clips
            if other.id != candidate.id
            and other.track == candidate.track
            and candidate.timeline_start_us < other.timeline_end_us
            and other.timeline_start_us < candidate.timeline_end_us
        ]

    @staticmethod
    def _normalized_removal_ranges(
        ranges_us: Iterable[tuple[int, int]],
        duration_us: int,
    ) -> list[tuple[int, int]]:
        prepared = sorted(
            (
                max(0, min(int(start), int(duration_us))),
                max(0, min(int(end), int(duration_us))),
            )
            for start, end in ranges_us
            if int(end) > int(start)
        )
        merged: list[tuple[int, int]] = []
        for start, end in prepared:
            if end <= start:
                continue
            if merged and start <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end))
            else:
                merged.append((start, end))
        return merged

    @classmethod
    def _normalized_speed_ranges(
        cls,
        ranges_us: Iterable[tuple[int, int]],
        duration_us: int,
        speed_factor: float,
    ) -> list[tuple[int, int]]:
        """Avoid sub-frame clips at range boundaries and after acceleration."""

        merged = cls._normalized_removal_ranges(ranges_us, duration_us)
        prepared: list[tuple[int, int]] = []
        for start, end in merged:
            if start < cls.MIN_CLIP_DURATION_US:
                start = 0
            if duration_us - end < cls.MIN_CLIP_DURATION_US:
                end = duration_us
            if prepared and start - prepared[-1][1] < cls.MIN_CLIP_DURATION_US:
                prepared[-1] = (prepared[-1][0], end)
            else:
                prepared.append((start, end))
        return [
            (start, end)
            for start, end in prepared
            if round((end - start) / max(1.5, speed_factor))
            >= cls.MIN_CLIP_DURATION_US
        ]

    def _required_clip(self, clip_id: str) -> tuple[int, TimelineClip]:
        index = self.timeline.clip_index(clip_id)
        if index < 0:
            raise TimelineError("Le clip sélectionné n’existe plus.")
        return index, self.timeline.clips[index]

    def _ensure_tracks_unlocked(self, tracks: Iterable[int]) -> None:
        locked = [
            track for track in set(tracks) if self.timeline.track_state(track).locked
        ]
        if locked:
            label = ", ".join(self._track_name(track) for track in sorted(locked))
            raise TimelineError(f"Piste verrouillée : {label}.")

    def _normalized_track(self, track: int) -> int:
        value = int(track)
        if not self.timeline.has_track(value):
            raise TimelineError("Cette piste n’existe pas.")
        return value

    @staticmethod
    def _track_name(track: int) -> str:
        number = video_track_number(track)
        if number is not None:
            return f"V{number}"
        if track >= AUDIO_TRACK_FIRST:
            return f"A{track - AUDIO_TRACK_FIRST + 1}"
        return str(track)

    @staticmethod
    def _clip_fades(clip: TimelineClip) -> tuple[int, int, int, int]:
        return (
            clip.video_fade_in_us,
            clip.video_fade_out_us,
            clip.audio_fade_in_us,
            clip.audio_fade_out_us,
        )

    @staticmethod
    def _restore_clip_fades(
        clip: TimelineClip,
        values: tuple[int, int, int, int],
    ) -> None:
        (
            clip.video_fade_in_us,
            clip.video_fade_out_us,
            clip.audio_fade_in_us,
            clip.audio_fade_out_us,
        ) = values


def _slice_property_map(
    clip: TimelineClip,
    property_keyframes: dict[str, list[PropertyKeyframe]],
    start_us: int,
    end_us: int,
) -> dict[str, list[PropertyKeyframe]]:
    result: dict[str, list[PropertyKeyframe]] = {}
    for property_name, keyframes in property_keyframes.items():
        values = slice_property_keyframes(
            property_name,
            keyframes,
            start_us,
            end_us,
            fallback=clip.static_property_value(property_name),
        )
        if values:
            result[property_name] = values
    return result


def _scaled_property_map(
    properties: dict[str, list[PropertyKeyframe]],
    ratio: float,
) -> dict[str, list[PropertyKeyframe]]:
    """Scale sliced keyframe times to the duration of a sped-up segment."""

    return {
        name: [
            PropertyKeyframe(
                time_us=round(keyframe.time_us * ratio),
                value=keyframe.value,
                interpolation=keyframe.interpolation,
            )
            for keyframe in keyframes
        ]
        for name, keyframes in properties.items()
    }
