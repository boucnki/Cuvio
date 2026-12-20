from __future__ import annotations

import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, replace
from copy import deepcopy
from math import ceil, hypot
from pathlib import Path
import threading

from cuvio.services.hardware_profile import SOFTWARE_ONLY_CODECS, decode_hwaccel_arguments
from cuvio.infrastructure.ffmpeg_tools import filter_complex_file_option
from cuvio.core.keyframes import PropertyKeyframe, normalized_property_keyframes
from cuvio.core.models import Project, TimelineClip, TimelineTransition, TitleClip
from cuvio.core.title_animation import (
    duration_us_to_frames,
    time_us_to_frame_index,
)
from cuvio.core.audio_priority import lower_video_audio_suppression_ranges
from cuvio.core.audio_enhancement import (
    append_audio_mix,
    preview_voice_bypassed,
    uses_sidechain_ducking,
    voice_enhancement_filter,
)
from cuvio.core.timecode import us_to_seconds
from cuvio.core.transitions import (
    transition_cut_us,
    transition_input_specs,
    transition_render_window_us,
)
from cuvio.engines.export_engine import ExportEngine, ExportSettings
from cuvio.engines.keyframe_expression import (
    animated_opacity_filters,
    fitted_media_size,
    keyframe_expression,
    property_keyframe_expression,
    zoompan_scale_plan,
)
from cuvio.engines.visual_effects import cropped_source_size
from cuvio.engines.export_engine import _audio_speed_filter
from cuvio.engines.transition_render import append_track_transitions
from cuvio.engines.audio_transition import audio_transition_filters
from cuvio.services.subject_cutout_service import subject_cutout_head
from cuvio.services.stabilization_service import stabilization_filters
from cuvio.services.face_blur_service import face_blur_filters
from cuvio.engines.clip_effect_filters import apply_clip_effects, clip_audio_filters
from cuvio.core.models.media import decoder_arguments
from cuvio.engines.layer_filters import (
    TrackLayers,
    apply_clip_frame_style,
    apply_effects_keeping_alpha,
    chroma_key_filters,
    clip_frame_size,
    scaled_frame_size,
)
from cuvio.engines.source_runs import (
    AudioSegment,
    SourceInput,
    StreamFanout,
    append_audio_lanes,
    group_leader,
    group_select_filters,
    input_arguments,
    plan_source_inputs,
    video_clip_groups,
)
from cuvio.engines.render_plan import (
    TitleLayerInput,
    apply_clip_visual_plan,
    append_title_track_layers,
    overlay_filter,
    static_frame_chain,
    still_working_size,
    visual_plan_is_static,
    rgb_overlay_graph,
    protected_image_size,
    hdr_to_sdr_filters,
    canonical_fps_filter,
)
from cuvio.infrastructure.ffmpeg_tools import FFmpegTools
from cuvio.engines.transition_runtime.shared import shared_transition_runtime
from cuvio.engines.package_transition_renderer import PackageTransitionVideoRenderer
from cuvio.services.still_preview_cache import StillPreviewCache
from cuvio.services.title_texture_cache import (
    TitleTextureCache,
    shared_title_texture_cache,
)


# V0.9.0 (banc de parité lecteur/export) : « fast_bilinear » décalait l'image du
# lecteur d'un demi-pixel vers la gauche et, en sortie RGBA, teintait les gris
# de +2/+3 en rouge et bleu. « bilinear » + arrondi exact + chroma pleine
# résolution donne la même image que l'export, pour un coût identique au
# décodage près (≈ +0,5 ms par image sur un proxy 960x540).
PREVIEW_SCALE_FLAGS = "bilinear+accurate_rnd+full_chroma_int"


@dataclass(frozen=True, slots=True)
class PreparedLiveCommand:
    command: list[str]
    filter_script_path: Path
    width: int
    height: int
    fps_numerator: int
    fps_denominator: int
    sample_rate: int
    timeline_start_us: int
    duration_us: int
    channel_count: int = 2
    bytes_per_sample: int = 2
    pcm_format: str = "s16"
    pixel_format: str = "rgb24"

    @property
    def bytes_per_pixel(self) -> int:
        return 4 if self.pixel_format == "rgba" else 3

    @property
    def frame_size(self) -> int:
        return self.width * self.height * self.bytes_per_pixel


@dataclass(frozen=True, slots=True)
class _VideoInputPlan:
    media_id: str
    source_path: str
    source_start_us: int
    source_end_us: int
    clip_ids: tuple[str, ...]


class LivePreviewService:
    """Builds raw FFmpeg streams starting directly at the playhead."""

    # The monitor is a responsiveness surface, not the export. 480×270 keeps
    # animated crop/zoom graphs comfortably real-time on integrated GPUs and
    # older CPUs while proxies and final exports retain their own quality.
    MAX_WIDTH = 480
    MAX_HEIGHT = 270
    MAX_FPS = 30.0
    # Jump cuts from one rush commonly leave gaps shorter than a few seconds.
    # Decode that source span once rather than starting one decoder per clip.
    VIDEO_INPUT_MERGE_GAP_US = 4_000_000
    PLAYBACK_DIVISORS = {1, 2, 4, 8, 16}

    def __init__(
        self,
        tools: FFmpegTools | None = None,
        title_texture_cache: TitleTextureCache | None = None,
    ) -> None:
        self.tools = tools or FFmpegTools.locate()
        self._resolution_divisor: int | None = None
        # V0.4.5.15: preview and export own the exact same off-screen runtime.
        # The existing FFmpeg graph remains the safe adapter while transitions
        # are migrated node by node in the following iterations.
        self.transition_runtime = shared_transition_runtime()
        cache_root = (
            self.transition_runtime.cache.root.parent / "transition-videos"
            if self.transition_runtime.cache is not None
            else Path(tempfile.gettempdir()) / "cuvio-transition-videos"
        )
        self.package_transition_renderer = PackageTransitionVideoRenderer(
            self.tools, self.transition_runtime, cache_root
        )
        self._bridge_warm_lock = threading.Lock()
        self._bridge_warm_pending: tuple[Project, ExportSettings] | None = None
        self._bridge_warm_thread: threading.Thread | None = None
        self._title_texture_cache = title_texture_cache
        self.still_cache = StillPreviewCache(
            self.tools.ffmpeg, cache_root.parent / "still-previews"
        )

    @property
    def title_texture_cache(self) -> TitleTextureCache:
        if self._title_texture_cache is None:
            self._title_texture_cache = shared_title_texture_cache()
        return self._title_texture_cache

    @property
    def resolution_divisor(self) -> int | None:
        return self._resolution_divisor

    def set_resolution_divisor(self, divisor: int | None) -> bool:
        normalized = None if divisor is None else int(divisor)
        if normalized is not None and normalized not in self.PLAYBACK_DIVISORS:
            raise ValueError("La qualité de lecture demandée n’existe pas.")
        if normalized == self._resolution_divisor:
            return False
        self._resolution_divisor = normalized
        return True

    def resolution_label(self) -> str:
        if self._resolution_divisor is None:
            return "Auto"
        if self._resolution_divisor == 1:
            return "100 %"
        return f"1/{self._resolution_divisor}"

    def render_transition_frame(
        self,
        program,
        frame_a: bytes,
        frame_b: bytes,
        *,
        frame_index: int,
        frame_count: int,
        source_a_identity: str = "",
        source_b_identity: str = "",
        assets: dict | None = None,
    ) -> bytes:
        """Render one V2 RGBA frame through the shared off-screen runtime."""

        return self.transition_runtime.render_frame(
            program,
            frame_a,
            frame_b,
            frame_index=frame_index,
            frame_count=frame_count,
            source_a_identity=source_a_identity,
            source_b_identity=source_b_identity,
            assets=assets,
        )

    def slice_project(
        self,
        project: Project,
        start_us: int,
        end_us: int | None = None,
    ) -> Project:
        start = max(0, min(int(start_us), project.timeline.duration_us))
        end = project.timeline.duration_us
        if end_us is not None:
            end = max(start, min(int(end_us), project.timeline.duration_us))
        # Copy only the clips/media used by this render window. Serializing the
        # entire edit here used to normalize every off-screen keyframe twice.
        sliced = replace(
            project,
            settings=deepcopy(project.settings),
            timeline=replace(
                project.timeline,
                clips=[],
                transitions=[],
                title_clips=[],
                track_states=deepcopy(project.timeline.track_states),
            ),
            media={},
            # Le moniteur dessine les sous-titres séparément, en temps
            # absolu. La signature d'un segment de deux secondes doit rester
            # valable si un mot a changé dans un autre segment.
            subtitles=[deepcopy(cue) for cue in project.subtitles
                       if cue.end_us > start and cue.start_us < end],
            subtitle_languages=[],
        )
        clips: list[TimelineClip] = []
        used_media_ids: set[str] = set()
        sliced_transitions: list[TimelineTransition] = []
        for original_transition in project.timeline.transitions:
            window = transition_render_window_us(project, original_transition)
            if window is None:
                continue
            window_start, window_end = window
            if window_end <= start or window_start >= end:
                continue
            transition = TimelineTransition.from_dict(original_transition.to_dict())
            transition.preview_elapsed_us = max(0, start - window_start)
            transition.preview_origin_us = start
            original_cut = transition_cut_us(project, original_transition)
            if original_cut is not None:
                transition.preview_cut_us = original_cut - start
            sliced_transitions.append(transition)

        for original in project.timeline.sorted_clips():
            overlap_start = max(start, original.timeline_start_us)
            overlap_end = min(end, original.timeline_end_us)
            if overlap_end <= overlap_start:
                continue
            clip = TimelineClip.from_dict(original.to_dict())
            clip.timeline_start_us = overlap_start - start
            if original.is_freeze_frame:
                clip.source_in_us = original.source_in_us
                clip.source_out_us = original.source_out_us
                clip.freeze_source_us = original.freeze_source_us
                clip.freeze_duration_us = overlap_end - overlap_start
            else:
                source_in = original.source_in_us + original.timeline_to_source_offset_us(
                    overlap_start - original.timeline_start_us
                )
                clip.source_in_us = source_in
                clip.source_out_us = source_in + original.timeline_to_source_offset_us(
                    overlap_end - overlap_start
                )
            # V0.9.1 : simple décalage des images-clés (les voisines hors de la
            # fenêtre gardent leur vrai temps). Découper la courbe au début de
            # la lecture « redémarrait » une transition douce : l'aperçu ne
            # suivait plus la même courbe que l'export.
            elapsed = overlap_start - original.timeline_start_us
            clip.property_keyframes = {
                name: values
                for name, keyframes in original.property_keyframes.items()
                if (values := normalized_property_keyframes(
                    name,
                    [PropertyKeyframe(int(k.time_us) - elapsed, float(k.value), k.interpolation)
                     for k in keyframes],
                    overlap_end - overlap_start,
                ))
            }
            clip.keyframe_reserve = {}
            if overlap_start > original.timeline_start_us:
                elapsed_us = overlap_start - original.timeline_start_us
                if 0 < elapsed_us < original.video_fade_in_us:
                    clip.preview_video_fade_in_total_us = original.video_fade_in_us
                    clip.preview_video_fade_in_elapsed_us = elapsed_us
                if 0 < elapsed_us < original.audio_fade_in_us:
                    clip.preview_audio_fade_in_total_us = original.audio_fade_in_us
                    clip.preview_audio_fade_in_elapsed_us = elapsed_us
                clip.video_fade_in_us = 0
                clip.audio_fade_in_us = 0
            clip.clamp_fades()
            clips.append(clip)
            used_media_ids.add(clip.media_id)
        # Active transitions can need a source handle from a clip that is just
        # outside this very short preview window (notably a single-frame seek
        # before a crossfade cut). Keep lightweight shifted carrier clips so
        # the transition graph retains both sides of its cut. Their normal
        # picture lies outside the requested window; only the transition handle
        # decoder is used while needed.
        present_ids = {clip.id for clip in clips}
        source_clips = {clip.id: clip for clip in project.timeline.clips}
        for transition in sliced_transitions:
            for clip_id in (transition.outgoing_clip_id, transition.incoming_clip_id):
                if clip_id in present_ids:
                    continue
                original = source_clips.get(clip_id)
                if original is None:
                    continue
                carrier = TimelineClip.from_dict(original.to_dict())
                carrier.timeline_start_us = original.timeline_start_us - start
                carrier.property_keyframes = {}
                clips.append(carrier)
                present_ids.add(carrier.id)
                used_media_ids.add(carrier.media_id)

        sliced.timeline.clips = clips
        sliced.timeline.transitions = [
            item
            for item in sliced_transitions
            if item.outgoing_clip_id in present_ids and item.incoming_clip_id in present_ids
        ]
        sliced_titles: list[TitleClip] = []
        for original in project.timeline.sorted_title_clips():
            overlap_start = max(start, original.timeline_start_us)
            overlap_end = min(end, original.timeline_end_us)
            if overlap_end <= overlap_start:
                continue
            title = TitleClip.from_dict(original.to_dict())
            title.timeline_start_us = overlap_start - start
            title.duration_us = overlap_end - overlap_start
            title.property_keyframes = original.sliced_property_keyframes(
                overlap_start - original.timeline_start_us,
                overlap_end - original.timeline_start_us,
            )
            title.clamp()
            # Preserve semantic animation time when Play starts in the middle
            # of the title; otherwise an Entry would incorrectly replay.
            title._animation_preview_offset_frames = time_us_to_frame_index(
                overlap_start - original.timeline_start_us,
                project.settings.fps_numerator,
                project.settings.fps_denominator,
            )
            title._animation_preview_source_frames = duration_us_to_frames(
                original.duration_us,
                project.settings.fps_numerator,
                project.settings.fps_denominator,
            )
            sliced_titles.append(title)
        sliced.timeline.title_clips = sliced_titles
        sliced.media = {
            media_id: deepcopy(project.media[media_id])
            for media_id in used_media_ids
            if media_id in project.media
        }
        return sliced

    def preview_settings(self, project: Project) -> ExportSettings:
        if self._resolution_divisor is None:
            max_width, max_height = (
                (self.MAX_HEIGHT, self.MAX_WIDTH)
                if project.settings.height > project.settings.width
                else (self.MAX_WIDTH, self.MAX_HEIGHT)
            )
            width, height = _fit_inside(
                project.settings.width,
                project.settings.height,
                max_width,
                max_height,
            )
        else:
            width, height = _divided_resolution(
                project.settings.width,
                project.settings.height,
                self._resolution_divisor,
            )
        source_fps = (
            project.settings.fps_numerator
            / max(1, project.settings.fps_denominator)
        )
        if source_fps > self.MAX_FPS:
            fps_numerator, fps_denominator = 30, 1
        else:
            fps_numerator = project.settings.fps_numerator
            fps_denominator = project.settings.fps_denominator
        return ExportSettings(
            key="live_preview",
            label="Lecture directe",
            description=(
                f"{self.resolution_label()} • {width}×{height} • "
                "images brutes et audio PCM directs"
            ),
            width=width,
            height=height,
            fps_numerator=fps_numerator,
            fps_denominator=max(1, fps_denominator),
            audio_sample_rate=project.settings.audio_sample_rate,
            preset="ultrafast",
            crf=30,
        )

    def build_video_command(
        self,
        project: Project,
        start_us: int,
        *,
        hardware_decode: bool,
        single_frame: bool = False,
        end_us: int | None = None,
        source_overrides: Mapping[str, str] | None = None,
        cancel_event: threading.Event | None = None,
        pixel_format: str = "rgb24",
        prepare_package_bridges: bool = True,
        use_cached_package_bridges: bool = False,
        transparent_base: bool = False,
        gpu_scale: bool = False,
    ) -> PreparedLiveCommand:
        """…

        ``gpu_scale`` (V0.11.2, lecture seulement) : les originaux lourds sont
        décodés ET réduits par la carte NVIDIA (CUDA + scale_cuda) avant de
        passer au processeur — l'équivalent d'un proxy à la volée.
        """
        self._require_ffmpeg()
        start = max(0, min(int(start_us), project.timeline.duration_us))
        end = project.timeline.duration_us
        if end_us is not None:
            # A transparent layer stream may legitimately continue after its
            # last visible clip so that it can output fully transparent frames
            # for the rest of a lower-track transition window.
            end = (
                max(start, int(end_us))
                if transparent_base
                else max(start, min(int(end_us), project.timeline.duration_us))
            )
        sliced = self.slice_project(project, start, end)
        # V0.12.2 : titres derrière la personne (piste « personne » en haut ;
        # sa visibilité part dans le canal alpha de l'image).
        subject_track = None
        if not transparent_base and str(pixel_format).lower().strip() == "rgba":
            from cuvio.engines.subject_layer import with_subject_layer

            subject_plan = with_subject_layer(sliced)
            sliced, subject_track = subject_plan.project, subject_plan.track
        # Les transitions FFmpeg et les coupes simples ne consultent jamais
        # de vidéo de transition précalculée. Éviter la copie de tout le projet
        # (y compris les autres séquences) à chaque déplacement de la tête.
        from cuvio.core.transition_package import transition_package

        transition_ids = {
            item.id for item in sliced.timeline.transitions
            if transition_package(item.kind) is not None
        }
        package_project = (
            deepcopy(project) if transition_ids and source_overrides else project
        )
        for media_id, source_path in (source_overrides or {}).items():
            if media_id in sliced.media:
                sliced.media[media_id].source_path = str(source_path)
                # A generated proxy is already normalized to SDR.
                sliced.media[media_id].color_primaries = "bt709"
                sliced.media[media_id].color_transfer = "bt709"
                sliced.media[media_id].color_space = "bt709"
                sliced.media[media_id].color_range = "tv"
            if package_project is not project and media_id in package_project.media:
                package_project.media[media_id].source_path = str(source_path)
                package_project.media[media_id].color_primaries = "bt709"
                package_project.media[media_id].color_transfer = "bt709"
                package_project.media[media_id].color_space = "bt709"
                package_project.media[media_id].color_range = "tv"
        if single_frame:
            transition_clip_ids = {
                clip_id
                for transition in sliced.timeline.transitions
                if transition.preview_elapsed_us < transition.duration_us
                for clip_id in (transition.outgoing_clip_id, transition.incoming_clip_id)
            }
            sliced.timeline.clips = [
                clip
                for clip in sliced.timeline.clips
                if (clip.timeline_start_us == 0 and clip.duration_us > 0)
                or clip.id in transition_clip_ids
            ]
            present_ids = {clip.id for clip in sliced.timeline.clips}
            sliced.timeline.transitions = [
                item
                for item in sliced.timeline.transitions
                if item.outgoing_clip_id in present_ids and item.incoming_clip_id in present_ids
            ]
            used_media_ids = {clip.media_id for clip in sliced.timeline.clips}
            sliced.media = {
                media_id: media
                for media_id, media in sliced.media.items()
                if media_id in used_media_ids
            }
        settings = self.preview_settings(project)
        output_pixel_format = str(pixel_format).lower().strip()
        if output_pixel_format not in {"rgb24", "rgba"}:
            raise ValueError(f"Format vidéo brut non pris en charge : {pixel_format}")
        package_videos = (
            self.package_transition_renderer.prepare(
                package_project,
                settings,
                self._render_v2_side_project,
                transition_ids=transition_ids,
                cancel_event=cancel_event,
            )
            if transition_ids and prepare_package_bridges
            else self.package_transition_renderer.cached(
                package_project,
                settings,
                transition_ids=transition_ids,
            )
            if transition_ids and use_cached_package_bridges
            else {}
        )
        heavy_media_ids = {
            media_id
            for media_id, media in sliced.media.items()
            if media_id not in (source_overrides or {})
            and media.has_video
            and not media.is_image
            and media.width * media.height >= 1920 * 1080
        }
        # Une commande par tâche. Les lectures, images fixes et rafales peuvent
        # préparer leurs graphes en parallèle sur la même instance de service.
        gpu_inputs: dict[int, str] = {}
        command, video_input_map, transition_input_map, package_input_map, title_input_map = self._base_video_input_command(
            sliced,
            hardware_decode,
            package_videos,
            heavy_media_ids=heavy_media_ids,
            gpu_scale=gpu_scale,
            gpu_inputs=gpu_inputs,
            window_us=end - start,
        )
        script_text = self._build_video_filter_script(
            sliced,
            settings,
            duration_us=max(0, end - start),
            video_input_map=video_input_map,
            transition_input_map=transition_input_map,
            package_input_map=package_input_map,
            title_input_map=title_input_map,
            output_pixel_format=output_pixel_format,
            transparent_base=transparent_base,
            subject_track=subject_track,
        )
        if gpu_inputs:
            script_text = gpu_scaled_inputs_script(script_text, gpu_inputs)
        script = self._write_filter_script(script_text)
        command.extend(
            [
                filter_complex_file_option(),
                str(script),
                "-map",
                "[vout]",
                "-an",
                "-fps_mode",
                "passthrough",
                "-pix_fmt",
                output_pixel_format,
                "-f",
                "rawvideo",
            ]
        )
        if single_frame:
            command.extend(["-frames:v", "1"])
        command.append("pipe:1")
        return self._prepared(
            command,
            script,
            settings,
            project,
            start,
            duration_us=max(0, end - start),
            pixel_format=output_pixel_format,
        )

    def _base_video_input_command(
        self,
        project: Project,
        hardware_decode: bool,
        package_videos: Mapping[str, Path] | None = None,
        *,
        heavy_media_ids: set[str] | frozenset[str] = frozenset(),
        gpu_scale: bool = False,
        gpu_inputs: dict[int, str] | None = None,
        window_us: int | None = None,
    ) -> tuple[
        list[str],
        dict[str, tuple[int, int]],
        dict[str, int],
        dict[str, int],
        dict[str, TitleLayerInput],
    ]:
        """Build shared clip decoders plus dedicated transition-handle inputs."""

        assert self.tools.ffmpeg
        command = [
            self.tools.ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-threads",
            "2",
            "-filter_complex_threads",
            # V0.11.2 : 4 fils pour le graphe sur un processeur de 8 fils
            # (effets, calques, fond vert) ; 2 sur les petits processeurs.
            str(GRAPH_FILTER_THREADS),
        ]
        # The preview is 480x270.  Auto-sized decoder/filter pools can create
        # dozens of Windows threads before the first frame; two workers are
        # sufficient for the essential graph and substantially cheaper to
        # start.
        plans = self._video_input_plans(project, window_us)
        clip_input_map: dict[str, tuple[int, int]] = {}
        if gpu_inputs is None:
            gpu_inputs = {}
        profile = self.gpu_scale_backend() if gpu_scale and heavy_media_ids else None
        preview = self.preview_settings(project) if profile is not None else None
        by_id = {clip.id: clip for clip in project.timeline.clips}
        for input_index, plan in enumerate(plans):
            media = project.media[plan.media_id]
            heavy = plan.media_id in heavy_media_ids
            if (
                profile is not None
                and heavy
                # V1.10.0 : seulement au-delà du 1080p. Mesuré chez Clément (GTX 1650) :
                # en 1080p la carte met 0,33 à 0,55 s à sortir la 1re image, le
                # processeur 0,14 à 0,22 s, et décode déjà plus de 350 i/s. En 4K la
                # carte reste plus rapide (0,55 s contre 0,74 s, 183 i/s contre 112).
                and media.width * media.height > GPU_SCALE_MIN_PIXELS
                # Mémoire de la carte : au plus 4 décodeurs 4K à la fois.
                and len(gpu_inputs) < 4
                and gpu_scale_eligible(
                    media,
                    [by_id[key] for key in plan.clip_ids],
                    codecs=profile.scale_codecs,
                )
            ):
                from cuvio.services.hardware_profile import (
                    fit_size,
                    hwaccel_arguments,
                    scale_chain,
                )

                command.extend(hwaccel_arguments(profile.scale_backend))
                width, height = fit_size(
                    media.width, media.height, preview.width * 2, preview.height * 2
                )
                rotation = int(media.rotation or 0) % 360
                if rotation:
                    # V0.13.2 : vidéo de téléphone tournée. FFmpeg ne tourne pas
                    # les images restées sur la carte : on réduit l'image telle
                    # qu'enregistrée, puis on la tourne une fois petite.
                    command.append("-noautorotate")
                coded_width, coded_height = (
                    (height, width) if rotation in (90, 270) else (width, height)
                )
                gpu_inputs[input_index] = scale_chain(
                    profile.scale_backend, coded_width, coded_height, profile.scale_template
                ) + gpu_rotation_filters(rotation)
            elif hardware_decode and media.has_video and not media.is_image \
                    and not media.has_alpha and benefits_from_hardware_decode(media):
                command.extend(decode_hwaccel_arguments(media.video_codec))
            if heavy:
                # V0.11.2 : un original 4K décodé par le processeur avec 2
                # fils n'atteint pas 30 i/s ; les autres entrées gardent 2.
                command.extend(["-threads", str(HEAVY_DECODER_THREADS)])
            command.extend(decoder_arguments(media))  # V0.10.9 : alpha
            if media.is_image:
                command.extend(["-i", self._still_input_path(project, plan)])
            else:
                command.extend(
                    [
                        "-ss",
                        _seconds_text(plan.source_start_us),
                        "-t",
                        _seconds_text(plan.source_end_us - plan.source_start_us),
                        "-i",
                        plan.source_path,
                    ]
                )
            for clip_id in plan.clip_ids:
                clip_input_map[clip_id] = (input_index, plan.source_start_us)
        transition_input_map: dict[str, int] = {}
        base_index = len(plans)
        specs = list(transition_input_specs(project))
        for offset, spec in enumerate(specs):
            media = project.media[spec.media_id]
            input_index = base_index + offset
            if hardware_decode and media.has_video and not media.is_image \
                    and not media.has_alpha and benefits_from_hardware_decode(media):
                command.extend(decode_hwaccel_arguments(media.video_codec))
            command.extend(decoder_arguments(media))  # V0.10.9 : alpha
            if media.is_image:
                command.extend(["-i", spec.source_path])
            else:
                command.extend(
                    [
                        "-ss",
                        _seconds_text(spec.source_start_us),
                        "-t",
                        _seconds_text(spec.source_duration_us),
                        "-i",
                        spec.source_path,
                    ]
                )
            transition_input_map[spec.stream_key] = input_index
        package_input_map: dict[str, int] = {}
        package_base = base_index + len(specs)
        for offset, (transition_id, path) in enumerate((package_videos or {}).items()):
            command.extend(["-i", str(path)])
            package_input_map[transition_id] = package_base + offset
        # Titles are intentionally not baked into the low-resolution preview
        # stream. FrameCanvas composites the very same native cached texture at
        # monitor resolution. Baking it into the 480x270 Auto preview and then
        # enlarging the frame made glyphs visibly blocky and also restarted
        # FFmpeg for every small title transform.
        title_input_map: dict[str, TitleLayerInput] = {}
        return command, clip_input_map, transition_input_map, package_input_map, title_input_map

    def _still_input_path(self, project: Project, plan: _VideoInputPlan) -> str:
        """Use a cached copy already scaled to the preview working size."""
        media = project.media[plan.media_id]
        if hdr_to_sdr_filters(media):
            return plan.source_path
        settings = self.preview_settings(project)
        clips = [
            clip for clip in project.timeline.clips if clip.id in set(plan.clip_ids)
        ]
        if not clips:
            return plan.source_path
        sizes = [
            protected_image_size(
                *still_working_size(media, clip, settings.width, settings.height)
            )
            for clip in clips
        ]
        width, height = max(sizes, key=lambda size: size[0] * size[1])
        # Different clip sizes would need different copies; the largest copy
        # is still exact for itself and only a cheap downscale for the others.
        cached = self.still_cache.scaled_source(media, width, height)
        if cached is None:
            return plan.source_path
        return str(cached)

    def _render_v2_side_project(
        self,
        project: Project,
        output: Path,
        settings: ExportSettings,
        cancel_event: threading.Event | None = None,
    ) -> None:
        # Use the dedicated raw RGBA renderer.  Calling _export_staged here
        # encoded H.264/YUV420 (and audio) into a file merely named .nut; on
        # cancellation Windows could also keep that file locked after the
        # temporary directory cleanup had started.
        ExportEngine(self.tools)._render_v2_side_project(
            project, output, settings, cancel_event
        )

    def warm_package_transition_bridges(
        self,
        project: Project,
        *,
        source_overrides: Mapping[str, str] | None = None,
    ) -> None:
        """Queue the newest preview bridge set on one persistent worker.

        This job is deliberately independent from a playback generation:
        pause/seek/play no longer kills useful work or races temporary-file
        cleanup.  New edits replace only the pending snapshot, never the job
        currently closing its FFmpeg processes.
        """
        package_project = deepcopy(project)
        for media_id, source_path in (source_overrides or {}).items():
            asset = package_project.media.get(media_id)
            if asset is None:
                continue
            asset.source_path = str(source_path)
            asset.color_primaries = "bt709"
            asset.color_transfer = "bt709"
            asset.color_space = "bt709"
            asset.color_range = "tv"
        settings = self.preview_settings(project)
        with self._bridge_warm_lock:
            self._bridge_warm_pending = (package_project, settings)
            if self._bridge_warm_thread is not None and self._bridge_warm_thread.is_alive():
                return
            self._bridge_warm_thread = threading.Thread(
                target=self._bridge_warm_loop,
                name="CuvioTransitionWarmup",
                daemon=True,
            )
            self._bridge_warm_thread.start()

    def _bridge_warm_loop(self) -> None:
        while True:
            with self._bridge_warm_lock:
                pending = self._bridge_warm_pending
                self._bridge_warm_pending = None
            if pending is None:
                # Clear the ownership marker while holding the same lock used
                # by producers. This closes the tiny lost-wakeup race where a
                # new request could otherwise observe an alive thread just as
                # it was returning.
                with self._bridge_warm_lock:
                    if self._bridge_warm_pending is not None:
                        continue
                    self._bridge_warm_thread = None
                return
            project, settings = pending
            try:
                prepared = self.package_transition_renderer.prepare(
                    project,
                    settings,
                    self._render_v2_side_project,
                    cancel_event=None,
                )
                from cuvio.services.diagnostic_service import diagnostic_log
                diagnostic_log(
                    "transition_preview_warm_complete",
                    project_id=project.id,
                    transition_count=len(project.timeline.transitions),
                    prepared_count=len(prepared),
                )
            except Exception as exc:
                from cuvio.services.diagnostic_service import diagnostic_log
                diagnostic_log(
                    "transition_preview_warm_failed",
                    level="ERROR",
                    project_id=project.id,
                    error_type=type(exc).__name__,
                    error=str(exc)[-4000:],
                )

    # V0.11.2/V0.11.3 : voie « carte graphique » de la lecture (CUDA, QSV ou
    # D3D11 selon le PC, voir hardware_profile). Désactivée pour la session
    # dès qu'elle échoue une fois (le lecteur repasse alors en voie habituelle).
    gpu_scale_disabled = False
    # V1.7.0 : vidéos sur lesquelles la carte n'a produit aucune image (séance).
    hardware_stalled_media: set[str] = set()

    def gpu_scale_backend(self):
        """Profil matériel si une voie carte est utilisable, sinon None."""

        if LivePreviewService.gpu_scale_disabled or not self.tools.ffmpeg:
            return None
        from cuvio.services.hardware_profile import current_profile

        profile = current_profile(self.tools.ffmpeg)
        return profile if profile.scale_backend else None

    def gpu_scale_available(self) -> bool:
        return self.gpu_scale_backend() is not None

    # V0.9.3 : au plus PREVIEW_MAX_VIDEO_INPUTS décodeurs pour les vidéos ;
    # au-delà, l'écart de regroupement grandit (jusqu'à 15 s de source
    # décodée pour rien, très rapide sur les proxys 960x540).  Avec un
    # décodeur par passage, 50 passages retardaient la 1re image de ~2 s.
    PREVIEW_MAX_VIDEO_INPUTS = 12
    PREVIEW_MAX_MERGE_GAP_US = 15_000_000

    @staticmethod
    def _picture_clips(project: Project, window_us: int | None) -> list[TimelineClip]:
        """Même sélection pour les décodeurs et pour le graphe de composition.

        Un clip hors fenêtre conservé par slice_project décrit une poignée de
        transition. Elle a sa propre entrée courte. Le brancher AUSSI comme
        image normale imposait de décoder tout le plan précédent (split vers
        nullsink), même pour afficher une seule image au milieu de la coupe.
        """
        return [
            clip for clip in project.timeline.sorted_clips()
            if clip.timeline_end_us > 0
            and (window_us is None or clip.timeline_start_us < window_us)
            and project.media[clip.media_id].has_video
            and project.timeline.is_video_track(clip.track)
            and project.timeline.is_video_enabled(clip.track)
        ]

    def _video_input_plans(
        self, project: Project, window_us: int | None = None,
    ) -> list[_VideoInputPlan]:
        clips = self._picture_clips(project, window_us)
        stills = [
            clip for clip in clips
            if clip.is_freeze_frame or project.media[clip.media_id].is_image
        ]
        plans: list[_VideoInputPlan] = []
        for media_id in dict.fromkeys(clip.media_id for clip in stills):
            media_clips = sorted(
                (clip for clip in stills if clip.media_id == media_id),
                key=lambda item: (item.source_in_us, item.source_out_us),
            )
            group: list[TimelineClip] = []
            group_end_us = 0
            for clip in media_clips:
                if (
                    group
                    and clip.source_in_us
                    > group_end_us + self.VIDEO_INPUT_MERGE_GAP_US
                ):
                    plans.append(self._video_plan(project, media_id, group))
                    group = []
                group.append(clip)
                group_end_us = max(group_end_us, clip.source_out_us)
            if group:
                plans.append(self._video_plan(project, media_id, group))
        still_ids = {clip.id for clip in stills}
        slow_ids = {c.id for c in clips if c.speed_percent < 99.999}
        for item in plan_source_inputs(
            project,
            [clip for clip in clips if clip.id not in still_ids],
            merge_gap_us=self.VIDEO_INPUT_MERGE_GAP_US,
            max_shared_inputs=self.PREVIEW_MAX_VIDEO_INPUTS,
            max_merge_gap_us=self.PREVIEW_MAX_MERGE_GAP_US,
        ):
            # V0.10.10 : un clip ralenti a besoin de l'image en cours à son
            # point d'entrée (commencée un peu avant) : 50 ms de marge.
            slow = not slow_ids.isdisjoint(item.clip_ids)
            plans.append(_VideoInputPlan(
                media_id=item.media_id,
                source_path=item.source_path,
                source_start_us=max(0, item.start_us - (50_000 if slow else 0)),
                source_end_us=item.end_us,
                clip_ids=tuple(item.clip_ids),
            ))
        return plans

    @staticmethod
    def _video_plan(
        project: Project,
        media_id: str,
        clips: list[TimelineClip],
    ) -> _VideoInputPlan:
        media = project.media[media_id]
        return _VideoInputPlan(
            media_id=media_id,
            source_path=project.media[media_id].source_path,
            source_start_us=(0 if media.is_image else min(clip.source_in_us for clip in clips)),
            source_end_us=(1 if media.is_image else max(clip.source_out_us for clip in clips)),
            clip_ids=tuple(clip.id for clip in clips),
        )

    def build_audio_command(
        self,
        project: Project,
        start_us: int,
        *,
        sample_rate: int | None = None,
        channel_count: int = 2,
        pcm_format: str = "s16",
        end_us: int | None = None,
    ) -> PreparedLiveCommand:
        self._require_ffmpeg()
        # V0.13.2 : ``end_us`` limite la commande à une fenêtre de lecture.
        sliced = self.slice_project(project, start_us, end_us)
        # slice_project keeps video-only carrier clips around an active
        # transition so its boundary frames can still be drawn.  They must not
        # enter the audio graph: a carrier from the outgoing clip otherwise
        # starts again at t=0 when playback begins just after the cut.
        window_end_us = project.timeline.duration_us if end_us is None else min(
            int(end_us), project.timeline.duration_us)
        audio_window_us = max(0, window_end_us - max(0, int(start_us)))
        sliced.timeline.clips = [
            clip
            for clip in sliced.timeline.clips
            if clip.timeline_end_us > 0 and clip.timeline_start_us < audio_window_us
        ]
        settings = self.preview_settings(project)
        output_sample_rate = max(
            8_000,
            int(sample_rate or settings.audio_sample_rate),
        )
        output_channel_count = max(1, int(channel_count))
        try:
            codec, muxer, bytes_per_sample = _PCM_OUTPUT_FORMATS[pcm_format]
        except KeyError as exc:
            raise ValueError(f"Format PCM inconnu : {pcm_format}") from exc
        audio_inputs = self._audio_input_plan(sliced)
        script = self._write_filter_script(
            self._build_audio_filter_script(sliced, settings, audio_inputs)
        )
        command = self._audio_input_command(audio_inputs)
        command.extend(
            [
                filter_complex_file_option(),
                str(script),
                "-map",
                "[aout]",
                "-vn",
                "-ac",
                str(output_channel_count),
                "-ar",
                str(output_sample_rate),
                "-c:a",
                codec,
                "-f",
                muxer,
                "pipe:1",
            ]
        )
        return self._prepared(
            command,
            script,
            settings,
            project,
            start_us,
            sample_rate=output_sample_rate,
            channel_count=output_channel_count,
            bytes_per_sample=bytes_per_sample,
            pcm_format=pcm_format,
        )

    # V0.9.3 : l'audio de la lecture partage un décodeur entre les clips qui
    # se suivent (au lieu d'une entrée FFmpeg par clip).  Au-delà de
    # AUDIO_MAX_INPUTS décodeurs, l'écart de regroupement est agrandi (sans
    # dépasser AUDIO_MAX_MERGE_GAP_US pour ne pas lire trop de vidéo pour rien).
    AUDIO_MAX_INPUTS = 4
    AUDIO_MAX_MERGE_GAP_US = 30_000_000

    def _audio_clips(self, project: Project) -> list[TimelineClip]:
        return [
            clip
            for clip in project.timeline.sorted_clips()
            if project.media[clip.media_id].has_audio
            and not clip.is_freeze_frame
            and not project.media[clip.media_id].is_image
            and project.timeline.is_audio_enabled(clip.track)
        ]

    def _audio_input_plan(self, project: Project) -> list[SourceInput]:
        return plan_source_inputs(
            project,
            self._audio_clips(project),
            max_shared_inputs=self.AUDIO_MAX_INPUTS,
            max_merge_gap_us=self.AUDIO_MAX_MERGE_GAP_US,
        )

    def _audio_input_command(self, inputs: list[SourceInput]) -> list[str]:
        assert self.tools.ffmpeg
        command = [
            self.tools.ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-threads",
            "2",
        ]
        for item in inputs:
            command.extend(input_arguments(item, _seconds_text))
        return command

    def _build_video_filter_script(
        self,
        project: Project,
        settings: ExportSettings,
        *,
        duration_us: int | None = None,
        video_input_map: Mapping[str, tuple[int, int]] | None = None,
        transition_input_map: Mapping[str, int] | None = None,
        package_input_map: Mapping[str, int] | None = None,
        title_input_map: Mapping[str, TitleLayerInput] | None = None,
        output_pixel_format: str = "rgb24",
        transparent_base: bool = False,
        subject_track: int | None = None,
    ) -> str:
        fps = f"{settings.fps_numerator}/{settings.fps_denominator}"
        minimum_duration_us = round(
            1_000_000 * settings.fps_denominator / settings.fps_numerator
        )
        total = _seconds_text(max(
            project.timeline.duration_us if duration_us is None else duration_us,
            minimum_duration_us,
        ))
        if transparent_base:
            filters = [
                f"color=c=black@0:s={settings.width}x{settings.height}:r={fps}:d={total},"
                "format=rgba[vbase]"
            ]
        else:
            filters = [
                f"color=c=black:s={settings.width}x{settings.height}:r={fps}:d={total},"
                "format=rgba[vbase]"
            ]
        # V0.10.10.1 : un son détaché (fichier vidéo posé sur une piste A) n'a
        # pas d'image à montrer ; avant, son décodeur vidéo restait branché
        # sur un « split » sans sortie et la lecture échouait.
        clips = self._picture_clips(project, duration_us)
        clip_sources: dict[str, tuple[int, int]] = {}
        clips_by_input: dict[int, list[TimelineClip]] = {}
        for fallback_input_index, clip in enumerate(clips):
            source = (
                video_input_map.get(
                    clip.id,
                    (fallback_input_index, clip.source_in_us),
                )
                if video_input_map is not None
                else (fallback_input_index, clip.source_in_us)
            )
            clip_sources[clip.id] = source
        fps_num = int(settings.fps_numerator)
        fps_den = max(1, int(settings.fps_denominator))
        # V0.9.3 : clips identiques bout à bout = une seule chaîne (voir
        # source_runs).  Les clips suivants d'un groupe ne reçoivent pas de
        # sortie de « split » : une sortie inutilisée (nullsink) ferait
        # décoder toutes les entrées à toute vitesse.
        groups_by_track = {
            track: video_clip_groups(
                project,
                sorted(
                    (item for item in clips if item.track == track),
                    key=lambda item: (item.timeline_start_us, item.id),
                ),
                clip_sources,
                fps_num,
                fps_den,
            )
            for track in {item.track for item in clips}
        }
        grouped_followers = {
            item.id
            for groups in groups_by_track.values()
            for group in groups
            for item in group[1:]
        }
        for clip in clips:
            if clip.id in grouped_followers:
                continue
            clips_by_input.setdefault(clip_sources[clip.id][0], []).append(clip)

        # A filter input pad may only be consumed once. Shared decoders are
        # therefore fanned out explicitly, while one-clip inputs stay direct.
        source_labels: dict[str, str] = {}
        for input_index, input_clips in clips_by_input.items():
            if len(input_clips) == 1:
                source_labels[input_clips[0].id] = f"{input_index}:v:0"
                continue
            labels = [
                f"vin{input_index}_{number}"
                for number in range(len(input_clips))
            ]
            filters.append(
                f"[{input_index}:v:0]split={len(labels)}"
                + "".join(f"[{label}]" for label in labels)
            )
            for clip, label in zip(input_clips, labels):
                source_labels[clip.id] = label

        current_video = "vbase"
        video_number = 0
        has_visibility = False

        def grid_frame(value_us: int) -> int:
            return int(round(int(value_us) * fps_num / (1_000_000 * fps_den)))

        for track in project.timeline.video_track_ids:
            if not project.timeline.is_video_enabled(track):
                continue
            # V0.9.0.1 : les clips d'une piste sont mis bout à bout (concat)
            # au lieu d'être superposés un par un. Avec un décodeur partagé
            # (« split »), chaque superposition attendait la première image de
            # son clip : la lecture ne démarrait qu'après avoir décodé tout
            # l'enchaînement jusqu'au dernier clip (24 s et plus sur une vidéo
            # de 2 min coupée). Le concat ne lit que le segment en cours.
            # V0.10.7 : segments regroupés par mode de fusion.
            track_layers = TrackLayers(
                width=settings.width, height=settings.height, fps=fps, prefix="",
            )
            track_cursor = 0
            group_by_leader = {
                group[0].id: group for group in groups_by_track.get(track, [])
            }
            for fallback_input_index, clip in enumerate(clips):
                if clip.track != track:
                    continue
                media = project.media[clip.media_id]
                if not media.has_video:
                    continue
                if clip.id in grouped_followers:
                    continue
                clip_group = group_by_leader.get(clip.id, [clip])
                clip = group_leader(clip_group)
                input_index, input_source_start_us = clip_sources[clip.id]
                input_offset = _seconds_text(
                    max(0, clip.source_in_us - input_source_start_us)
                )
                duration = _seconds_text(clip.duration_us)
                source_duration = _seconds_text(clip.source_duration_us)
                start = _seconds_text(clip.timeline_start_us)
                transform_keyframes = clip.transform_keyframes
                scale = (
                    clip.property_value_at(
                        "scale_percent",
                        clip.timeline_start_us,
                    )
                    / 100.0
                )
                animated_scale = clip.property_changes_over_time("scale_percent")
                animated_transform_canvas = bool(
                    transform_keyframes and (animated_scale or clip.auto_reframe)
                )
                # Position values are stored in project pixels.  Live preview can
                # run at 1/2, 1/4, 1/8... resolution, so X/Y must be converted to
                # preview pixels before FFmpeg composites the clip.  Without this
                # conversion, the rendered media moved farther than the direct-
                # manipulation frame whenever preview quality was below 100 %.
                position_scale_x = settings.width / max(1, project.settings.width)
                position_scale_y = settings.height / max(1, project.settings.height)
                if transform_keyframes:
                    fast_reframe = bool(
                        clip.auto_reframe
                        and min(
                            keyframe.scale_percent
                            for keyframe in transform_keyframes
                        )
                        >= 99.999
                    )
                    if fast_reframe and animated_transform_canvas:
                        base_scale = 1.0
                        zoom_stages = 0
                        scale_expression = keyframe_expression(
                            transform_keyframes,
                            "scale_percent",
                            time_expression="t",
                            value_scale=0.01,
                        )
                    elif animated_transform_canvas:
                        base_scale, scale_expression, zoom_stages = zoompan_scale_plan(
                            transform_keyframes, clip.duration_us
                        )
                    else:
                        base_scale = scale
                        scale_expression = ""
                        zoom_stages = 0
                    position_time = (
                        "t"
                        if fast_reframe
                        else "it" if clip.auto_reframe else f"t-{start}"
                    )
                    position_x_expression = keyframe_expression(
                        transform_keyframes,
                        "position_x",
                        time_expression=position_time,
                        value_scale=position_scale_x,
                    )
                    position_y_expression = keyframe_expression(
                        transform_keyframes,
                        "position_y",
                        time_expression=position_time,
                        value_scale=position_scale_y,
                    )
                else:
                    scale_expression = ""
                    position_x_expression = f"{clip.position_x * position_scale_x:.3f}"
                    position_y_expression = f"{clip.position_y * position_scale_y:.3f}"
                angle = clip.property_value_at(
                    "rotation_degrees",
                    clip.timeline_start_us,
                )
                rotation_keyframes = clip.keyframes_for("rotation_degrees")
                rotation_changes = clip.property_changes_over_time(
                    "rotation_degrees"
                )
                opacity = (
                    clip.property_value_at(
                        "opacity_percent",
                        clip.timeline_start_us,
                    )
                    / 100.0
                )
                is_still = bool(clip.is_freeze_frame or media.is_image)
                # V0.4.7.4 : une image fixe dont le rendu ne dépend pas du
                # temps est entièrement préparée UNE fois (couleur, LUT,
                # recadrage, mise à l'échelle, rotation et opacité fixes) avant
                # le filtre ``loop``.  Auparavant chaque répétition repassait
                # par une mise à l'échelle bicubique pleine résolution, ce qui
                # faisait tomber une simple photo sous 25 i/s en qualité Plein.
                static_still = bool(
                    is_still
                    and not animated_transform_canvas
                    and not rotation_changes
                    and visual_plan_is_static(clip, media)
                )
                if is_still:
                    chain = static_frame_chain(
                        source_labels[clip.id],
                        media,
                        duration_us=clip.duration_us,
                        fps=fps,
                        start_seconds=("0" if media.is_image else input_offset),
                        working_size=(
                            still_working_size(
                                media, clip, settings.width, settings.height
                            )
                            if media.is_image
                            else None
                        ),
                    )
                    if clip.is_freeze_frame and not media.is_image:
                        # V0.8.0: a frozen face stays blurred.
                        faces = face_blur_filters(
                            clip, media, seek_start_us=input_source_start_us,
                            name=f"p{video_number}", preview=True,
                        )
                        if faces:
                            label = f"[{source_labels[clip.id]}]"
                            chain[0] = label + "".join(item + "," for item in faces) + chain[0][len(label):]
                else:
                    # V0.7.0: stabilisation works on source timestamps, so it
                    # sits before trim/speed (same filters as the export).
                    # V0.8.0: face blur first, on the original source frames.
                    faces = face_blur_filters(
                        clip, media,
                        seek_start_us=input_source_start_us,
                        name=f"p{video_number}",
                        preview=True,
                    )
                    # V0.12.0 : détourage (mêmes filtres que l'export).
                    head = subject_cutout_head(
                        filters,
                        f"[{source_labels[clip.id]}]" + "".join(item + "," for item in faces),
                        clip, media, seek_start_us=input_source_start_us,
                        name=f"p{video_number}", preview=True,
                        limit_size=(2 * settings.width, 2 * settings.height),
                    )
                    stabilize = stabilization_filters(
                        clip, media,
                        seek_start_us=input_source_start_us,
                        name=f"p{video_number}",
                        preview=True,
                    )
                    chain = [
                        head
                        + "".join(item + "," for item in stabilize)
                        + (
                            group_select_filters(clip_group, input_source_start_us)
                            if len(clip_group) > 1
                            else (
                                # V0.10.10 : on garde l'image en cours au point
                                # d'entrée (commencée un peu avant) et on date
                                # depuis le vrai point d'entrée. Avant, un clip
                                # ralenti montrait l'image suivante dans le
                                # lecteur quand la lecture partait de son
                                # milieu (une image d'avance sur l'export).
                                f"trim=start={_seconds_text(max(0, clip.source_in_us - input_source_start_us - 50_000))}:"
                                f"end={_seconds_text(clip.source_in_us - input_source_start_us + clip.source_duration_us)}"
                                if clip.speed_percent < 99.999 and not clip.is_freeze_frame
                                else f"trim=start={input_offset}:duration={source_duration}"
                            )
                        ),
                        (
                            f"setpts=(PTS-{input_offset}/TB)/{clip.speed_percent / 100.0:.9f}"
                            if len(clip_group) <= 1 and clip.speed_percent < 99.999
                            else f"setpts=(PTS-STARTPTS)/{clip.speed_percent / 100.0:.9f}"
                        ),
                        # V0.9.0 : calage sur la grille de la séquence dès le
                        # début, pour que les filtres animés (couleur, cadrage
                        # qui suit le sujet) soient évalués aux temps des
                        # images (téléphones ~30,05 i/s), comme dans l'aperçu.
                        canonical_fps_filter(fps),
                    ]
                loop_tail: list[str] = []
                if static_still:
                    loop_at = next(
                        index for index, item in enumerate(chain)
                        if item.startswith("loop=")
                    )
                    chain, loop_tail = chain[:loop_at], chain[loop_at:]
                # V0.10.9 : fond vert, sur l'image source (avant les couleurs).
                # V0.10.9.1 : dans le lecteur, l'image est d'abord réduite à
                # 2x la taille d'aperçu (sans proxy, un 1080p était incrusté
                # en entier : 7 i/s). Le recadrage est en %, rien ne bouge.
                if clip.chroma_enabled and not static_still:
                    chain.append(
                        f"scale=w='min(iw,{2 * settings.width})':"
                        f"h='min(ih,{2 * settings.height})':"
                        "force_original_aspect_ratio=decrease:flags=bilinear"
                    )
                chain.extend(chroma_key_filters(clip))
                chain = apply_clip_visual_plan(
                    filters,
                    chain,
                    clip,
                    media,
                    namespace=f"preview{video_number}",
                )
                chain.append(
                    f"scale={settings.width}:{settings.height}:"
                    "force_original_aspect_ratio=decrease:flags="
                    + ("bicubic" if is_still else PREVIEW_SCALE_FLAGS)
                )
                # V0.10.0 : pile d'effets (même fonction que l'export).
                chain = apply_effects_keeping_alpha(
                    filters, chain, clip, media, apply_effects=apply_clip_effects,
                    out_width=settings.width, out_height=settings.height,
                    namespace=f"pfx{video_number}",
                    fps=settings.fps_numerator / max(1, settings.fps_denominator),
                )
                # V0.10.7 : bordure et coins arrondis (même fonction que
                # l'export). Échelle animée : sur l'image entière, ici ; sinon
                # après la réduction, sur l'image finale (voir plus bas).
                def frame_style(chain, final_scale=None):
                    style_w, style_h = clip_frame_size(
                        clip, media, settings.width, settings.height
                    )
                    if final_scale is not None:
                        style_w, style_h = scaled_frame_size(style_w, style_h, final_scale)
                    return apply_clip_frame_style(
                        filters, chain, clip, width=style_w, height=style_h,
                        namespace=f"play{video_number}",
                        fps=settings.fps_numerator / max(1, settings.fps_denominator),
                    )

                if clip.has_frame_style and animated_transform_canvas:
                    chain = frame_style(chain)
                if static_still:
                    if abs(scale - 1.0) > 0.000001:
                        chain.append(
                            f"scale='max(2,trunc(iw*{scale:.6f}/2)*2)':"
                            f"'max(2,trunc(ih*{scale:.6f}/2)*2)':"
                            "flags=bicubic"
                        )
                    if clip.has_frame_style and not animated_transform_canvas:
                        chain = frame_style(chain, scale)
                    chain.append("format=rgba")
                    if abs(angle) > 0.000001:
                        angle_expression = f"{angle:.6f}*PI/180"
                        chain.append(
                            f"rotate={angle_expression}:"
                            f"ow='ceil(rotw({angle_expression})/2)*2':"
                            f"oh='ceil(roth({angle_expression})/2)*2':c=black@0"
                        )
                    if (
                        not clip.property_changes_over_time("opacity_percent")
                        and abs(opacity - 1.0) > 0.000001
                    ):
                        chain.append(f"colorchannelmixer=aa={opacity:.6f}")
                    chain.extend(loop_tail)
                if animated_transform_canvas:
                    chain.append("format=rgba")
                    if abs(base_scale - 1.0) > 0.000001:
                        chain.append(
                            f"scale='max(2,trunc(iw*{base_scale:.9f}/2)*2)':"
                            f"'max(2,trunc(ih*{base_scale:.9f}/2)*2)':"
                            "flags=bilinear"
                        )
                    chain.append(
                        f"pad={settings.width}:{settings.height}:"
                        "(ow-iw)/2:(oh-ih)/2:color=black@0"
                    )
                    if fast_reframe:
                        chain.append(
                            "scale="
                            f"w='max({settings.width},trunc(iw*({scale_expression})/2)*2)':"
                            f"h='max({settings.height},trunc(ih*({scale_expression})/2)*2)':"
                            "eval=frame:flags=bilinear"
                        )
                        chain.append(
                            f"crop={settings.width}:{settings.height}:"
                            "x='clip((iw-ow)/2+"
                            f"({position_x_expression})*({scale_expression}),0,iw-ow)':"
                            "y='clip((ih-oh)/2+"
                            f"({position_y_expression})*({scale_expression})+"
                            "(0.08*oh),0,ih-oh)'"
                        )
                    for stage in range(zoom_stages):
                        if clip.auto_reframe and stage == 0:
                            crop_x = (
                                "clip(iw/2-(iw/zoom/2)+"
                                f"({position_x_expression}),0,iw-iw/zoom)"
                            )
                            crop_y = (
                                "clip(ih/2-(ih/zoom/2)+"
                                f"({position_y_expression})+(0.08*ih/zoom),"
                                "0,ih-ih/zoom)"
                            )
                        else:
                            crop_x = "iw/2-(iw/zoom/2)"
                            crop_y = "ih/2-(ih/zoom/2)"
                        chain.append(
                            f"zoompan=z='{scale_expression}':x='{crop_x}':y='{crop_y}':"
                            f"d=1:s={settings.width}x{settings.height}:fps={fps}"
                        )
                    if clip.auto_reframe:
                        position_x_expression = "0"
                        position_y_expression = "0"
                elif abs(scale - 1.0) > 0.000001 and not static_still:
                    chain.append(
                        f"scale='max(2,trunc(iw*{scale:.6f}/2)*2)':"
                        f"'max(2,trunc(ih*{scale:.6f}/2)*2)':"
                        "flags=bilinear"
                    )
                if clip.has_frame_style and not animated_transform_canvas and not static_still:
                    chain = frame_style(chain, scale)
                # Framesync considers a finite overlay at EOF while consuming
                # its final timestamp. Pad the source by one frame, then trim
                # it back to the half-open clip interval. This exposes the real
                # last source frame without leaking or duplicating it in the
                # resulting timeline.
                chain.extend([
                    "setsar=1",
                    canonical_fps_filter(fps),
                    "tpad=stop_mode=clone:stop=1",
                    f"trim=duration={duration}",
                    "format=rgba",
                ])
                if animated_transform_canvas:
                    rotation_width = settings.width
                    rotation_height = settings.height
                else:
                    cropped_width, cropped_height = cropped_source_size(
                        clip,
                        media.width,
                        media.height,
                    )
                    rotation_width, rotation_height = fitted_media_size(
                        cropped_width,
                        cropped_height,
                        settings.width,
                        settings.height,
                        scale=scale,
                    )
                if rotation_changes:
                    rotation_expression = property_keyframe_expression(
                        rotation_keyframes,
                        time_expression="t",
                    )
                    # An animated rotation needs a stable output canvas because
                    # FFmpeg evaluates rotate's output size only once.  A
                    # diagonal square keeps every angle visible without
                    # enlarging the actual media.  The transparent margin is
                    # centred, so position stays identical to the monitor.
                    rotation_canvas = max(
                        2,
                        int(
                            ceil(
                                hypot(rotation_width, rotation_height) / 2.0
                            )
                            * 2
                        ),
                    )
                    chain.append(
                        "rotate='("
                        + rotation_expression
                        + f")*PI/180':ow={rotation_canvas}:"
                        f"oh={rotation_canvas}:c=black@0"
                    )
                elif abs(angle) > 0.000001 and not static_still:
                    angle_expression = f"{angle:.6f}*PI/180"
                    chain.append(
                        f"rotate={angle_expression}:"
                        f"ow='ceil(rotw({angle_expression})/2)*2':"
                        f"oh='ceil(roth({angle_expression})/2)*2':c=black@0"
                    )
                opacity_keyframes = clip.keyframes_for("opacity_percent")
                if clip.property_changes_over_time("opacity_percent"):
                    chain.extend(
                        animated_opacity_filters(
                            opacity_keyframes,
                            duration_us=clip.duration_us,
                            instance_name=f"opacity{video_number}",
                        )
                    )
                elif abs(opacity - 1.0) > 0.000001 and not static_still:
                    chain.append(f"colorchannelmixer=aa={opacity:.6f}")
                fades = _video_fade_filters(clip)
                if fades:
                    chain.extend(fades.removeprefix(",").split(","))
                chain.append(f"setpts=PTS+{start}/TB[cv{video_number}]")
                filters.append(",".join(chain))
                first_frame = grid_frame(clip.timeline_start_us)
                last_frame = grid_frame(clip.timeline_end_us)
                if first_frame > track_cursor:
                    track_cursor = first_frame
                frame_count = last_frame - track_cursor
                if frame_count > 0:
                    # Toile transparente de la durée du clip, aux temps de la
                    # séquence : les expressions de position restent les mêmes.
                    filters.append(
                        f"color=c=black@0:s={settings.width}x{settings.height}:r={fps},"
                        f"format=rgba,trim=end_frame={last_frame - first_frame},"
                        f"setpts=PTS+{start}/TB[can{video_number}]"
                    )
                    filters.append(overlay_filter(
                        f"can{video_number}",
                        f"cv{video_number}",
                        f"seg{video_number}",
                        position_x_expression,
                        position_y_expression,
                        repeat_last=True,
                    ))
                    skip = max(0, track_cursor - first_frame)
                    filters.append(
                        f"[seg{video_number}]"
                        + (f"trim=start_frame={skip}," if skip else "")
                        + f"setpts=PTS-STARTPTS,setsar=1[segl{video_number}]"
                    )
                    track_layers.add(
                        filters, f"segl{video_number}", clip.blend_mode,
                        track_cursor, last_frame,
                    )
                    track_cursor = last_frame
                else:
                    filters.append(f"[cv{video_number}]nullsink")
                video_number += 1
            if not track_layers.empty:
                visibility = "subjvis" if track == subject_track else None
                current_video = track_layers.compose(filters, current_video, track,
                                                     visibility_label=visibility)
                if visibility:
                    has_visibility = True
            current_video, transition_count = append_track_transitions(
                filters,
                current_video,
                project,
                track=track,
                width=settings.width,
                height=settings.height,
                fps=fps,
                transition_input_indices=dict(transition_input_map or {}),
                package_input_indices=dict(package_input_map or {}),
                namespace_prefix=f"p{track}_",
                preview=True,
            )
            video_number += transition_count
        current_video, title_count = append_title_track_layers(
            filters,
            current_video,
            project,
            track=None,
            output_width=settings.width,
            output_height=settings.height,
            fps=fps,
            title_inputs=dict(title_input_map or {}),
            namespace="titles_",
        )
        video_number += title_count
        if has_visibility and output_pixel_format == "rgba":
            filters.append(f"[{current_video}]format=rgba[subjbase]")
            filters.append("[subjbase][subjvis]alphamerge=eof_action=pass,format=rgba[vout]")
        else:
            filters.append(f"[{current_video}]format={output_pixel_format}[vout]")
        return rgb_overlay_graph(";\n".join(filters) + "\n")

    def _build_audio_filter_script(
        self,
        project: Project,
        settings: ExportSettings,
        inputs: list[SourceInput] | None = None,
    ) -> str:
        total = _seconds_text(project.timeline.duration_us)
        filters = [
            f"anullsrc=r={settings.audio_sample_rate}:cl=stereo,"
            f"atrim=duration={total},asetpts=PTS-STARTPTS[abase]"
        ]
        if inputs is None:
            inputs = self._audio_input_plan(project)
        clip_input = {
            clip_id: (index, item.start_us)
            for index, item in enumerate(inputs)
            for clip_id in item.clip_ids
        }
        fanout = StreamFanout("a")
        segments: list[AudioSegment] = []
        for clip in self._audio_clips(project):
            if clip.id not in clip_input:
                continue
            input_index, input_start_us = clip_input[clip.id]
            source_offset = _seconds_text(max(0, clip.source_in_us - input_start_us))
            source_duration = _seconds_text(clip.source_duration_us)
            volume_filter = _clip_volume_filter(clip)
            voice = bool(clip.voice_enhancement_enabled and not clip.muted)
            enhancement = (
                voice_enhancement_filter(clip)
                if voice and not preview_voice_bypassed(clip) else "")
            segments.append(AudioSegment(
                clip=clip,
                voice=voice,
                chain=(
                    f"[{fanout.take(input_index)}]atrim=start={source_offset}:"
                    f"duration={source_duration},"
                    f"asetpts=PTS-STARTPTS,{_audio_speed_filter(clip.speed_percent, clip.preserve_pitch, settings.audio_sample_rate)},"
                    f"aresample={settings.audio_sample_rate},"
                    "aformat=sample_fmts=s16:"
                    f"sample_rates={settings.audio_sample_rate}:channel_layouts=stereo,"
                    f"{volume_filter}{enhancement}{clip_audio_filters(clip)}"
                    f"{_audio_fade_filters(clip)}"
                    f"{audio_transition_filters(project, clip)}"
                    f"{_audio_priority_filter(project, clip)}"
                ),
            ))
        voice_inputs, voice_keys, background_inputs = append_audio_lanes(
            filters,
            segments,
            sample_rate=settings.audio_sample_rate,
            sample_format="s16",
        )
        filters.extend(fanout.lines())
        append_audio_mix(
            filters,
            voice_inputs=voice_inputs,
            voice_keys=voice_keys,
            background_inputs=background_inputs,
            total_duration=total,
            final_filter=",aformat=sample_fmts=s16:channel_layouts=stereo",
            sidechain=uses_sidechain_ducking(project.timeline.clips),
        )
        return ";\n".join(filters) + "\n"

    def _prepared(
        self,
        command: list[str],
        script: Path,
        settings: ExportSettings,
        project: Project,
        start_us: int,
        duration_us: int | None = None,
        sample_rate: int | None = None,
        channel_count: int = 2,
        bytes_per_sample: int = 2,
        pcm_format: str = "s16",
        pixel_format: str = "rgb24",
    ) -> PreparedLiveCommand:
        start = max(0, min(int(start_us), project.timeline.duration_us))
        return PreparedLiveCommand(
            command=command,
            filter_script_path=script,
            width=settings.width,
            height=settings.height,
            fps_numerator=settings.fps_numerator,
            fps_denominator=settings.fps_denominator,
            sample_rate=int(sample_rate or settings.audio_sample_rate),
            timeline_start_us=start,
            duration_us=(
                max(0, project.timeline.duration_us - start)
                if duration_us is None
                else max(0, int(duration_us))
            ),
            channel_count=max(1, int(channel_count)),
            bytes_per_sample=max(1, int(bytes_per_sample)),
            pcm_format=str(pcm_format),
            pixel_format=str(pixel_format),
        )

    def _require_ffmpeg(self) -> None:
        if not self.tools.ffmpeg:
            raise RuntimeError(
                "FFmpeg est introuvable. Relancez INSTALLER_CUVIO.bat."
            )

    @staticmethod
    def _write_filter_script(content: str) -> Path:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            suffix=".ffscript",
            prefix="cutdeck_live_",
            delete=False,
        ) as handle:
            handle.write(content)
            return Path(handle.name)


# V0.11.2 : fils de décodage pour un original lourd (4K de téléphone).
import os as _os

HEAVY_DECODER_THREADS = max(2, min(6, (_os.cpu_count() or 4) // 2))
GRAPH_FILTER_THREADS = max(2, min(4, (_os.cpu_count() or 4) // 2))

def benefits_from_hardware_decode(media) -> bool:
    """V1.3.0 : la carte ne décode en lecture que les vidéos qui en ont besoin.

    Chaque saut de la tête de lecture relance FFmpeg ; « -hwaccel auto » réveille alors la
    carte (jusqu'à plusieurs secondes sur un portable à deux cartes) pour une image de
    480x270. Chez Clément, une vidéo 640x360 mettait 1,3 à 6 s à réapparaître après un
    saut. Jusqu'au 1080p H.264, le processeur décode tout de suite ; au-delà, ou en
    HEVC/AV1 dès le 1080p, la carte reste utile."""

    pixels = int(getattr(media, "width", 0) or 0) * int(getattr(media, "height", 0) or 0)
    codec = str(getattr(media, "video_codec", "") or "").lower()
    if codec in SOFTWARE_ONLY_CODECS:
        return False  # V1.7.0 : AV1 lu par le processeur (dav1d), jamais par la carte
    if pixels > 1920 * 1088:
        return True
    return codec in {"hevc", "h265"} and pixels >= 1920 * 1080


GPU_SCALE_MIN_PIXELS = 1920 * 1088


def gpu_scale_eligible(media, clips, *, codecs=("h264", "hevc", "h265", "vp9")) -> bool:
    """Original lisible et réductible par la carte sans changer l'image."""

    codec = (media.video_codec or "").casefold()
    if codec not in set(codecs) or media.is_image or media.has_alpha:
        return False
    if int(media.rotation or 0) % 360 not in (0, 90, 180, 270) or hdr_to_sdr_filters(media):
        return False  # HDR : voie habituelle (V0.13.2 : rotations de téléphone gérées)
    for clip in clips:
        # Analyses faites en pixels de la source : on garde la voie habituelle.
        if clip.face_blur_key or clip.stabilize_mode or clip.auto_reframe:
            return False
    return True


def gpu_rotation_filters(rotation: int | None) -> str:
    """Rotation d'affichage appliquée après le rapatriement (images réduites).

    Même sens que la rotation automatique de FFmpeg : une vidéo marquée
    -90° (``media.rotation`` = 270, téléphone tenu droit) tourne dans le sens
    horaire."""

    return {
        90: ",transpose=cclock",
        180: ",hflip,vflip",
        270: ",transpose=clock",
    }.get(int(rotation or 0) % 360, "")


def gpu_scaled_inputs_script(script: str, chains: dict[int, str]) -> str:
    """Insère, pour chaque entrée décodée par la carte, sa réduction sur la carte.

    Les filtres suivants reçoivent une image de 2x la taille de l'aperçu (comme
    un proxy) au lieu de la 4K : le transfert vers le processeur et la
    réduction coûtent bien moins.
    """

    lines = []
    for index in sorted(chains):
        script = script.replace(f"[{index}:v:0]", f"[gpu{index}]")
        lines.append(f"[{index}:v:0]{chains[index]}[gpu{index}];")
    return "\n".join(lines) + "\n" + script


def _seconds_text(value_us: int) -> str:
    return f"{us_to_seconds(value_us):.6f}"


_PCM_OUTPUT_FORMATS: dict[str, tuple[str, str, int]] = {
    "u8": ("pcm_u8", "u8", 1),
    "s16": ("pcm_s16le", "s16le", 2),
    "s32": ("pcm_s32le", "s32le", 4),
    "f32": ("pcm_f32le", "f32le", 4),
}


def _video_fade_filters(clip: TimelineClip) -> str:
    filters: list[str] = []
    if (
        clip.preview_video_fade_in_total_us > 0
        and clip.preview_video_fade_in_elapsed_us > 0
    ):
        elapsed = _seconds_text(clip.preview_video_fade_in_elapsed_us)
        total = _seconds_text(clip.preview_video_fade_in_total_us)
        # Preserve the exact fade gain when live playback starts in the middle
        # of an existing fade. Shift timestamps only around the fade filter,
        # then restore the sliced timeline origin for all following filters.
        # V0.11.1 : décalage arrondi à l'image (setpts tronque : 1.333333/TB
        # = 39,99999 donnait 39, l'aller-retour décalait l'image d'une image).
        filters.extend(
            [
                f"setpts=PTS+round({elapsed}/TB)",
                f"fade=t=in:st=0:d={total}:alpha=1",
                f"setpts=PTS-round({elapsed}/TB)",
            ]
        )
    elif clip.video_fade_in_us > 0:
        filters.append(
            f"fade=t=in:st=0:d={_seconds_text(clip.video_fade_in_us)}:alpha=1"
        )
    if clip.video_fade_out_us > 0:
        start = max(0, clip.duration_us - clip.video_fade_out_us)
        filters.append(
            "fade=t=out:"
            f"st={_seconds_text(start)}:"
            f"d={_seconds_text(clip.video_fade_out_us)}:alpha=1"
        )
    return "" if not filters else "," + ",".join(filters)


def _audio_fade_filters(clip: TimelineClip) -> str:
    filters: list[str] = []
    if (
        clip.preview_audio_fade_in_total_us > 0
        and clip.preview_audio_fade_in_elapsed_us > 0
    ):
        elapsed = _seconds_text(clip.preview_audio_fade_in_elapsed_us)
        total = _seconds_text(clip.preview_audio_fade_in_total_us)
        filters.extend(
            [
                f"asetpts=PTS+round({elapsed}/TB)",
                f"afade=t=in:st=0:d={total}",
                f"asetpts=PTS-round({elapsed}/TB)",
            ]
        )
    elif clip.audio_fade_in_us > 0:
        filters.append(
            f"afade=t=in:st=0:d={_seconds_text(clip.audio_fade_in_us)}"
        )
    if clip.audio_fade_out_us > 0:
        start = max(0, clip.duration_us - clip.audio_fade_out_us)
        filters.append(
            "afade=t=out:"
            f"st={_seconds_text(start)}:"
            f"d={_seconds_text(clip.audio_fade_out_us)}"
        )
    return "" if not filters else "," + ",".join(filters)


def _clip_volume_filter(clip: TimelineClip) -> str:
    if clip.muted:
        return "volume=0"
    keyframes = clip.keyframes_for("volume_db")
    if not keyframes:
        return "volume=0" if clip.volume_db <= -60.0 else f"volume={clip.volume_db:.3f}dB"
    expression = property_keyframe_expression(keyframes, time_expression="t")
    return (
        "volume='if(lte(("
        + expression
        + "),-60),0,pow(10,("
        + expression
        + ")/20))':eval=frame"
    )


def _audio_priority_filter(project: Project, clip: TimelineClip) -> str:
    ranges = lower_video_audio_suppression_ranges(project, clip)
    if not ranges:
        return ""
    overlaps = "+".join(
        "between(t," + _seconds_text(start) + "," + _seconds_text(end) + ")"
        for start, end in ranges
    )
    return f",volume='if(gt({overlaps},0),0,1)':eval=frame"


def _fit_inside(
    width: int,
    height: int,
    max_width: int,
    max_height: int,
) -> tuple[int, int]:
    width = max(2, int(width))
    height = max(2, int(height))
    ratio = min(1.0, max_width / width, max_height / height)
    fitted_width = max(2, int(width * ratio) // 2 * 2)
    fitted_height = max(2, int(height * ratio) // 2 * 2)
    return fitted_width, fitted_height


def _divided_resolution(width: int, height: int, divisor: int) -> tuple[int, int]:
    divisor = max(1, int(divisor))
    divided_width = max(2, int(width) // divisor)
    divided_height = max(2, int(height) // divisor)
    return max(2, divided_width // 2 * 2), max(2, divided_height // 2 * 2)
