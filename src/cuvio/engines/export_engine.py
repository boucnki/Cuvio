from __future__ import annotations

import contextlib
import subprocess
import tempfile
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace
from math import ceil, hypot
from pathlib import Path
from uuid import uuid4

from cuvio.services.hardware_profile import decode_hwaccel_arguments
from cuvio.infrastructure.ffmpeg_tools import filter_complex_file_option
from cuvio.core.exceptions import ExportError
from cuvio.core.audio_priority import lower_video_audio_suppression_ranges
from cuvio.core.audio_enhancement import (
    append_audio_mix,
    uses_sidechain_ducking,
    voice_enhancement_filter,
)
from cuvio.core.models import Project, TimelineClip
from cuvio.core.models.clip import MAX_RENDER_SPEED_PERCENT
from cuvio.core.timecode import us_to_seconds
from cuvio.core.transitions import transition_input_specs
from cuvio.engines.keyframe_expression import (
    animated_opacity_filters,
    fitted_media_size,
    keyframe_expression,
    property_keyframe_expression,
    zoompan_scale_plan,
)
from cuvio.engines.visual_effects import cropped_source_size
from cuvio.engines.transition_render import append_track_transitions
from cuvio.engines.transition_runtime.shared import shared_transition_runtime
from cuvio.engines.package_transition_renderer import PackageTransitionVideoRenderer
from cuvio.engines.audio_transition import audio_transition_filters
from cuvio.services.subject_cutout_service import subject_cutout_head
from cuvio.services.stabilization_service import stabilization_filters
from cuvio.services.face_blur_service import face_blur_filters
from cuvio.engines.render_plan import (
    TitleLayerInput,
    apply_clip_visual_plan,
    append_title_track_layers,
    overlay_filter,
    static_frame_chain,
    visual_plan_is_static,
    _TIME_DEPENDENT_EXPRESSION,
    still_working_size,
    canonical_fps_filter,
    renderable_titles,
)
from cuvio.engines.subtitle_render import renderable_subtitle_titles
from cuvio.core.models.media import decoder_arguments
from cuvio.engines.layer_filters import (
    TrackLayers,
    apply_clip_frame_style,
    apply_effects_keeping_alpha,
    chroma_key_filters,
    clip_frame_size,
    clip_keeps_alpha,
    scaled_frame_size,
)
from cuvio.engines.clip_effect_filters import apply_clip_effects, clip_audio_filters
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
from cuvio.engines.export_presets import (
    audio_arguments as _preset_audio_arguments,
    container_arguments as _preset_container_arguments,
    is_hardware_encoder,
    pixel_format as _preset_pixel_format,
    software_fallback,
    video_encoder_arguments as _preset_video_arguments,
)
from cuvio.infrastructure.ffmpeg_tools import HIDDEN_PROCESS_FLAGS, FFmpegTools
from cuvio.services.diagnostic_service import diagnostic_log
from cuvio.services.title_texture_cache import (
    TitleTextureCache,
    TitleTextureDescriptor,
    shared_title_texture_cache,
)
from cuvio.services.subtitle_track_cache import (
    SubtitleTrackRenderError,
    SubtitleTrackVideoCache,
)

ProgressCallback = Callable[[int, str], None]


@dataclass(frozen=True, slots=True)
class ExportResult:
    output_path: Path
    duration_us: int


@dataclass(frozen=True, slots=True)
class ExportSettings:
    key: str
    label: str
    description: str
    width: int
    height: int
    fps_numerator: int
    fps_denominator: int
    audio_sample_rate: int
    preset: str
    crf: int = 20
    # V0.6.0 — richer exports.  ``width``/``height`` are the size at which the
    # montage is drawn; ``output_*`` the final picture (0 = same).
    output_width: int = 0
    output_height: int = 0
    fit_mode: str = "contain"
    range_start_us: int = 0
    range_end_us: int = 0  # 0 = whole timeline
    container: str = "mp4"
    video_codec: str = "h264"
    video_encoder: str = "libx264"
    quality: str = "high"
    audio_codec: str = "aac"
    audio_bitrate: str = "192k"
    target_bitrate_kbps: int = 0
    target_size_mb: float = 0.0
    # V0.8.2: fichier sendcmd du cadre qui suit le visage (mode "follow").
    follow_command_file: str = ""

    @property
    def final_width(self) -> int:
        return self.output_width or self.width

    @property
    def final_height(self) -> int:
        return self.output_height or self.height

    @property
    def has_range(self) -> bool:
        return self.range_end_us > self.range_start_us

    @property
    def audio_only(self) -> bool:
        return self.video_codec == "none"

    @property
    def video_only(self) -> bool:
        """GIF and still image: no sound in the file."""

        return self.video_codec in ("gif", "image")

    def duration_us(self, project: Project) -> int:
        if self.has_range:
            return self.range_end_us - self.range_start_us
        return project.timeline.duration_us


def export_profiles(project: Project) -> list[ExportSettings]:
    settings = project.settings
    quick_width, quick_height = _fit_inside_1080p(settings.width, settings.height)
    fps = _fps_text(settings.fps_numerator, settings.fps_denominator)
    profiles = [
        ExportSettings(
            key="fast_1080p",
            label="Rapide 1080p — recommandé",
            description=(
                f"{quick_width}×{quick_height} • {fps} i/s • bon équilibre pour le web"
            ),
            width=quick_width,
            height=quick_height,
            fps_numerator=settings.fps_numerator,
            fps_denominator=settings.fps_denominator,
            audio_sample_rate=settings.audio_sample_rate,
            preset="veryfast",
            crf=20,
        ),
        ExportSettings(
            key="fast_source",
            label="Rapide — résolution du projet",
            description=(
                f"{settings.width}×{settings.height} • {fps} i/s • "
                "fichier plus volumineux"
            ),
            width=settings.width,
            height=settings.height,
            fps_numerator=settings.fps_numerator,
            fps_denominator=settings.fps_denominator,
            audio_sample_rate=settings.audio_sample_rate,
            preset="veryfast",
            crf=20,
        ),
        ExportSettings(
            key="quality_source",
            label="Qualité maximale — plus lent",
            description=(
                f"{settings.width}×{settings.height} • {fps} i/s • "
                "compression plus poussée"
            ),
            width=settings.width,
            height=settings.height,
            fps_numerator=settings.fps_numerator,
            fps_denominator=settings.fps_denominator,
            audio_sample_rate=settings.audio_sample_rate,
            preset="medium",
            crf=20,
        ),
    ]
    if quick_width == settings.width and quick_height == settings.height:
        profiles[0] = replace(profiles[0], label="Rapide — recommandé")
        del profiles[1]
    return profiles


def _missing_media(project, used: set[str], cancel_event=None, wait_s: float = 15.0) -> list:
    """V0.18.5 : un disque externe en veille met plusieurs secondes à répondre
    (chez Clément : « Médias introuvables », puis le même export marche 12 s
    plus tard). On lui laisse le temps de se réveiller avant d'abandonner."""

    import time

    from cuvio.core.models.media import forget_online_cache

    deadline = time.monotonic() + wait_s
    while True:
        forget_online_cache()
        missing = [asset for asset in project.media.values()
                   if asset.id in used and not Path(asset.source_path).is_file()]
        # Seulement pour un disque désigné par une lettre (Windows) : un fichier
        # vraiment supprimé n'attend pas sous Linux / dans les tests.
        sleeping = [a for a in missing if Path(a.source_path).drive
                    and Path(Path(a.source_path).anchor).exists()]
        if not sleeping or time.monotonic() >= deadline:
            return missing
        if cancel_event is not None and cancel_event.is_set():
            return missing
        diagnostic_log("export_waiting_for_media", missing=[a.filename for a in missing][:10])
        time.sleep(1.0)


class ExportEngine:
    """Builds a deterministic FFmpeg render from the timeline model."""

    def __init__(
        self,
        tools: FFmpegTools | None = None,
        title_texture_cache: TitleTextureCache | None = None,
    ) -> None:
        self.tools = tools or FFmpegTools.locate()
        self._process: subprocess.Popen[str] | None = None
        # V0.6.1: background exports (queue) run below normal priority so
        # editing and playback stay fluid on Windows.
        self.low_priority = False
        # V0.11.3 : décodage par la carte pendant un export (activé par export()).
        self.hardware_decode = False
        self.hardware_decode_used = False
        self._gpu_backend = ""
        # V0.16.2 : décodeurs matériels par FFmpeg (4 pour un export d'un bloc ;
        # moins par morceau : 3 morceaux x 7 décodeurs 4K saturaient la carte)
        # et fils par décodeur logiciel lourd (0 = automatique).
        self.hardware_inputs_per_job = 4
        self.decoder_threads = 0
        # V0.12.6 : export en morceaux parallèles (file d'exports seulement).
        self.parallel_segments = False
        # V0.15.1 : écart de source sous lequel deux clips partagent un
        # décodeur (4 s ; 1 s dans les morceaux courts de l'export parallèle :
        # au-delà, décoder le passage sauté coûte plus qu'un nouveau décodeur).
        from cuvio.engines.source_runs import DEFAULT_MERGE_GAP_US

        self.merge_gap_us = DEFAULT_MERGE_GAP_US
        self._parallel_processes: list[subprocess.Popen[str]] = []
        # Clips dont l'échelle est animée dans le montage entier : un morceau
        # où elle est fixe garde le même rendu (zoompan), sans saut d'un pixel.
        self._force_animated_scale: frozenset[str] = frozenset()
        self.transition_runtime = shared_transition_runtime()
        cache_root = (
            self.transition_runtime.cache.root.parent / "transition-videos"
            if self.transition_runtime.cache is not None
            else Path(tempfile.gettempdir()) / "cuvio-transition-videos"
        )
        self.package_transition_renderer = PackageTransitionVideoRenderer(
            self.tools, self.transition_runtime, cache_root
        )
        self._package_transition_videos: dict[str, Path] = {}
        self._title_texture_cache = title_texture_cache
        self._subtitle_track_video: Path | None = None
        self.subtitle_track_cache = SubtitleTrackVideoCache(
            cache_root.parent / "subtitle-tracks"
        )

    @property
    def title_texture_cache(self) -> TitleTextureCache:
        if self._title_texture_cache is None:
            self._title_texture_cache = shared_title_texture_cache()
        return self._title_texture_cache

    def _title_descriptors(self, project: Project) -> list[tuple[str, TitleTextureDescriptor]]:
        return [
            (title.id, self.title_texture_cache.descriptor(title, project.settings))
            for title in renderable_titles(project)
        ]

    def _subtitle_descriptors(
        self, project: Project
    ) -> list[tuple[str, TitleTextureDescriptor]]:
        return [
            (layer.id, self.title_texture_cache.descriptor(layer, project.settings))
            for layer in renderable_subtitle_titles(project)
        ]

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
        """Render the exact same V2 frame as live preview."""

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

    def export(
        self,
        project: Project,
        output_path: str | Path,
        progress_callback: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
        settings: ExportSettings | None = None,
    ) -> ExportResult:
        output = Path(output_path).expanduser().resolve()
        if any(asset.path.resolve() == output for asset in project.media.values()):
            raise ExportError("L’export ne peut pas remplacer un média source du projet.")
        temporary = output.with_name(f".{output.stem}.{uuid4().hex}.partial{output.suffix or '.mp4'}")
        def progress(percent: int, message: str) -> None:
            if progress_callback:
                progress_callback(min(99, percent), message if percent < 100 else "Finalisation…")
        try:
            try:
                self.hardware_decode = True
                self._worker_cap = None
                self.hardware_decode_used = False
                started = time.monotonic()
                try:
                    result = self._export_staged(
                        project, temporary, progress, cancel_event, settings
                    )
                except ExportError as first:
                    cancelled = cancel_event is not None and cancel_event.is_set()
                    if cancelled or not self.hardware_decode_used:
                        raise
                    # V0.11.3 : la carte n'a pas su décoder : sans elle.
                    diagnostic_log(
                        "export_hardware_decode_fallback", level="WARNING",
                        error=str(first)[-600:],
                    )
                    temporary.unlink(missing_ok=True)
                    progress(0, "Décodage par la carte indisponible : processeur…")
                    self.hardware_decode = False
                    result = self._export_staged(
                        project, temporary, progress, cancel_event, settings
                    )
                diagnostic_log(
                    "export_timing",
                    elapsed_s=round(time.monotonic() - started, 1),
                    media_duration_s=round(getattr(result, "duration_us", 0) / 1e6, 1),
                    encoder=getattr(settings, "video_encoder", None),
                    hardware_decode=self.hardware_decode_used,
                )
            except ExportError as exc:
                cancelled = cancel_event is not None and cancel_event.is_set()
                if (
                    cancelled
                    or settings is None
                    or not is_hardware_encoder(settings.video_encoder)
                ):
                    raise
                # V0.6.0: the graphics card refused (driver, busy, size):
                # the processor takes over, same settings otherwise.
                diagnostic_log(
                    "export_hardware_fallback",
                    level="WARNING",
                    encoder=settings.video_encoder,
                    error=str(exc)[-600:],
                )
                temporary.unlink(missing_ok=True)
                progress(0, "Carte graphique indisponible : encodage par le processeur…")
                settings = software_fallback(settings)
                self.hardware_decode = False
                result = self._export_staged(
                    project, temporary, progress, cancel_event, settings
                )
            if cancel_event and cancel_event.is_set():
                raise ExportError("Export annulé.")
            temporary.replace(output)
            diagnostic_log("export_published", output=str(output), size_bytes=output.stat().st_size)
            if progress_callback:
                progress_callback(100, "Export terminé")
            return ExportResult(output_path=output, duration_us=result.duration_us)
        except OSError as exc:
            raise ExportError(f"Impossible de finaliser l’export : {exc}") from exc
        finally:
            self.hardware_decode = False
            temporary.unlink(missing_ok=True)

    def _export_staged(
        self,
        project: Project,
        output_path: str | Path,
        progress_callback: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
        settings: ExportSettings | None = None,
    ) -> ExportResult:
        if not project.timeline.clips:
            raise ExportError("La timeline est vide.")
        if not self.tools.ffmpeg:
            raise ExportError(
                "FFmpeg est introuvable. Relancez l’installateur Cuvio."
            )

        output = Path(output_path).expanduser().resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        # V0.13.11 : seuls les médias posés dans le montage comptent ; un média
        # manquant resté dans la bibliothèque n'empêche plus l'export.
        used = {clip.media_id for clip in project.timeline.clips}
        missing = _missing_media(project, used, cancel_event)
        if missing:
            drives = sorted({Path(a.source_path).drive for a in missing if Path(a.source_path).drive})
            hint = (f" (le disque {', '.join(drives)} est-il branché ? Il était peut-être "
                    "en veille : relance l'export)") if drives else ""
            raise ExportError("Médias introuvables" + hint + " : "
                              + ", ".join(a.filename for a in missing))

        export_settings = settings or export_profiles(project)[0]
        # V0.12.6 : morceaux calculés en parallèle quand c'est possible.
        if self.parallel_segments:
            from cuvio.engines.segment_export import parallel_workers, plan_segments

            segments = plan_segments(project, export_settings, parallel_workers())
            if segments:
                try:
                    try:
                        try:
                            return self._export_segmented(
                                project, output, export_settings, segments,
                                progress_callback, cancel_event,
                            )
                        except MemoryError:
                            # V0.18.10 : mémoire pleine (sous-titres 1080x1920 en
                            # parallèle) : on réessaie avec moins de morceaux à la
                            # fois, carte conservée, au lieu de tout refaire sans elle
                            # (19 min au lieu de 3 chez Clément).
                            diagnostic_log("export_memory_retry", level="WARNING",
                                           workers=getattr(self, "_worker_cap", None))
                            self._worker_cap = 2
                            output.unlink(missing_ok=True)
                            return self._export_segmented(
                                project, output, export_settings, segments,
                                progress_callback, cancel_event,
                            )
                    except ExportError:
                        raise
                    except Exception as exc:  # noqa: BLE001
                        # V0.18.2 : une erreur inattendue (sans message chez Clément)
                        # passe par le même chemin de secours qu'un échec de FFmpeg.
                        import traceback

                        diagnostic_log("export_segments_unexpected", level="ERROR",
                                       error=repr(exc),
                                       traceback=traceback.format_exc()[-6000:])
                        raise ExportError(
                            f"Erreur interne pendant l’export en morceaux "
                            f"({type(exc).__name__} {exc})") from exc
                except ExportError as exc:
                    if cancel_event is not None and cancel_event.is_set():
                        raise
                    diagnostic_log("export_segments_fallback", level="WARNING",
                                   error=str(exc)[-2500:],
                                   hardware=bool(self.hardware_decode_used))
                    output.unlink(missing_ok=True)
                    if self.hardware_decode and self.hardware_decode_used:
                        # V0.16.2 : la carte a échoué : export() relance les
                        # morceaux sans elle. Avant, on retombait sur un export
                        # d'un seul bloc AVEC la carte (18 min perdues chez Clément).
                        raise
                    if progress_callback:
                        progress_callback(0, "Export en un seul morceau…")
        # V0.9.3.2 : une plage n'oblige plus à calculer tout ce qui la précède.
        from cuvio.engines.range_project import range_window

        original_range = (export_settings.range_start_us, export_settings.range_end_us)
        project, export_settings = range_window(project, export_settings)
        if (export_settings.range_start_us, export_settings.range_end_us) != original_range:
            diagnostic_log(
                "export_range_window",
                range_us=list(original_range),
                clips=len(project.timeline.clips),
            )
        # V0.12.2 : titres derrière la personne (piste « personne » en haut).
        from cuvio.engines.subject_layer import with_subject_layer

        subject_plan = with_subject_layer(project)
        project = subject_plan.project
        self._subject_track = subject_plan.track
        self._behind_title_ids = subject_plan.behind_title_ids
        if subject_plan.track is not None:
            diagnostic_log("export_subject_layer", titles=sorted(subject_plan.behind_title_ids),
                           clips=sum(1 for c in project.timeline.clips if c.track == subject_plan.track))
        if export_settings.fit_mode == "follow" and not export_settings.audio_only:
            export_settings = self._prepare_face_follow(
                project, export_settings, progress_callback, cancel_event
            )
        if export_settings.audio_only:
            return self._export_audio_only(
                project, output, export_settings, progress_callback, cancel_event
            )
        self._package_transition_videos = self.package_transition_renderer.prepare(
            project,
            export_settings,
            self._render_v2_side_project,
            cancel_event=cancel_event,
        )
        track = project.subtitle_track
        if progress_callback and project.subtitles and track.burn_in and track.visible:
            progress_callback(0, "Préparation de la piste de sous-titres…")
        try:
            self._subtitle_track_video = self.subtitle_track_cache.prepare(
                project,
                self.title_texture_cache,
                self.tools.ffmpeg,
                cancel_event=cancel_event,
            )
        except SubtitleTrackRenderError as exc:
            raise ExportError(str(exc)) from exc
        if any(
            any(
                clip.property_changes_over_time(name)
                for name in ("position_x", "position_y", "scale_percent")
            )
            for clip in project.timeline.clips
        ):
            return self._export_keyframed(
                project,
                output,
                export_settings,
                progress_callback,
                cancel_event,
            )
        filter_script = self._build_filter_script(project, export_settings)
        if export_settings.video_only:
            filter_script = _filter_stream_script(filter_script, "video")
        script_path = self._write_filter_script(filter_script)
        export_duration = export_settings.duration_us(project)
        command = self._build_command(project, output, script_path, export_settings)
        log_tail: deque[str] = deque(maxlen=30)
        if progress_callback:
            progress_callback(0, f"Préparation • {export_settings.label}")
        diagnostic_log(
            "export_start",
            output=str(output),
            settings={
                "profile": export_settings.key,
                "resolution": [export_settings.width, export_settings.height],
                "fps": [
                    export_settings.fps_numerator,
                    export_settings.fps_denominator,
                ],
                "sample_rate": export_settings.audio_sample_rate,
                "preset": export_settings.preset,
                "crf": export_settings.crf,
                "output": [export_settings.final_width, export_settings.final_height],
                "fit": export_settings.fit_mode,
                "range_us": [export_settings.range_start_us, export_settings.range_end_us],
                "codec": export_settings.video_codec,
                "encoder": export_settings.video_encoder,
                "container": export_settings.container,
                "quality": export_settings.quality,
                "audio": [export_settings.audio_codec, export_settings.audio_bitrate],
                "target_kbps": export_settings.target_bitrate_kbps,
            },
            command=command,
        )

        try:
            priority_flags = (
                getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
                if export_settings.key == "composite_preview" or self.low_priority
                else 0
            )
            self._process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=HIDDEN_PROCESS_FLAGS | priority_flags,
            )
            assert self._process.stdout is not None
            for raw_line in self._process.stdout:
                line = raw_line.strip()
                if line:
                    log_tail.append(line)
                if cancel_event and cancel_event.is_set():
                    self.cancel()
                    output.unlink(missing_ok=True)
                    raise ExportError("Export annulé.")
                if line.startswith("out_time_us="):
                    current_us = _safe_int(line.partition("=")[2])
                    percent = min(
                        99,
                        round(current_us * 100 / max(1, export_duration)),
                    )
                    if progress_callback:
                        progress_callback(percent, f"Encodage… {percent} %")

            return_code = self._process.wait()
            if cancel_event and cancel_event.is_set():
                output.unlink(missing_ok=True)
                raise ExportError("Export annulé.")
            if return_code != 0 or not output.is_file():
                output.unlink(missing_ok=True)
                details = (
                    "\n".join(log_tail) or f"FFmpeg a retourné le code {return_code}."
                )
                diagnostic_log(
                    "export_ffmpeg_error",
                    level="ERROR",
                    output=str(output),
                    return_code=return_code,
                    details=details,
                )
                raise ExportError(f"L’export a échoué.\n\n{details}")
            if progress_callback:
                progress_callback(100, "Export terminé")
            diagnostic_log(
                "export_complete",
                output=str(output),
                size_bytes=output.stat().st_size,
                duration_us=export_duration,
            )
            return ExportResult(
                output_path=output, duration_us=export_duration
            )
        except OSError as exc:
            output.unlink(missing_ok=True)
            diagnostic_log(
                "export_os_error",
                level="ERROR",
                output=str(output),
                error=str(exc),
            )
            raise ExportError(f"Impossible de lancer FFmpeg : {exc}") from exc
        finally:
            if self._process and self._process.stdout:
                self._process.stdout.close()
            self._process = None
            Path(script_path).unlink(missing_ok=True)

    def _prepare_face_follow(
        self,
        project: Project,
        settings: ExportSettings,
        progress_callback: ProgressCallback | None,
        cancel_event: threading.Event | None,
    ) -> ExportSettings:
        """V0.8.2: trajectoire du cadre vertical (échec = recadrage au centre)."""

        from cuvio.services.face_follow_service import prepare_follow

        if progress_callback:
            progress_callback(0, "Analyse des visages pour le recadrage…")
        try:
            target = prepare_follow(project, settings, cancel_event=cancel_event)
        except Exception as exc:  # noqa: BLE001 - l'export ne doit pas échouer pour ça
            if cancel_event is not None and cancel_event.is_set():
                raise ExportError("Export annulé.") from exc
            diagnostic_log("face_follow_error", level="ERROR", error=repr(exc)[-400:])
            target = ""
        return replace(settings, follow_command_file=target)

    def _export_keyframed(
        self,
        project: Project,
        output: Path,
        settings: ExportSettings,
        progress_callback: ProgressCallback | None,
        cancel_event: threading.Event | None,
    ) -> ExportResult:
        """Render animated video and audio independently, then mux them.

        FFmpeg's zoom filter can starve an audio branch when both are evaluated
        in the same complex graph. Two deterministic passes keep animated
        previews/exports fast and avoid changing audio timing.
        """

        combined = self._build_filter_script(project, settings)
        video_script = _filter_stream_script(combined, "video")
        audio_script = _limited_audio(_filter_stream_script(combined, "audio"))
        duration = settings.duration_us(project)
        gif = settings.video_only
        if progress_callback:
            progress_callback(0, "Préparation des keyframes…")
        diagnostic_log(
            "export_keyframes_start",
            output=str(output),
            resolution=[settings.width, settings.height],
            output_size=[settings.final_width, settings.final_height],
            encoder=settings.video_encoder,
        )
        try:
            with tempfile.TemporaryDirectory(prefix="cutdeck_keyframes_", ignore_cleanup_errors=True) as directory:
                root = Path(directory)
                video_filters = root / "video.ffscript"
                audio_filters = root / "audio.ffscript"
                video_filters.write_text(video_script, encoding="utf-8")
                audio_filters.write_text(audio_script, encoding="utf-8")
                # Intermediate files accept every codec (Matroska).
                video_path = output if gif else root / "video.mkv"
                audio_path = root / "audio.mka"

                inputs = self._input_arguments(project)
                video_command = [
                    self.tools.ffmpeg,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-y",
                    *inputs,
                    filter_complex_file_option(),
                    str(video_filters),
                    "-map",
                    "[vout]",
                    "-an",
                    *_video_arguments(settings),
                    *(_preset_container_arguments(settings) if gif else []),
                    "-progress",
                    "pipe:1",
                    "-nostats",
                    str(video_path),
                ]
                self._run_stage(
                    video_command,
                    video_path,
                    duration,
                    progress_callback,
                    cancel_event,
                    0,
                    100 if gif else 75,
                    "Animation vidéo",
                )
                if not gif:
                    audio_command = [
                        self.tools.ffmpeg,
                        "-hide_banner",
                        "-loglevel",
                        "error",
                        "-y",
                        *inputs,
                        filter_complex_file_option(),
                        str(audio_filters),
                        "-map",
                        "[aout]",
                        "-vn",
                        *_audio_arguments(settings),
                        "-progress",
                        "pipe:1",
                        "-nostats",
                        str(audio_path),
                    ]
                    self._run_stage(
                        audio_command,
                        audio_path,
                        duration,
                        progress_callback,
                        cancel_event,
                        75,
                        95,
                        "Mixage audio",
                    )

                    mux_command = [
                        self.tools.ffmpeg,
                        "-hide_banner",
                        "-loglevel",
                        "error",
                        "-y",
                        "-i",
                        str(video_path),
                        "-i",
                        str(audio_path),
                        "-map",
                        "0:v:0",
                        "-map",
                        "1:a:0",
                        "-c",
                        "copy",
                        *(["-tag:v", "hvc1"] if settings.video_codec == "hevc"
                          and settings.container in ("mp4", "mov") else []),
                        *_preset_container_arguments(settings),
                        "-shortest",
                        "-progress",
                        "pipe:1",
                        "-nostats",
                        str(output),
                    ]
                    self._run_stage(
                        mux_command,
                        output,
                        duration,
                        progress_callback,
                        cancel_event,
                        95,
                        100,
                        "Assemblage final",
                    )
        except (OSError, ExportError):
            output.unlink(missing_ok=True)
            raise
        finally:
            self._process = None

        if progress_callback:
            progress_callback(100, "Export terminé")
        diagnostic_log(
            "export_complete",
            output=str(output),
            size_bytes=output.stat().st_size,
            duration_us=duration,
            keyframes=True,
        )
        return ExportResult(output_path=output, duration_us=duration)

    def _export_audio_only(
        self,
        project: Project,
        output: Path,
        settings: ExportSettings,
        progress_callback: ProgressCallback | None,
        cancel_event: threading.Event | None,
    ) -> ExportResult:
        """MP3 / WAV / AAC of the montage sound (V0.6.0)."""

        duration = settings.duration_us(project)
        audio_script = _limited_audio(self._build_audio_filter_script(project, settings))
        script_path = Path(self._write_filter_script(audio_script))
        command = [
            self.tools.ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            *self._input_arguments(project, include_titles=False, audio_only=True),
            filter_complex_file_option(),
            str(script_path),
            "-map",
            "[aout]",
            "-vn",
            *_audio_arguments(settings),
            *_preset_container_arguments(settings),
            "-progress",
            "pipe:1",
            "-nostats",
            str(output),
        ]
        diagnostic_log(
            "export_start",
            output=str(output),
            settings={
                "profile": settings.key,
                "codec": "audio",
                "audio": [settings.audio_codec, settings.audio_bitrate],
                "container": settings.container,
                "range_us": [settings.range_start_us, settings.range_end_us],
            },
            command=command,
        )
        try:
            self._run_stage(
                command, output, duration, progress_callback, cancel_event,
                0, 100, "Export audio",
            )
        except (OSError, ExportError):
            output.unlink(missing_ok=True)
            raise
        finally:
            self._process = None
            script_path.unlink(missing_ok=True)
        if progress_callback:
            progress_callback(100, "Export terminé")
        diagnostic_log(
            "export_complete", output=str(output),
            size_bytes=output.stat().st_size, duration_us=duration, audio_only=True,
        )
        return ExportResult(output_path=output, duration_us=duration)

    def _export_segmented(
        self,
        project: Project,
        output: Path,
        settings: ExportSettings,
        segments: list[tuple[int, int]],
        progress_callback: ProgressCallback | None,
        cancel_event: threading.Event | None,
    ) -> ExportResult:
        """V0.12.6 : vidéo en morceaux parallèles, son en un passage, collage."""

        from cuvio.engines.segment_export import segment_project
        from cuvio.engines.subject_layer import with_subject_layer

        duration = settings.duration_us(project)
        fps_num = max(1, int(settings.fps_numerator))
        fps_den = max(1, int(settings.fps_denominator))
        started = time.monotonic()
        if progress_callback:
            progress_callback(0, f"Préparation de {len(segments)} morceaux…")
        self._force_animated_scale = frozenset(
            clip.id for clip in project.timeline.clips
            if clip.property_changes_over_time("scale_percent")
        )
        merge_gap = self.merge_gap_us
        self.merge_gap_us = min(merge_gap, SEGMENT_MERGE_GAP_US)
        try:
            return self._export_segmented_run(
                project, output, settings, segments, progress_callback, cancel_event,
                duration, fps_num, fps_den, started,
            )
        finally:
            self._force_animated_scale = frozenset()
            self.merge_gap_us = merge_gap

    def _export_segmented_run(
        self, project, output, settings, segments, progress_callback, cancel_event,
        duration, fps_num, fps_den, started,
    ) -> ExportResult:
        import os

        from cuvio.engines.segment_export import parallel_workers, segment_project
        from cuvio.engines.subject_layer import with_subject_layer

        workers = parallel_workers()
        cap = getattr(self, "_worker_cap", None)
        if cap:
            workers = max(1, min(workers, int(cap)))
        limit = self._parallel_limit(settings, workers)
        video_jobs = max(1, limit - 1)
        saved_budget = (self.hardware_inputs_per_job, self.decoder_threads)
        # V0.16.2 : budget de la carte. Chaque décodeur 4K prend de la mémoire
        # vidéo : 3 morceaux x 7 décodeurs faisaient échouer l'export chez
        # Clément (« Cannot allocate memory »). 6 décodeurs matériels en tout.
        forced = os.environ.get("CUVIO_EXPORT_CARTE_ENTREES", "").strip()
        budget = 4 if self._is_4k(settings) else 6      # V0.18.3 : décodeurs 4K
        self.hardware_inputs_per_job = (
            max(0, min(4, int(forced))) if forced.isdigit() else max(1, budget // video_jobs))
        self.decoder_threads = max(2, (os.cpu_count() or 4) // video_jobs)
        try:
            with tempfile.TemporaryDirectory(prefix="cutdeck_morceaux_", ignore_cleanup_errors=True) as directory:
                root = Path(directory)
                suffix = ".mkv" if settings.container == "mkv" else ".mp4"
                feed = _JobFeed(total_us=sum(b - a for a, b in segments))
                parts: list[Path] = []
                audio_path = root / ("son.mka" if settings.container == "mkv" else "son.m4a")
                audio_script = root / "son.ffscript"
                audio_project = _audible_project(project)
                audio_script.write_text(
                    _limited_audio(self._build_audio_filter_script(audio_project, settings)),
                    encoding="utf-8")
                feed.add(_Job([
                    self.tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                    *self._input_arguments(audio_project, include_titles=False, audio_only=True),
                    filter_complex_file_option(), str(audio_script),
                    "-map", "[aout]", "-vn", *_audio_arguments(settings),
                    "-progress", "pipe:1", "-nostats", str(audio_path),
                ], audio_path, 0, None, "son"))
                diagnostic_log(
                    "export_segments_start", output=str(output),
                    segments=[[a, b] for a, b in segments],
                    encoder=settings.video_encoder,
                    resolution=[settings.width, settings.height],
                    jobs=len(segments) + 1, parallel=limit,
                    card_inputs_per_job=self.hardware_inputs_per_job,
                    decoder_threads=self.decoder_threads,
                    hardware=bool(self.hardware_decode),
                )
                # L'encodage démarre pendant que les morceaux suivants se
                # préparent (sous-titres incrustés : 75 s d'attente avant).
                runner = threading.Thread(
                    target=self._run_job_feed,
                    args=(feed, progress_callback, cancel_event, 0, 96,
                          "Encodage en parallèle", limit),
                    name="CuvioExportMorceaux", daemon=True)
                runner.start()
                try:
                    for index, (start_us, end_us) in enumerate(segments):
                        if feed.error is not None or (
                                cancel_event is not None and cancel_event.is_set()):
                            break
                        part = segment_project(project, start_us, end_us)
                        part_settings = replace(
                            settings, range_start_us=0, range_end_us=end_us - start_us)
                        plan = with_subject_layer(part)
                        part = plan.project
                        self._subject_track = plan.track
                        self._behind_title_ids = plan.behind_title_ids
                        self._package_transition_videos = {}
                        try:
                            # V0.16.2 : pas de ménage du cache pendant l'export :
                            # il supprimait les pistes des morceaux encore en
                            # cours d'encodage (WinError 32 chez Clément).
                            self._subtitle_track_video = self.subtitle_track_cache.prepare(
                                part, self.title_texture_cache, self.tools.ffmpeg,
                                cancel_event=cancel_event, prune=False,
                            )
                        except SubtitleTrackRenderError as exc:
                            raise ExportError(str(exc)) from exc
                        script = _filter_stream_script(
                            self._build_filter_script(part, part_settings), "video")
                        # Tous les morceaux en plage « TV » : le collage garde les
                        # réglages du premier (un morceau avec détourage sortait en
                        # plage complète : couleurs délavées dans les suivants).
                        script = script.replace("[vout]", "[vout_plage]")
                        script = (script.rstrip().rstrip(";")
                                  + ";\n[vout_plage]scale=out_range=tv[vout]\n")
                        frames = _grid_frame(end_us - start_us, fps_num, fps_den)
                        path = root / f"morceau{index}{suffix}"

                        def command(inputs: list[str], script_file: Path) -> list[str]:
                            return [
                                self.tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                                *inputs,
                                filter_complex_file_option(), str(script_file),
                                "-map", "[vout]", "-an",
                                *_video_arguments(settings),
                                "-frames:v", str(frames),
                                "-progress", "pipe:1", "-nostats", str(path),
                            ]

                        plain_script = root / f"video{index}.ffscript"
                        plain_script.write_text(script, encoding="utf-8")
                        software = command(self._input_arguments(part, software=True),
                                           plain_script)
                        if not self.hardware_decode or feed.card_disabled:
                            job = _Job(software, path, end_us - start_us, None,
                                       f"morceau {index}")
                            job.software = True
                            feed.add(job)
                        else:
                            gpu_plan = self._gpu_export_plan(part, settings)
                            card_script = plain_script
                            if gpu_plan:
                                from cuvio.services.live_preview_service import (
                                    gpu_scaled_inputs_script,
                                )

                                card_script = root / f"video{index}_carte.ffscript"
                                card_script.write_text(
                                    gpu_scaled_inputs_script(script, gpu_plan), encoding="utf-8")
                            first = command(
                                self._input_arguments(part, gpu_plan=gpu_plan), card_script)
                            feed.add(_Job(first, path, end_us - start_us,
                                          software if first != software else None,
                                          f"morceau {index}"))
                        parts.append(path)
                finally:
                    self._subtitle_track_video = None
                    feed.close()
                    runner.join()
                with contextlib.suppress(Exception):
                    self.subtitle_track_cache.prune(limit=max(6, len(segments) + 2))
                if feed.error is not None:
                    raise feed.error
                if cancel_event is not None and cancel_event.is_set():
                    raise ExportError("Export annulé.")
                diagnostic_log("export_segments_timing", **feed.report())
                listing = root / "morceaux.txt"
                listing.write_text(
                    "".join("file '" + str(p).replace("\\", "/").replace("'", "'\\''") + "'\n"
                            for p in parts),
                    encoding="utf-8",
                )
                mux_command = [
                    self.tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "concat", "-safe", "0", "-i", str(listing),
                    "-i", str(audio_path),
                    "-map", "0:v:0", "-map", "1:a:0", "-c", "copy",
                    *(["-tag:v", "hvc1"] if settings.video_codec == "hevc"
                      and settings.container in ("mp4", "mov") else []),
                    *_preset_container_arguments(settings),
                    "-progress", "pipe:1", "-nostats", str(output),
                ]
                try:
                    self._run_stage(mux_command, output, duration, progress_callback,
                                    cancel_event, 96, 100, "Assemblage final")
                finally:
                    self._process = None
        finally:
            self.hardware_inputs_per_job, self.decoder_threads = saved_budget
        if progress_callback:
            progress_callback(100, "Export terminé")
        diagnostic_log(
            "export_complete", output=str(output), size_bytes=output.stat().st_size,
            duration_us=duration, segments=len(segments),
            elapsed_s=round(time.monotonic() - started, 1),
        )
        return ExportResult(output_path=output, duration_us=duration)

    @staticmethod
    def _parallel_limit(settings: ExportSettings, workers: int) -> int:
        """FFmpeg à la fois : ``workers`` morceaux vidéo (3 au plus avec un
        encodeur matériel, limite de sessions des cartes grand public) + le son."""

        video = max(1, int(workers))
        encoder = str(getattr(settings, "video_encoder", "") or "")
        if any(tag in encoder for tag in ("nvenc", "qsv", "amf", "videotoolbox")):
            video = min(video, 3)
            # V0.18.3 : en 4K (2160×3840 chez Clément), 3 encodeurs + leurs décodeurs
            # dépassaient la mémoire de la carte (« CreateInputBuffer failed: out of
            # memory ») : tout repassait sur le processeur, deux fois plus lent.
            if ExportEngine._is_4k(settings):
                video = min(video, 2)
        return video + 1

    @staticmethod
    def _is_4k(settings) -> bool:
        try:
            return int(settings.width) * int(settings.height) >= 3840 * 2160 * 0.9
        except (AttributeError, TypeError, ValueError):
            return False

    def _run_parallel(
        self,
        jobs: list[tuple[list[str], Path, int]],
        total_us: int,
        progress_callback: ProgressCallback | None,
        cancel_event: threading.Event | None,
        progress_start: int,
        progress_end: int,
        label: str,
        limit: int = 0,
    ) -> None:
        """Lance les FFmpeg, ``limit`` à la fois (0 = tous) ; progression =
        somme des morceaux."""

        feed = _JobFeed(total_us=max(1, sum(length for _c, _p, length in jobs)))
        for index, (command, path, length) in enumerate(jobs):
            feed.add(_Job(list(command), path, length, None, f"morceau {index}"))
        feed.close()
        self._run_job_feed(feed, progress_callback, cancel_event, progress_start,
                           progress_end, label, limit if limit > 0 else len(jobs))
        if feed.error is not None:
            raise feed.error

    # V0.16.2 : au bout de ce nombre de morceaux en échec avec la carte, les
    # suivants partent directement au processeur.
    CARD_FAILURES_BEFORE_SOFTWARE = 2

    def _run_job_feed(
        self,
        feed: "_JobFeed",
        progress_callback: ProgressCallback | None,
        cancel_event: threading.Event | None,
        progress_start: int,
        progress_end: int,
        label: str,
        limit: int,
    ) -> None:
        """Lance les morceaux à mesure qu'ils arrivent dans ``feed``, ``limit``
        à la fois. Un morceau qui échoue avec la carte graphique est refait au
        processeur (V0.16.2) ; l'erreur finale est rangée dans ``feed.error``."""

        self._parallel_processes = []
        running: dict[int, tuple[subprocess.Popen[str], threading.Thread, float]] = {}
        next_index = 0
        concurrency = max(1, int(limit))

        def read(job: "_Job", process: subprocess.Popen[str]) -> None:
            assert process.stdout is not None
            for raw in process.stdout:
                line = raw.strip()
                if not line:
                    continue
                job.tail.append(line)
                if line.startswith("out_time_us="):
                    job.done_us = max(0, _safe_int(line.partition("=")[2]))

        def start(index: int) -> None:
            job = feed.jobs[index]
            if feed.card_disabled and job.fallback is not None:
                job.command, job.fallback, job.software = job.fallback, None, True
            job.tail.clear()
            job.done_us = 0
            process = subprocess.Popen(
                job.command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=HIDDEN_PROCESS_FLAGS | (
                    getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
                    if self.low_priority else 0
                ),
            )
            self._parallel_processes.append(process)
            reader = threading.Thread(target=read, args=(job, process), daemon=True)
            reader.start()
            running[index] = (process, reader, time.monotonic())

        try:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    self.cancel()
                    raise ExportError("Export annulé.")
                available = len(feed.jobs)
                while next_index < available and len(running) < concurrency:
                    start(next_index)
                    next_index += 1
                for index, (process, reader, began) in list(running.items()):
                    if process.poll() is None:
                        continue
                    del running[index]
                    reader.join(timeout=2)
                    job = feed.jobs[index]
                    job.elapsed_s += time.monotonic() - began
                    if process.returncode == 0 and job.path.is_file():
                        job.done_us = job.length_us
                        job.finished = True
                        continue
                    details = "\n".join(job.tail) or (
                        f"FFmpeg a retourné le code {process.returncode}.")
                    if job.fallback is None:
                        diagnostic_log("export_segment_failed", level="ERROR", job=job.name,
                                       software=job.software, error=details[-2500:],
                                       command=job.command)
                        raise ExportError(f"L’export a échoué ({label}).\n\n{details}")
                    feed.card_failures += 1
                    if feed.card_failures >= self.CARD_FAILURES_BEFORE_SOFTWARE:
                        feed.card_disabled = True
                    diagnostic_log("export_segment_retry", level="WARNING", job=job.name,
                                   error=details[-2500:], command=job.command,
                                   card_disabled=feed.card_disabled)
                    job.path.unlink(missing_ok=True)
                    job.command, job.fallback = job.fallback, None
                    job.software = True
                    job.retried = True
                    start(index)
                if progress_callback:
                    current = sum(min(job.done_us, job.length_us) for job in list(feed.jobs))
                    ratio = min(1.0, current / max(1, feed.total_us))
                    percent = round(progress_start + ratio * (progress_end - progress_start))
                    progress_callback(percent, f"{label}… {percent} %")
                if not running and next_index >= len(feed.jobs) and feed.closed:
                    break
                time.sleep(0.1)
        except Exception as exc:  # noqa: BLE001 - rendue à celui qui prépare
            feed.error = exc if isinstance(exc, ExportError) else ExportError(str(exc))
        finally:
            for process in self._parallel_processes:
                if process.poll() is None:
                    process.kill()
                if process.stdout:
                    process.stdout.close()
            self._parallel_processes = []

    def _run_stage(
        self,
        command: list[str],
        expected_output: Path,
        duration_us: int,
        progress_callback: ProgressCallback | None,
        cancel_event: threading.Event | None,
        progress_start: int,
        progress_end: int,
        label: str,
    ) -> None:
        log_tail: deque[str] = deque(maxlen=30)
        self._process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=HIDDEN_PROCESS_FLAGS | (
                getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
                if self.low_priority else 0
            ),
        )
        assert self._process.stdout is not None
        for raw_line in self._process.stdout:
            line = raw_line.strip()
            if line:
                log_tail.append(line)
            if cancel_event and cancel_event.is_set():
                self.cancel()
                expected_output.unlink(missing_ok=True)
                raise ExportError("Export annulé.")
            if line.startswith("out_time_us=") and progress_callback:
                current_us = _safe_int(line.partition("=")[2])
                ratio = min(1.0, current_us / max(1, duration_us))
                percent = round(progress_start + ratio * (progress_end - progress_start))
                progress_callback(percent, f"{label}… {percent} %")
        return_code = self._process.wait()
        self._process.stdout.close()
        if return_code != 0 or not expected_output.is_file():
            details = "\n".join(log_tail) or f"FFmpeg a retourné le code {return_code}."
            raise ExportError(f"L’export a échoué pendant {label}.\n\n{details}")

    # V0.9.3 : au-delà de EXPORT_MAX_SHARED_INPUTS décodeurs (~25 Mo chacun en
    # 1080p, ~70 Mo en 4K), l'écart de regroupement grandit : décoder un
    # passage coupé ne coûte que du temps.  Jamais plus de 60 s décodées pour
    # rien d'affilée, pour ne pas ralentir un best-of de quelques secondes.
    EXPORT_MAX_SHARED_INPUTS = 16
    EXPORT_MAX_MERGE_GAP_US = 60_000_000

    def _clip_input_plan(self, project: Project) -> list[SourceInput]:
        return plan_source_inputs(
            project,
            project.timeline.sorted_clips(),
            merge_gap_us=self.merge_gap_us,
            max_shared_inputs=self.EXPORT_MAX_SHARED_INPUTS,
            max_merge_gap_us=self.EXPORT_MAX_MERGE_GAP_US,
        )

    GPU_EXPORT_MAX_INPUTS = 4

    @staticmethod
    def _apply_gpu_plan(script_path, gpu_plan: dict[int, str]) -> None:
        from cuvio.services.live_preview_service import gpu_scaled_inputs_script

        path = Path(script_path)
        path.write_text(
            gpu_scaled_inputs_script(path.read_text(encoding="utf-8"), gpu_plan),
            encoding="utf-8",
        )

    def _gpu_export_plan(self, project: Project, settings) -> dict[int, str]:
        """V0.15.2 : originaux lourds réduits par la carte avant le calcul.

        Retourne {entrée: chaîne de filtres}. Un original 4K n'est réduit que
        jusqu'à la taille réellement utile (cadre de sortie x zoom du plan) :
        l'image finale ne change pas, mais le processeur ne manipule plus de 4K.
        """

        self._gpu_backend = ""
        if not self.hardware_decode or settings is None or not self.tools.ffmpeg:
            return {}
        import os

        # V0.15.3 : CUVIO_EXPORT_CARTE=0 désactive la réduction sur la carte.
        if os.environ.get("CUVIO_EXPORT_CARTE", "1").strip() == "0":
            return {}
        try:
            from cuvio.services.hardware_profile import (
                cached_profile, current_profile, scale_chain,
            )
            from cuvio.services.live_preview_service import (
                gpu_rotation_filters, gpu_scale_eligible,
            )

            profile = cached_profile() or current_profile(self.tools.ffmpeg)
        except Exception:  # noqa: BLE001
            return {}
        if profile is None or not profile.scale_backend:
            return {}
        plan: dict[int, str] = {}
        budget = min(self.GPU_EXPORT_MAX_INPUTS,
                     int(getattr(self, "hardware_inputs_per_job", self.GPU_EXPORT_MAX_INPUTS)))
        for index, item in enumerate(self._clip_input_plan(project)):
            if len(plan) >= budget:
                break
            media = project.media[item.media_id]
            if media.is_image or not media.has_video or media.width * media.height < 1920 * 1080:
                continue
            clips = [c for c in project.timeline.clips if c.id in set(item.clip_ids)]
            if not clips or not gpu_scale_eligible(media, clips, codecs=profile.scale_codecs):
                continue
            if any(_gpu_export_blocked(clip) for clip in clips):
                continue
            rotation = int(media.rotation or 0) % 360
            # V0.18.4 : ``media.width/height`` sont DÉJÀ ceux de l'image affichée
            # (vidéo de téléphone tenue droite : 2160×3840). Les échanger ici
            # écrasait l'image dans une bande 1080×607 sur les plans réduits par
            # la carte (claudeM3 de Clément : 5 plans sur 7 avec des bandes noires,
            # l'aperçu, lui, était juste).
            shown_w, shown_h = media.width, media.height
            fit = min(settings.width / max(1, shown_w), settings.height / max(1, shown_h))
            zoom = max(_gpu_export_max_scale(clip) for clip in clips)
            factor = min(1.0, fit * max(1.0, zoom) * 1.02)
            if factor > 0.85:
                continue  # le gain ne vaut pas le transfert
            width = max(2, int(shown_w * factor) // 2 * 2)
            height = max(2, int(shown_h * factor) // 2 * 2)
            coded = (height, width) if rotation in (90, 270) else (width, height)
            plan[index] = (
                scale_chain(profile.scale_backend, coded[0], coded[1], profile.scale_template)
                + gpu_rotation_filters(rotation)
            )
            self._gpu_backend = profile.scale_backend
        if plan and not getattr(self, "_gpu_logged", False):
            self._gpu_logged = True
            diagnostic_log("export_gpu_scale", backend=self._gpu_backend, inputs=len(plan),
                           size=[settings.width, settings.height])
        return plan

    def _input_arguments(
        self, project: Project, *, include_titles: bool = True,
        gpu_plan: dict[int, str] | None = None,
        audio_only: bool = False,
        software: bool = False,
    ) -> list[str]:
        arguments: list[str] = []
        hardware_inputs = len(gpu_plan or {})
        heavy_threads = int(getattr(self, "decoder_threads", 0) or 0)
        for input_index, item in enumerate(self._clip_input_plan(project)):
            media = project.media[item.media_id]
            if media.is_image:
                arguments.extend(["-i", media.source_path])
            elif software and not audio_only:
                # V0.16.2 : tout au processeur (reprise d'un morceau en échec).
                if heavy_threads and media.width * media.height >= 1920 * 1080:
                    arguments.extend(["-threads", str(heavy_threads)])
                arguments.extend(decoder_arguments(media))
                arguments.extend(input_arguments(item, _seconds_text))
            elif gpu_plan and input_index in gpu_plan:
                from cuvio.services.hardware_profile import hwaccel_arguments

                arguments.extend(hwaccel_arguments(self._gpu_backend))
                if int(media.rotation or 0) % 360:
                    arguments.append("-noautorotate")
                self.hardware_decode_used = True
                arguments.extend(decoder_arguments(media))
                arguments.extend(input_arguments(item, _seconds_text))
            else:
                # V0.11.3 : décodage par la carte graphique (toutes marques,
                # « auto » = ce que Windows propose) pour les originaux lourds ;
                # au plus 4 à la fois (mémoire de la carte). En cas d'échec,
                # l'export est relancé sans (voir export()).
                heavy = media.width * media.height >= 1920 * 1080
                if (
                    self.hardware_decode
                    and not audio_only  # V0.15.2 : jamais pour le seul son
                    and hardware_inputs < int(getattr(self, "hardware_inputs_per_job", 4))
                    and not media.has_alpha
                    and media.width * media.height >= 1920 * 1080
                ):
                    arguments.extend(decode_hwaccel_arguments(media.video_codec))
                    hardware_inputs += 1
                    self.hardware_decode_used = True
                elif heavy and heavy_threads and not audio_only:
                    arguments.extend(["-threads", str(heavy_threads)])
                arguments.extend(decoder_arguments(media))  # V0.10.9 : alpha
                arguments.extend(input_arguments(item, _seconds_text))
        # Crossfade-like transitions need frames before the incoming clip's
        # source-in point. Keep those handles as dedicated video inputs so the
        # ordinary clip/audio inputs retain their historic indexing/timing.
        for spec in transition_input_specs(project):
            media = project.media[spec.media_id]
            if media.is_image:
                arguments.extend(["-i", spec.source_path])
            else:
                arguments.extend(decoder_arguments(media))
                arguments.extend(
                    [
                        "-ss",
                        _seconds_text(spec.source_start_us),
                        "-t",
                        _seconds_text(spec.source_duration_us),
                        "-i",
                        spec.source_path,
                    ]
                )
        for path in self._package_transition_videos.values():
            arguments.extend(["-i", str(path)])
        if include_titles:
            for _title_id, descriptor in self._title_descriptors(project):
                arguments.extend(["-i", str(descriptor.path)])
            if self._subtitle_track_video is not None:
                arguments.extend(["-i", str(self._subtitle_track_video)])
            else:
                for _subtitle_id, descriptor in self._subtitle_descriptors(project):
                    arguments.extend(["-i", str(descriptor.path)])
        return arguments

    def _render_v2_side_project(
        self,
        project: Project,
        output: Path,
        settings: ExportSettings,
        cancel_event: threading.Event | None = None,
    ) -> None:
        """Render one transition side as lossless RGBA NUT.

        The former helper recursively produced H.264/YUV420 side files before
        the transition runtime even saw them. That introduced a first lossy
        generation in addition to the encoded bridge. The side transport is
        now raw RGBA too, so the canonical A/B frames reaching the V2 runtime
        are the same pixel domain used by live preview.
        """
        engine = ExportEngine(self.tools)
        engine._package_transition_videos = {}
        combined = engine._build_filter_script(project, settings)
        video_script = _filter_stream_script(combined, "video")
        script_path = engine._write_filter_script(video_script)
        command = [
            self.tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            *engine._input_arguments(project),
            filter_complex_file_option(), str(script_path),
            "-map", "[vout]", "-an",
            "-c:v", "rawvideo", "-pix_fmt", "rgba", "-f", "nut", str(output),
        ]
        try:
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("Rendu V2 annulé.")
            process = subprocess.Popen(
                command,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                creationflags=HIDDEN_PROCESS_FLAGS,
            )
            while process.poll() is None:
                if cancel_event is not None and cancel_event.is_set():
                    process.terminate()
                    try:
                        process.wait(timeout=0.8)
                    except subprocess.TimeoutExpired:
                        process.kill(); process.wait(timeout=0.8)
                    raise InterruptedError("Rendu V2 annulé.")
                if cancel_event is None:
                    break
                cancel_event.wait(0.04)
            if process.poll() is None:
                process.wait()
            if process.returncode != 0:
                details = (process.stderr.read() if process.stderr else b"").decode("utf-8", "replace")
                raise ExportError(f"Rendu RGBA d'un côté de transition impossible : {details[-1200:]}")
        finally:
            Path(script_path).unlink(missing_ok=True)

    def cancel(self) -> None:
        process = self._process
        if process and process.poll() is None:
            process.terminate()
        for item in list(self._parallel_processes):
            if item.poll() is None:
                item.terminate()

    def render_audio_mix(
        self,
        project: Project,
        output_path: str | Path,
        progress_callback: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
        *,
        normalize: bool = True,
    ) -> ExportResult:
        """Render the audible timeline to a mono 16 kHz WAV for speech tools.

        V0.18.6 : ``normalize=False`` garde les vrais niveaux (l'oreille de Claude)."""

        if not project.timeline.clips:
            raise ExportError("La timeline est vide.")
        if not self.tools.ffmpeg:
            raise ExportError(
                "FFmpeg est introuvable. Relancez l’installateur Cuvio."
            )
        audible = [
            clip
            for clip in project.timeline.clips
            if project.media.get(clip.media_id)
            and project.media[clip.media_id].has_audio
            and not clip.is_freeze_frame
            and project.timeline.is_audio_enabled(clip.track)
            and not clip.muted
        ]
        if not audible:
            raise ExportError("Le montage ne contient aucune piste audio audible.")

        output = Path(output_path).expanduser().resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        if normalize:
            # V1.3.0 : chaque clip décodé seul et mixé ici (2 à 40 fois plus rapide
            # que le rendu complet). Repli sur le rendu complet si un cas n'est pas géré.
            from cuvio.services.fast_audio_mix import fast_mix, write_wav

            samples = fast_mix(
                project, self.tools.ffmpeg, cancel=cancel_event,
                progress=(lambda fraction: progress_callback(fraction * 100.0, "Préparation audio"))
                if progress_callback else None)
            if cancel_event is not None and cancel_event.is_set():
                raise ExportError("Export annulé.")
            if samples is not None:
                write_wav(samples, output)
                diagnostic_log("transcription_audio_render_complete", output=str(output),
                               size_bytes=output.stat().st_size, method="fast_mix",
                               duration_us=project.timeline.duration_us)
                return ExportResult(output_path=output, duration_us=project.timeline.duration_us)
        settings = export_profiles(project)[0]
        audio_script = self._build_audio_filter_script(project, settings).rstrip()
        audio_script += (
            ";\n[aout]highpass=f=70,lowpass=f=7600,"
            "loudnorm=I=-20:LRA=9:TP=-2[asrout]\n"
            if normalize else ";\n[aout]anull[asrout]\n"
        )
        script_path = Path(self._write_filter_script(audio_script))
        command = [
            self.tools.ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            *self._input_arguments(project, include_titles=False, audio_only=True),
            filter_complex_file_option(),
            str(script_path),
            "-map",
            "[asrout]",
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
            "-progress",
            "pipe:1",
            "-nostats",
            str(output),
        ]
        diagnostic_log(
            "transcription_audio_render_start",
            output=str(output),
            duration_us=project.timeline.duration_us,
            audible_clip_count=len(audible),
        )
        try:
            self._run_stage(
                command,
                output,
                project.timeline.duration_us,
                progress_callback,
                cancel_event,
                0,
                100,
                "Préparation audio",
            )
        except (OSError, ExportError):
            output.unlink(missing_ok=True)
            raise
        finally:
            self._process = None
            script_path.unlink(missing_ok=True)
        diagnostic_log(
            "transcription_audio_render_complete",
            output=str(output),
            size_bytes=output.stat().st_size,
            duration_us=project.timeline.duration_us,
        )
        return ExportResult(output_path=output, duration_us=project.timeline.duration_us)

    def _build_command(
        self,
        project: Project,
        output: Path,
        script_path: str,
        settings: ExportSettings,
    ) -> list[str]:
        command = [self.tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y"]
        gpu_plan = self._gpu_export_plan(project, settings)
        if gpu_plan:
            self._apply_gpu_plan(script_path, gpu_plan)
        command.extend(self._input_arguments(project, gpu_plan=gpu_plan))
        command.extend([filter_complex_file_option(), script_path, "-map", "[vout]"])
        if not settings.video_only:
            command.extend(["-map", "[aout]"])
        command.extend(_video_arguments(settings))
        if settings.key == "composite_preview":
            command.extend(
                [
                    "-tune",
                    "zerolatency",
                    "-g",
                    "15",
                    "-keyint_min",
                    "15",
                    "-sc_threshold",
                    "0",
                    "-bf",
                    "0",
                ]
            )
        if settings.video_only:
            command.append("-an")
        elif settings.key == "composite_preview":
            command.extend(["-c:a", "aac", "-b:a", "128k"])
        else:
            command.extend(_audio_arguments(settings))
        command.extend(_preset_container_arguments(settings))
        command.extend(["-progress", "pipe:1", "-nostats", str(output)])
        return command

    def _build_audio_filter_script(
        self, project: Project, settings: ExportSettings
    ) -> str:
        """Audio-only branch of the export graph (used by transcription)."""

        return _filter_stream_script(
            self._build_filter_script(project, settings, include_graphics=False), "audio"
        )

    def _build_filter_script(
        self,
        project: Project,
        settings: ExportSettings,
        *,
        include_graphics: bool = True,
    ) -> str:
        fps = f"{settings.fps_numerator}/{settings.fps_denominator}"
        filters: list[str] = []
        total = _seconds_text(project.timeline.duration_us)
        filters.append(
            f"color=c=black:s={settings.width}x{settings.height}:r={fps}:d={total},"
            "format=yuv420p[vbase]"
        )
        filters.append(
            f"anullsrc=r={settings.audio_sample_rate}:cl=stereo,"
            f"atrim=duration={total},asetpts=PTS-STARTPTS[abase]"
        )

        clips = project.timeline.sorted_clips()
        # V0.9.3 : une entrée FFmpeg par suite de clips (voir source_runs).
        source_inputs = self._clip_input_plan(project)
        clip_inputs = {
            clip_id: (index, item.start_us, item.shared)
            for index, item in enumerate(source_inputs)
            for clip_id in item.clip_ids
        }
        clip_input_count = len(source_inputs)
        video_fanout = StreamFanout("v")
        audio_fanout = StreamFanout("a")
        transition_specs = transition_input_specs(project)
        transition_input_indices = {
            spec.stream_key: clip_input_count + index
            for index, spec in enumerate(transition_specs)
        }
        package_input_indices = {
            transition_id: clip_input_count + len(transition_specs) + index
            for index, transition_id in enumerate(self._package_transition_videos)
        }
        # Transcription and other audio-only jobs must not rasterize graphics.
        # This keeps their start time and audio graph independent from the
        # native DirectWrite renderer.
        title_descriptors = self._title_descriptors(project) if include_graphics else []
        subtitle_video = self._subtitle_track_video if include_graphics else None
        subtitle_layers = (
            renderable_subtitle_titles(project)
            if include_graphics and subtitle_video is None
            else ()
        )
        subtitle_descriptors = (
            self._subtitle_descriptors(project)
            if include_graphics and subtitle_video is None
            else []
        )
        title_base_index = clip_input_count + len(transition_specs) + len(self._package_transition_videos)
        title_input_indices = {
            title_id: TitleLayerInput(
                title_base_index + index,
                descriptor.width,
                descriptor.height,
                descriptor.raster_scale,
                descriptor.frame_count,
                descriptor.atlas_columns,
            )
            for index, (title_id, descriptor) in enumerate(title_descriptors)
        }
        subtitle_base_index = title_base_index + len(title_descriptors)
        subtitle_input_indices = {
            subtitle_id: TitleLayerInput(
                subtitle_base_index + index,
                descriptor.width,
                descriptor.height,
                descriptor.raster_scale,
                descriptor.frame_count,
                descriptor.atlas_columns,
            )
            for index, (subtitle_id, descriptor) in enumerate(subtitle_descriptors)
        }
        current_video = "vbase"
        video_number = 0
        # Video tracks are composed from V1 upward; higher V tracks overlay lower ones.
        # Dedicated audio tracks render no video.
        subject_track = getattr(self, "_subject_track", None) if include_graphics else None
        behind_ids = getattr(self, "_behind_title_ids", frozenset()) if subject_track is not None \
            else frozenset()
        behind_done = False
        # V0.12.5 : la piste du bas est posée sur un fond noir opaque ; un clip
        # opaque plein cadre y reste en YUV, sans toile RGBA transparente.
        bottom_track = next(
            (item for item in project.timeline.video_track_ids
             if project.timeline.is_video_enabled(item)), None)
        for track in project.timeline.video_track_ids:
            if not project.timeline.is_video_enabled(track):
                continue
            if track == subject_track and behind_ids:
                # V0.12.2 : les titres « derrière » passent sous la personne.
                current_video, behind_count = append_title_track_layers(
                    filters,
                    current_video,
                    project,
                    track=None,
                    output_width=settings.width,
                    output_height=settings.height,
                    fps=fps,
                    title_inputs=title_input_indices,
                    namespace="behind_",
                    title_layers=[t for t in renderable_titles(project) if t.id in behind_ids],
                )
                video_number += behind_count
                behind_done = True
            # V0.10.7 : segments regroupés par mode de fusion.
            track_layers = TrackLayers(
                width=settings.width, height=settings.height, fps=fps, prefix="e",
            )
            track_cursor = 0
            fps_num = int(settings.fps_numerator)
            fps_den = max(1, int(settings.fps_denominator))
            clip_groups = video_clip_groups(
                project,
                sorted(
                    (
                        item for item in clips
                        if item.track == track and project.media[item.media_id].has_video
                    ),
                    key=lambda item: (item.timeline_start_us, item.id),
                ),
                clip_inputs,
                fps_num,
                fps_den,
            )
            group_by_leader = {group[0].id: group for group in clip_groups}
            grouped_followers = {item.id for group in clip_groups for item in group[1:]}
            for clip in clips:
                if clip.track != track:
                    continue
                media = project.media[clip.media_id]
                if not media.has_video or clip.id in grouped_followers:
                    continue
                clip_group = group_by_leader.get(clip.id, [clip])
                clip = group_leader(clip_group)
                input_index, input_start_us, input_shared = clip_inputs[clip.id]
                input_offset = _seconds_text(max(0, clip.source_in_us - input_start_us))
                video_source = (
                    video_fanout.take(input_index) if input_shared else f"{input_index}:v:0"
                )
                duration = _seconds_text(clip.duration_us)
                source_duration = _seconds_text(clip.source_duration_us)
                start = _seconds_text(clip.timeline_start_us)
                transform_keyframes = clip.transform_keyframes
                position_scale_x = settings.width / max(1, project.settings.width)
                position_scale_y = settings.height / max(1, project.settings.height)
                scale = (
                    clip.property_value_at(
                        "scale_percent",
                        clip.timeline_start_us,
                    )
                    / 100.0
                )
                animated_scale = clip.property_changes_over_time("scale_percent")
                animated_scale = animated_scale or (
                    clip.id.removesuffix("__sujet") in self._force_animated_scale
                )
                animated_transform_canvas = bool(
                    transform_keyframes and (animated_scale or clip.auto_reframe)
                )
                visible_crop = ""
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
                        # V0.12.4 : positions en pixels du projet, ramenées
                        # à la taille d'export (comme le lecteur) : un export
                        # 720p d'un projet 4K décalait les clips 3 fois trop.
                        value_scale=position_scale_x,
                    )
                    position_y_expression = keyframe_expression(
                        transform_keyframes,
                        "position_y",
                        time_expression=position_time,
                        value_scale=position_scale_y,
                    )
                    # V0.8.3.1 : cadrage sur le sujet (échelle fixe qui couvre le
                    # cadre, position animée) : on découpe la zone visible *avant*
                    # d'agrandir, au lieu d'agrandir toute l'image (4K → 5,7K) puis
                    # de la superposer. Même image, 2 à 3 fois moins de calcul.
                    follow_crop = _follow_crop_filter(
                        clip, media, settings.width, settings.height, scale,
                        transform_keyframes, position_scale_x, position_scale_y,
                    ) if not animated_transform_canvas and not clip.auto_reframe else ""
                    animated_filters = ["format=rgba"]
                    if animated_transform_canvas and abs(base_scale - 1.0) > 0.000001:
                        animated_filters.append(
                            f"scale='max(2,trunc(iw*{base_scale:.9f}/2)*2)':"
                            f"'max(2,trunc(ih*{base_scale:.9f}/2)*2)'"
                        )
                    if animated_transform_canvas:
                        animated_filters.append(
                            f"pad={settings.width}:{settings.height}:"
                            "(ow-iw)/2:(oh-ih)/2:color=black@0"
                        )
                    if fast_reframe and animated_transform_canvas:
                        animated_filters.append(
                            "scale="
                            f"w='max({settings.width},trunc(iw*({scale_expression})/2)*2)':"
                            f"h='max({settings.height},trunc(ih*({scale_expression})/2)*2)':"
                            "eval=frame"
                        )
                        animated_filters.append(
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
                        animated_filters.append(
                            f"zoompan=z='{scale_expression}':x='{crop_x}':y='{crop_y}':"
                            f"d=1:s={settings.width}x{settings.height}:fps={fps}"
                        )
                    if clip.auto_reframe:
                        position_x_expression = "0"
                        position_y_expression = "0"
                    if not animated_transform_canvas and abs(scale - 1.0) > 0.000001:
                        animated_filters.append(
                            f"scale='max(2,trunc(iw*{scale:.6f}/2)*2)':"
                            f"'max(2,trunc(ih*{scale:.6f}/2)*2)'"
                        )
                    scale_filter = ",".join(animated_filters) + ","
                    if follow_crop:
                        scale_filter = follow_crop + ","
                        position_x_expression = "0"
                        position_y_expression = "0"
                else:
                    position_x_expression = f"{clip.position_x * position_scale_x:.3f}"
                    position_y_expression = f"{clip.position_y * position_scale_y:.3f}"
                    scale_filter = (
                        f"scale='max(2,trunc(iw*{scale:.6f}/2)*2)':"
                        f"'max(2,trunc(ih*{scale:.6f}/2)*2)',"
                    )
                    # V0.12.4 : clip agrandi qui déborde du cadre : on découpe
                    # la partie visible avant d'agrandir (4K à 316 % : 26 Mpx
                    # agrandis puis convertis à chaque image, contre 8 Mpx).
                    visible_crop = _static_visible_crop(
                        clip, media, settings.width, settings.height, scale,
                        clip.position_x * position_scale_x,
                        clip.position_y * position_scale_y,
                    )
                    if visible_crop:
                        scale_filter = visible_crop + ","
                        position_x_expression = "0"
                        position_y_expression = "0"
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
                opacity_keyframes = clip.keyframes_for("opacity_percent")
                if clip.property_changes_over_time("opacity_percent"):
                    opacity_filter = "," + ",".join(
                        animated_opacity_filters(
                            opacity_keyframes,
                            duration_us=clip.duration_us,
                            instance_name=f"opacity{video_number}",
                        )
                    )
                elif abs(opacity - 1.0) > 0.000001:
                    opacity_filter = f",colorchannelmixer=aa={opacity:.6f}"
                else:
                    opacity_filter = ""
                video_fades = _video_fade_filters(clip)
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
                    rotation_canvas = max(
                        2,
                        int(
                            ceil(
                                hypot(rotation_width, rotation_height) / 2.0
                            )
                            * 2
                        ),
                    )
                    rotation_scale_filter = ""
                    rotation_filter = (
                        "rotate='("
                        + rotation_expression
                        + f")*PI/180':ow={rotation_canvas}:"
                        f"oh={rotation_canvas}:c=black@0"
                    )
                elif abs(angle) > 0.000001:
                    angle_expression = f"{angle:.6f}*PI/180"
                    rotation_scale_filter = ""
                    rotation_filter = (
                        f"rotate={angle_expression}:"
                        f"ow='ceil(rotw({angle_expression})/2)*2':"
                        f"oh='ceil(roth({angle_expression})/2)*2':c=black@0"
                    )
                else:
                    rotation_scale_filter = ""
                    rotation_filter = ""
                post_filters = [
                    item
                    for item in (
                        rotation_scale_filter,
                        rotation_filter,
                        opacity_filter.removeprefix(","),
                    )
                    if item
                ]
                post_filter_text = (
                    "," + ",".join(post_filters) if post_filters else ""
                )
                if clip.is_freeze_frame or media.is_image:
                    chain = static_frame_chain(
                        video_source,
                        media,
                        duration_us=clip.duration_us,
                        fps=fps,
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
                            clip, media, seek_start_us=clip.source_in_us,
                            name=f"e{video_number}",
                        )
                        if faces:
                            label = f"[{video_source}]"
                            chain[0] = label + "".join(item + "," for item in faces) + chain[0][len(label):]
                else:
                    # V0.7.0: stabilisation on source timestamps (input -ss =
                    # clip.source_in_us), before trim and speed.
                    # V0.8.0: face blur first, on the original source frames.
                    faces = face_blur_filters(
                        clip, media,
                        seek_start_us=input_start_us,
                        name=f"e{video_number}",
                    )
                    # V0.12.0 : détourage, sur l'image source (avant la
                    # stabilisation, qui déplace aussi le masque).
                    stabilize = stabilization_filters(
                        clip, media,
                        seek_start_us=input_start_us,
                        name=f"e{video_number}",
                    )
                    head = subject_cutout_head(
                        filters,
                        f"[{video_source}]" + "".join(item + "," for item in faces),
                        clip, media, seek_start_us=input_start_us, name=f"e{video_number}",
                        # V0.12.6 : détourage calculé à la taille où le clip
                        # sera vu (4K → export 720p : 5 fois moins de pixels).
                        limit_size=None if stabilize else _cutout_working_size(
                            clip, media, settings.width, settings.height),
                    )
                    chain = [
                        head
                        + "".join(item + "," for item in stabilize)
                        + (
                            # V0.9.3 : groupe de clips identiques (source_runs).
                            group_select_filters(clip_group, input_start_us)
                            if len(clip_group) > 1
                            else f"trim=start={input_offset}:duration={source_duration}"
                        ),
                        f"setpts=(PTS-STARTPTS)/{clip.speed_percent / 100.0:.9f}",
                        # V0.9.0 : calage sur la grille de la séquence dès le
                        # début, pour que les filtres animés (couleur, cadrage
                        # qui suit le sujet) soient évalués aux temps des
                        # images (téléphones ~30,05 i/s), comme dans l'aperçu.
                        canonical_fps_filter(fps),
                    ]
                # V0.4.7.4 : une image fixe sans propriété animée est préparée
                # une seule fois avant ``loop`` (même principe que la lecture).
                static_still = bool(
                    (clip.is_freeze_frame or media.is_image)
                    and not animated_transform_canvas
                    and not rotation_changes
                    and not clip.property_changes_over_time("opacity_percent")
                    and not _TIME_DEPENDENT_EXPRESSION.search(scale_filter)
                    and visual_plan_is_static(clip, media)
                )
                loop_tail: list[str] = []
                if static_still:
                    loop_at = next(
                        index for index, item in enumerate(chain)
                        if item.startswith("loop=")
                    )
                    chain, loop_tail = chain[:loop_at], chain[loop_at:]
                # V0.10.9 : fond vert, sur l'image source (avant les couleurs).
                chain.extend(chroma_key_filters(clip))
                chain = apply_clip_visual_plan(
                    filters,
                    chain,
                    clip,
                    media,
                    namespace=f"export{video_number}",
                )
                chain.append(
                    f"scale={settings.width}:{settings.height}:"
                    "force_original_aspect_ratio=decrease:flags=bicubic"
                )
                # V0.10.0 : pile d'effets (même fonction que le lecteur).
                chain = apply_effects_keeping_alpha(
                    filters, chain, clip, media, apply_effects=apply_clip_effects,
                    out_width=settings.width, out_height=settings.height,
                    namespace=f"efx{video_number}",
                    fps=settings.fps_numerator / max(1, settings.fps_denominator),
                )
                # V0.10.7 : bordure et coins arrondis (image du clip).
                if clip.has_frame_style:
                    style_w, style_h = clip_frame_size(
                        clip, media, settings.width, settings.height
                    )
                    # Échelle fixe : on réduit d'abord, puis on dessine sur
                    # l'image finale (une incrustation à 34 % : 9 fois moins
                    # de pixels). Échelle animée : sur l'image entière.
                    static_scale = scale_filter.strip(",")
                    if (
                        static_scale
                        and not animated_transform_canvas
                        and "crop=" not in static_scale
                        and not _TIME_DEPENDENT_EXPRESSION.search(static_scale)
                    ):
                        chain.append(static_scale)
                        scale_filter = ""
                        style_w, style_h = scaled_frame_size(style_w, style_h, scale)
                    chain = apply_clip_frame_style(
                        filters, chain, clip, width=style_w, height=style_h,
                        namespace=f"lay{video_number}",
                        fps=settings.fps_numerator / max(1, settings.fps_denominator),
                    )
                if static_still:
                    if scale_filter.strip(","):
                        chain.append(scale_filter.strip(","))
                    chain.append("format=rgba")
                    chain.extend(post_filters)
                    chain.extend(loop_tail)
                    scale_filter = ""
                    post_filter_text = ""
                first_frame = _grid_frame(clip.timeline_start_us, fps_num, fps_den)
                last_frame = _grid_frame(clip.timeline_end_us, fps_num, fps_den)
                # V0.12.5 : clip agrandi (découpe visible, posée en 0,0) sur la
                # piste du bas, au-dessus du fond noir opaque : le transparent
                # y vaut le noir, donc YUV de bout en bout (pas de toile RGBA
                # ni de superposition par clip), nombre d'images exact.
                bottom_direct = bool(
                    track == bottom_track
                    and not project.timeline.transitions
                    and not post_filter_text
                    and not video_fades
                    and not static_still
                    and not clip.has_frame_style
                    and not clip_keeps_alpha(clip, media)
                    and not any(e.kind == "fond_flou" for e in clip.effects)
                    and clip.blend_mode in ("", "normal", None)
                    and last_frame > max(first_frame, track_cursor)
                )
                direct = bool(visible_crop and bottom_direct)
                if (
                    not direct
                    and bottom_direct
                    and animated_transform_canvas
                    and not clip.auto_reframe
                    and not rotation_changes
                    and abs(angle) <= 0.000001
                ):
                    # V0.12.6 : zoom animé (recettes « battements », « zoom
                    # progressif »…) : zoompan en YUV sur la seule zone utile,
                    # position comprise, au lieu d'une toile RGBA de la taille
                    # du cadre zoomée puis superposée (4 à 5 fois plus rapide).
                    zoom_direct = _direct_zoompan_filter(
                        clip, media, settings.width, settings.height, fps,
                        position_scale_x, position_scale_y,
                    )
                    if zoom_direct:
                        scale_filter = zoom_direct + ","
                        direct = True
                if (
                    not direct
                    and bottom_direct
                    and not transform_keyframes
                    and not media.is_image
                    and not clip.is_freeze_frame
                    and scale <= 1.000001
                    and abs(angle) <= 0.000001
                    and abs(clip.position_x) < 0.0005
                    and abs(clip.position_y) < 0.0005
                ):
                    # V0.15.1 : clip simple (ni zoom, ni position, ni rotation)
                    # sur la piste du bas : centré sur fond noir en YUV, sans
                    # toile RGBA ni superposition (montage musique : 160 plans).
                    scale_filter += (
                        f"pad=w={settings.width}:h={settings.height}:"
                        "x='trunc((ow-iw)/2)':y='trunc((oh-ih)/2)':color=black,"
                    )
                    direct = True
                if direct:
                    filters.append(
                        ",".join(chain) + ","
                        f"{scale_filter}"
                        f"setsar=1,{canonical_fps_filter(fps)},"
                        "tpad=stop_mode=clone:stop=-1,"
                        f"trim=end_frame={last_frame - first_frame},format=yuv420p,"
                        f"setpts=PTS+{start}/TB[cv{video_number}]"
                    )
                else:
                    filters.append(
                        ",".join(chain) + ","
                        f"{scale_filter}"
                        f"setsar=1,{canonical_fps_filter(fps)},"
                        "tpad=stop_mode=clone:stop=1,"
                        f"trim=duration={duration},format=rgba"
                        f"{post_filter_text}"
                        f"{video_fades},setpts=PTS+{start}/TB[cv{video_number}]"
                    )
                # V0.9.3 : comme l'aperçu (V0.9.0.1), les clips d'une piste
                # sont mis bout à bout (concat) sur une toile transparente,
                # puis la piste entière est superposée une seule fois.  La
                # chaîne de superpositions (une par clip) gardait tous les
                # décodeurs actifs dès le départ.
                if first_frame > track_cursor:
                    track_cursor = first_frame
                if last_frame > track_cursor:
                    if not direct:
                        filters.append(
                            f"color=c=black@0:s={settings.width}x{settings.height}:r={fps},"
                            f"format=rgba,trim=end_frame={last_frame - first_frame},"
                            f"setpts=PTS+{start}/TB[ecan{video_number}]"
                        )
                        filters.append(overlay_filter(
                            f"ecan{video_number}",
                            f"cv{video_number}",
                            f"eseg{video_number}",
                            position_x_expression,
                            position_y_expression,
                            repeat_last=True,
                        ).replace("]overlay=", "]overlay=format=rgb:", 1))
                    else:
                        filters.append(f"[cv{video_number}]null[eseg{video_number}]")
                    skip = max(0, track_cursor - first_frame)
                    filters.append(
                        f"[eseg{video_number}]"
                        + (f"trim=start_frame={skip}," if skip else "")
                        + f"setpts=PTS-STARTPTS,setsar=1[esegl{video_number}]"
                    )
                    track_layers.add(
                        filters, f"esegl{video_number}", clip.blend_mode,
                        track_cursor, last_frame,
                    )
                    track_cursor = last_frame
                else:
                    filters.append(f"[cv{video_number}]nullsink")
                video_number += 1
            if not track_layers.empty:
                current_video = track_layers.compose(filters, current_video, track)

            current_video, transition_count = append_track_transitions(
                filters,
                current_video,
                project,
                track=track,
                width=settings.width,
                height=settings.height,
                fps=fps,
                transition_input_indices=transition_input_indices,
                package_input_indices=package_input_indices,
                namespace_prefix=f"e{track}_",
                preview=False,
            )
            video_number += transition_count
        # Graphic titles are a dedicated top layer in the monitor. Compose the
        # same way in export, independently of later-added video track numbers.
        current_video, title_count = append_title_track_layers(
            filters,
            current_video,
            project,
            track=None,
            output_width=settings.width,
            output_height=settings.height,
            fps=fps,
            title_inputs=title_input_indices,
            namespace="titles_",
            title_layers=(
                [t for t in renderable_titles(project) if t.id not in behind_ids]
                if behind_done else None
            ),
        )
        video_number += title_count
        if subtitle_video is not None:
            subtitle_source = "subtitles_tracksrc"
            # V0.4.8.5: the track is a strip of the canvas (much faster to
            # pre-render); scale it with the export and place it.
            band = self.subtitle_track_cache.band_for(subtitle_video)
            scale_x = settings.width / max(1, project.settings.width)
            scale_y = settings.height / max(1, project.settings.height)
            if band is None:
                band_x, band_y = 0, 0
                band_width, band_height = settings.width, settings.height
            else:
                band_x = round(band["x"] * scale_x)
                band_y = round(band["y"] * scale_y)
                band_width = max(2, round(band["width"] * scale_x))
                band_height = max(2, round(band["height"] * scale_y))
            filters.append(
                f"[{subtitle_base_index}:v:0]"
                f"trim=duration={total},setpts=PTS-STARTPTS,"
                f"scale={band_width}:{band_height}:flags=bicubic,"
                f"format=rgba[{subtitle_source}]"
            )
            subtitle_output = "subtitles_trackmix"
            filters.append(
                overlay_filter(
                    current_video,
                    subtitle_source,
                    subtitle_output,
                    # overlay_filter positions relative to the centre.
                    f"{band_x - (settings.width - band_width) / 2:.3f}",
                    f"{band_y - (settings.height - band_height) / 2:.3f}",
                    repeat_last=False,
                )
            )
            current_video = subtitle_output
            subtitle_count = 1
        else:
            current_video, subtitle_count = append_title_track_layers(
                filters,
                current_video,
                project,
                track=None,
                output_width=settings.width,
                output_height=settings.height,
                fps=fps,
                title_inputs=subtitle_input_indices,
                namespace="subtitles_",
                title_layers=subtitle_layers,
            )
        video_number += subtitle_count

        audio_segments: list[AudioSegment] = []
        for clip in clips:
            media = project.media[clip.media_id]
            if (
                clip.is_freeze_frame
                or not media.has_audio
                or media.is_image
                or not project.timeline.is_audio_enabled(clip.track)
            ):
                continue
            input_index, input_start_us, input_shared = clip_inputs[clip.id]
            source_offset = _seconds_text(max(0, clip.source_in_us - input_start_us))
            source_duration = _seconds_text(clip.source_duration_us)
            volume_filter = _clip_volume_filter(clip)
            audio_fades = _audio_fade_filters(clip)
            transition_audio = audio_transition_filters(project, clip)
            priority_filter = _audio_priority_filter(project, clip)
            voice = bool(clip.voice_enhancement_enabled and not clip.muted)
            enhancement = voice_enhancement_filter(clip) if voice else ""
            audio_source = (
                audio_fanout.take(input_index) if input_shared else f"{input_index}:a:0"
            )
            audio_segments.append(AudioSegment(
                clip=clip,
                voice=voice,
                chain=(
                    f"[{audio_source}]atrim=start={source_offset}:duration={source_duration},"
                    f"asetpts=PTS-STARTPTS,{_audio_speed_filter(clip.speed_percent, clip.preserve_pitch, settings.audio_sample_rate)},"
                    f"aresample={settings.audio_sample_rate},"
                    "aformat=sample_fmts=fltp:"
                    f"sample_rates={settings.audio_sample_rate}:channel_layouts=stereo,"
                    f"{volume_filter}{enhancement}{clip_audio_filters(clip)}"
                    f"{audio_fades}{transition_audio}{priority_filter}"
                ),
            ))
        voice_inputs, voice_keys, background_inputs = append_audio_lanes(
            filters,
            audio_segments,
            sample_rate=settings.audio_sample_rate,
            sample_format="fltp",
            namespace="eal",
        )
        filters.extend(video_fanout.lines())
        filters.extend(audio_fanout.lines())

        filters.extend(_video_post_lines(settings, current_video))
        append_audio_mix(
            filters,
            voice_inputs=voice_inputs,
            voice_keys=voice_keys,
            background_inputs=background_inputs,
            total_duration=total,
            final_filter=_audio_range_filter(settings),
            sidechain=uses_sidechain_ducking(project.timeline.clips),
        )
        return ";\n".join(filters) + "\n"

    @staticmethod
    def _write_filter_script(content: str) -> str:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            suffix=".ffscript",
            prefix="cutdeck_",
            delete=False,
        ) as handle:
            handle.write(content)
            return handle.name


def _follow_crop_filter(clip, media, width: int, height: int, scale: float, keyframes,
                        position_scale_x: float = 1.0, position_scale_y: float = 1.0) -> str:
    """Crop animé + agrandissement pour un clip qui couvre tout le cadre.

    Renvoie "" quand le cas ne s'applique pas (rotation, image fixe, échelle
    animée ou image qui ne couvre pas tout le cadre)."""

    if clip.is_freeze_frame or media.is_image or scale <= 1.0:
        return ""
    if clip.property_changes_over_time("scale_percent") \
            or clip.property_changes_over_time("rotation_degrees") \
            or abs(clip.property_value_at("rotation_degrees", clip.timeline_start_us)) > 0.000001:
        return ""
    if not (clip.property_changes_over_time("position_x")
            or clip.property_changes_over_time("position_y")):
        return ""
    cropped_width, cropped_height = cropped_source_size(clip, media.width, media.height)
    shown_w, shown_h = fitted_media_size(cropped_width, cropped_height, width, height, scale=scale)
    if shown_w < width - 2 or shown_h < height - 2:
        return ""
    px = keyframe_expression(keyframes, "position_x", time_expression="t",
                             value_scale=position_scale_x)
    py = keyframe_expression(keyframes, "position_y", time_expression="t",
                             value_scale=position_scale_y)
    return (
        f"crop=w='min(iw,trunc({width}/{scale:.6f}/2)*2)':"
        f"h='min(ih,trunc({height}/{scale:.6f}/2)*2)':"
        f"x='clip((iw-ow)/2-({px})/{scale:.6f},0,iw-ow)':"
        f"y='clip((ih-oh)/2-({py})/{scale:.6f},0,ih-oh)',"
        f"scale={width}:{height}:flags=bicubic,format=rgba"
    )


def _static_visible_crop(clip, media, width: int, height: int, scale: float,
                         position_x: float, position_y: float) -> str:
    """Clip agrandi (échelle fixe) qui déborde du cadre : seule la partie
    visible est agrandie (V0.12.4).

    L'image (déjà ajustée au cadre) reçoit une petite marge transparente
    symétrique, puis on découpe la zone qui tombe dans le cadre et on l'agrandit
    directement à la taille du cadre : la sortie se pose en (0, 0). Même image
    qu'avant (à une fraction de pixel près), mais sans agrandir puis convertir
    toute l'image débordante. "" quand le cas ne s'applique pas.
    """

    if clip.is_freeze_frame or media.is_image or scale <= 1.000001:
        return ""
    if clip.has_frame_style or clip.property_changes_over_time("rotation_degrees") \
            or abs(clip.property_value_at("rotation_degrees", clip.timeline_start_us)) > 0.000001:
        return ""
    cropped_width, cropped_height = cropped_source_size(clip, media.width, media.height)
    shown_w, shown_h = fitted_media_size(cropped_width, cropped_height, width, height, scale=scale)
    visible = min(shown_w, width) * min(shown_h, height)
    if visible <= 0 or shown_w * shown_h < visible * 1.3:
        return ""   # presque tout est visible : rien à gagner
    s = f"{scale:.6f}"
    half_w, half_h = width / 2.0, height / 2.0
    # Agrandir en YUV 4:2:0 (avec alpha) est 2,5 fois plus rapide qu'en RGBA
    # (mesuré) ; une image déjà en RGBA (fond vert, effets) le reste.
    working = "rgba" if (clip.chroma_enabled or clip.effects) else "yuva420p"
    margin_x = f"(ceil(max(0,{half_w + abs(position_x):.3f}/{s}-iw/2))+2)"
    margin_y = f"(ceil(max(0,{half_h + abs(position_y):.3f}/{s}-ih/2))+2)"
    return (
        f"format={working},"
        f"pad=w='iw+2*{margin_x}':h='ih+2*{margin_y}':x='(ow-iw)/2':y='(oh-ih)/2':"
        "color=black@0,"
        f"crop=w='round({width}/{s})':h='round({height}/{s})':"
        f"x='round(iw/2-{half_w + position_x:.3f}/{s})':"
        f"y='round(ih/2-{half_h + position_y:.3f}/{s})':exact=1,"
        f"scale={width}:{height}:flags=bicubic"
    )


def _cutout_working_size(clip, media, width: int, height: int) -> tuple[int, int] | None:
    """Taille utile de la source pour le détourage (V0.12.6), ou None.

    Le clip n'est jamais montré plus grand que (taille ajustée × plus grande
    échelle) : au-delà, les pixels de la source sont perdus à la réduction.
    Le flou et le masque sont proportionnels à l'image (comme dans le
    lecteur, qui travaille déjà à taille réduite).
    """

    if not getattr(media, "width", 0) or not getattr(media, "height", 0):
        return None
    cropped_width, cropped_height = cropped_source_size(clip, media.width, media.height)
    cropped_width, cropped_height = max(1.0, float(cropped_width)), max(1.0, float(cropped_height))
    fit = min(width / cropped_width, height / cropped_height)
    scales = [float(clip.scale_percent)] + [
        float(k.value) for k in clip.keyframes_for("scale_percent")]
    factor = fit * max(scales) / 100.0 * 1.05   # petite marge contre le double ré-échantillonnage
    if factor >= 0.8:
        return None
    return (max(2, int(ceil(media.width * factor))), max(2, int(ceil(media.height * factor))))


def _direct_zoompan_filter(clip, media, width: int, height: int, fps: str,
                           position_scale_x: float, position_scale_y: float) -> str:
    """Zoom animé d'un clip opaque de la piste du bas, en YUV (V0.12.6).

    Avant : image ajustée → RGBA → toile transparente de la taille du cadre →
    ``zoompan`` sur toute la toile → superposition à la position. Ici on
    calcule d'avance la zone de l'image ajustée que l'animation montre
    (union des fenêtres de toutes les images, au format du cadre), on la
    découpe (marges noires si elle déborde : sur la piste du bas, transparent
    = noir) et ``zoompan`` travaille dessus en YUV, position comprise ; la
    bande découverte par la position reste noire (``fillborders``), comme
    avant. "" si le cas ne s'applique pas (position animée, zoom trop
    fort, image trop réduite…) : ancienne méthode.
    """

    from fractions import Fraction
    from math import floor, gcd

    if media is None or not getattr(media, "width", 0) or not getattr(media, "height", 0):
        return ""
    try:
        rate = float(Fraction(str(fps)))
    except (ValueError, ZeroDivisionError):
        return ""
    if rate <= 0:
        return ""
    width, height = int(width), int(height)
    frames = max(1, int(ceil(clip.duration_us * rate / 1_000_000)))
    times = [clip.timeline_start_us + min(clip.duration_us, round(k * 1_000_000 / rate))
             for k in range(frames + 1)]
    xs = [clip.property_value_at("position_x", at) * position_scale_x for at in times]
    ys = [clip.property_value_at("position_y", at) * position_scale_y for at in times]
    if max(xs) - min(xs) >= 0.01 or max(ys) - min(ys) >= 0.01:
        return ""   # position animée : la bande noire devrait bouger
    px, py = xs[0], ys[0]
    scales = [clip.property_value_at("scale_percent", at) / 100.0 for at in times]
    if min(scales) < 0.05:
        return ""
    cropped_width, cropped_height = cropped_source_size(clip, media.width, media.height)
    # Taille exacte de ``scale=W:H:force_original_aspect_ratio=decrease``
    # (av_rescale arrondit au plus proche ; pas d'arrondi au pair).
    cropped_width, cropped_height = max(1, int(cropped_width)), max(1, int(cropped_height))
    fitted_w = min(width, (height * cropped_width + cropped_height // 2) // cropped_height)
    fitted_h = min(height, (width * cropped_height + cropped_width // 2) // cropped_width)
    off_x, off_y = (width - fitted_w) // 2, (height - fitted_h) // 2
    # Fenêtre montrée (repère du cadre) : gauche = W/2 - W/(2s) - px/s.
    lefts = [width / 2.0 - width / (2.0 * s) - px / s for s in scales]
    tops = [height / 2.0 - height / (2.0 * s) - py / s for s in scales]
    left, top = min(lefts), min(tops)
    right = max(x + width / s for x, s in zip(lefts, scales))
    bottom = max(y + height / s for y, s in zip(tops, scales))
    margin = 4.0
    need_w = max(right - left, (bottom - top) * width / height) + 2 * margin
    unit = gcd(width, height)
    unit_w, unit_h = width // unit, height // unit
    count = int(ceil(need_w / (2 * unit_w)))
    region_w, region_h = 2 * count * unit_w, 2 * count * unit_h
    if region_w > 1.5 * width or region_h > 1.5 * height:
        return ""   # fortes réductions ou grands déplacements : ancienne méthode
    if max(scales) * region_w / width > 9.9:
        return ""   # zoompan plafonne à 10
    centre_x, centre_y = (left + right) / 2.0, (top + bottom) / 2.0
    # Coordonnées dans l'image ajustée, paires (sous-échantillonnage 4:2:0).
    image_x = int(floor((centre_x - region_w / 2.0 - off_x) / 2.0)) * 2
    image_y = int(floor((centre_y - region_h / 2.0 - off_y) / 2.0)) * 2
    region_x, region_y = image_x + off_x, image_y + off_y
    pad_left, pad_top = max(0, -image_x), max(0, -image_y)
    # 2 px de jeu : la taille réelle d'ajustement peut différer d'un pixel.
    pad_right = max(0, image_x + region_w - (fitted_w - 2))
    pad_bottom = max(0, image_y + region_h - (fitted_h - 2))
    parts = ["format=yuv420p"]
    if pad_left or pad_top or pad_right or pad_bottom:
        pad_right += pad_right % 2
        pad_bottom += pad_bottom % 2
        parts.append(
            f"pad=w=iw+{pad_left + pad_right}:h=ih+{pad_top + pad_bottom}:"
            f"x={pad_left}:y={pad_top}:color=black"
        )
    parts.append(f"crop={region_w}:{region_h}:{image_x + pad_left}:{image_y + pad_top}")
    # En 4:2:0, zoompan recadre au pixel PAIR : la zone est doublée pour
    # garder le pas d'un pixel du cadre (comme l'ancienne toile RGBA).
    parts.append("scale=iw*2:ih*2:flags=bicubic")
    zoom = keyframe_expression(clip.transform_keyframes, "scale_percent", time_expression="it",
                               value_scale=0.01 * region_w / width)
    # Dans la zone doublée : x = 2 × (gauche - region_x), avec
    # W/(2s) = iw/zoom/2 et px/s = px × iw / (W × zoom).
    parts.append(
        f"zoompan=z='{zoom}':"
        f"x='{width - 2.0 * region_x:.4f}-iw/zoom/2-({px:.4f})*iw/({width}*zoom)':"
        f"y='{height - 2.0 * region_y:.4f}-ih/zoom/2-({py:.4f})*ih/({height}*zoom)':"
        f"d=1:s={width}x{height}:fps={fps}"
    )
    # Comme avant, l'image zoomée ne dépasse pas le cadre AVANT d'être
    # déplacée : la bande découverte par le déplacement reste noire.
    bx, by = int(px), int(py)   # même troncature qu'overlay
    borders = {"left": max(0, bx), "right": max(0, -bx),
               "top": max(0, by), "bottom": max(0, -by)}
    borders = {k: min(v, width if k in ("left", "right") else height)
               for k, v in borders.items() if v > 0}
    if borders:
        # crop + pad (pad respecte la plage de couleurs négociée ; fillborders
        # écrivait un noir « TV » dans une image « plage complète » : gris).
        bl, br = borders.get("left", 0), borders.get("right", 0)
        bt, bb = borders.get("top", 0), borders.get("bottom", 0)
        if bl + br >= width or bt + bb >= height:
            return ""
        parts.append(f"crop=w={width - bl - br}:h={height - bt - bb}:x={bl}:y={bt},"
                     f"pad=w={width}:h={height}:x={bl}:y={bt}:color=black")
    return ",".join(parts)


def _video_post_lines(settings: ExportSettings, source: str) -> list[str]:
    """Zone, fitting into another shape and GIF palette (V0.6.0).

    Without any of them the historical ``null`` line is produced unchanged.
    """

    lines: list[str] = []
    current = source
    if settings.has_range:
        lines.append(
            f"[{current}]trim=start={_seconds_text(settings.range_start_us)}:"
            f"end={_seconds_text(settings.range_end_us)},setpts=PTS-STARTPTS[vpost_range]"
        )
        current = "vpost_range"
    out_w, out_h = settings.final_width, settings.final_height
    if (out_w, out_h) != (settings.width, settings.height):
        if settings.fit_mode == "follow" and settings.follow_command_file:
            lines.append(
                f"[{current}]sendcmd=f='{settings.follow_command_file}',"
                f"crop@follow={out_w}:{out_h}:(iw-{out_w})/2:(ih-{out_h})/2,"
                f"setsar=1[vpost_fit]"
            )
        elif settings.fit_mode in ("crop", "follow"):
            lines.append(
                f"[{current}]crop={out_w}:{out_h}:(iw-{out_w})/2:(ih-{out_h})/2,"
                f"setsar=1[vpost_fit]"
            )
        elif settings.fit_mode == "blur":
            small_w = max(16, out_w // 4 // 2 * 2)
            small_h = max(16, out_h // 4 // 2 * 2)
            radius = max(1, min(12, min(small_w, small_h) // 2 - 1))
            lines.append(f"[{current}]split=2[vpost_fg][vpost_bgsrc]")
            lines.append(
                f"[vpost_bgsrc]scale={small_w}:{small_h}:force_original_aspect_ratio=increase,"
                f"crop={small_w}:{small_h},boxblur={radius}:2,"
                f"scale={out_w}:{out_h},eq=brightness=-0.06,setsar=1[vpost_bg]"
            )
            lines.append(
                "[vpost_bg][vpost_fg]overlay=x=(W-w)/2:y=(H-h)/2,setsar=1[vpost_fit]"
            )
        else:
            lines.append(
                f"[{current}]pad={out_w}:{out_h}:({out_w}-iw)/2:({out_h}-ih)/2:color=black,"
                f"setsar=1[vpost_fit]"
            )
        current = "vpost_fit"
    if settings.video_codec == "gif":
        lines.append(f"[{current}]split=2[vpost_g1][vpost_g2]")
        lines.append("[vpost_g1]palettegen=stats_mode=diff[vpost_pal]")
        lines.append(
            "[vpost_g2][vpost_pal]paletteuse=dither=bayer:bayer_scale=4:"
            "diff_mode=rectangle[vout]"
        )
        return lines
    lines.append(f"[{current}]null[vout]")
    return lines


def _audio_range_filter(settings: ExportSettings) -> str:
    if not settings.has_range:
        return ""
    return (
        f",atrim=start={_seconds_text(settings.range_start_us)}:"
        f"end={_seconds_text(settings.range_end_us)},asetpts=PTS-STARTPTS"
    )


SEGMENT_MERGE_GAP_US = 1_000_000


@dataclass
class _Job:
    """Un FFmpeg de l'export en morceaux (V0.16.2)."""

    command: list[str]
    path: Path
    length_us: int
    fallback: list[str] | None = None     # la même chose, tout au processeur
    name: str = ""
    done_us: int = 0
    elapsed_s: float = 0.0
    retried: bool = False
    software: bool = False
    finished: bool = False
    tail: deque = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        self.tail = deque(maxlen=40)


class _JobFeed:
    """Morceaux ajoutés pendant que les premiers s'encodent déjà."""

    def __init__(self, total_us: int) -> None:
        self.jobs: list[_Job] = []
        self.total_us = max(1, int(total_us))
        self.closed = False
        self.error: ExportError | None = None
        self.card_failures = 0
        self.card_disabled = False
        self.started = time.monotonic()

    def add(self, job: _Job) -> None:
        self.jobs.append(job)

    def close(self) -> None:
        self.closed = True

    def report(self) -> dict:
        video = [job for job in self.jobs if job.length_us > 0]
        slow = sorted(video, key=lambda job: job.elapsed_s, reverse=True)[:5]
        return {
            "jobs": len(self.jobs),
            "wall_s": round(time.monotonic() - self.started, 1),
            "work_s": round(sum(job.elapsed_s for job in self.jobs), 1),
            "retried": [job.name for job in self.jobs if job.retried],
            "software": sum(1 for job in video if job.software),
            "card_disabled": self.card_disabled,
            "slowest": [[job.name, round(job.elapsed_s, 1),
                         round(job.length_us / 1_000_000, 1)] for job in slow],
        }


def _limited_audio(script: str) -> str:
    """V0.16.2 : limiteur à -1 dB en sortie du son exporté. Une chanson déjà
    mixée au maximum ressortait à +1,4 dB après l'AAC : craquements sur les
    passages forts (export de Clément). Sans effet sous -1 dB."""

    if "[aout]" not in script or "[aout_lim]" in script:
        return script
    body = script.replace("[aout]", "[aout_lim]").rstrip().rstrip(";")
    return body + ";\n[aout_lim]alimiter=limit=0.891:attack=3:release=60:level=disabled[aout]\n"


def _audible_project(project: Project) -> Project:
    """Copie sans les clips qui ne donnent aucun son (V0.15.1).

    Le son de l'export parallèle ouvrait une entrée FFmpeg par clip vidéo,
    même coupé (montage musique : 160 rushs muets pour une seule musique).
    Le dernier clip est gardé : la durée du montage ne change pas.
    """

    clips = project.timeline.clips
    if not clips:
        return project
    last = max(clips, key=lambda c: int(c.timeline_end_us))

    def silent(clip) -> bool:
        media = project.media.get(clip.media_id)
        return bool(clip.muted or media is None or not media.has_audio)

    if not any(silent(c) and c is not last for c in clips):
        return project
    keep = {c.id for c in clips if c is last or not silent(c)}
    copy = Project.from_dict(project.to_dict(include_sequences=False))
    copy.timeline.clips = [c for c in copy.timeline.clips if c.id in keep]
    return copy


def _video_arguments(settings: ExportSettings) -> list[str]:
    arguments = _preset_video_arguments(settings)
    pixel = _preset_pixel_format(settings)
    if pixel:
        arguments += ["-pix_fmt", pixel]
    return arguments


def _audio_arguments(settings: ExportSettings) -> list[str]:
    return _preset_audio_arguments(settings)


def _audio_speed_filter(speed_percent: float, preserve_pitch: bool, sample_rate: int) -> str:
    speed = max(
        0.25,
        min(MAX_RENDER_SPEED_PERCENT / 100.0, float(speed_percent) / 100.0),
    )
    if not preserve_pitch:
        return f"asetrate={max(8000, round(sample_rate * speed))},aresample={sample_rate}"
    factors: list[float] = []
    remaining = speed
    while remaining < 0.5 - 1e-9:
        factors.append(0.5)
        remaining /= 0.5
    while remaining > 2.0 + 1e-9:
        factors.append(2.0)
        remaining /= 2.0
    factors.append(remaining)
    return ",".join(f"atempo={value:.9f}" for value in factors if abs(value - 1.0) > 1e-9) or "anull"


def _grid_frame(value_us: int, fps_num: int, fps_den: int) -> int:
    return int(round(int(value_us) * fps_num / (1_000_000 * fps_den)))


def _seconds_text(value_us: int) -> str:
    return f"{us_to_seconds(value_us):.6f}"


def _gpu_export_blocked(clip) -> bool:
    return bool(
        clip.crop_left_percent or clip.crop_right_percent or clip.crop_top_percent
        or clip.crop_bottom_percent or clip.masks or clip.chroma_enabled or clip.subject_mode
        or clip.stabilize_mode or clip.auto_reframe or clip.effects or clip.is_freeze_frame
        # V0.16.2 : zoom ou position animés (zooms punch du montage musique) :
        # le recadrage animé est calculé en pixels de l'original (« Invalid too
        # big … 738x1312 » chez Clément).
        or clip.transform_keyframes
        or any(values for values in (clip.property_keyframes or {}).values())
    )


def _gpu_export_max_scale(clip) -> float:
    values = [float(clip.scale_percent or 100.0)]
    values += [float(k.scale_percent) for k in (clip.transform_keyframes or [])]
    for k in (clip.property_keyframes or {}).get("scale_percent", []) or []:
        values.append(float(getattr(k, "value", 100.0)))
    return max(values) / 100.0


def _filter_stream_script(content: str, stream: str) -> str:
    """Select one independent branch of the combined export graph.

    Video effects can create intermediate labels that do not start with the
    historical ``vbase``/``vmix`` prefixes (partial LUT branches are the
    important example).  Classifying the small, explicit set of audio filters
    and treating every other line as video keeps those branches connected in
    the two-pass keyframed exporter.
    """

    lines = [line.strip() for line in content.split(";\n") if line.strip()]

    def is_audio_line(line: str) -> bool:
        audio_tokens = (
            "anullsrc=",
            "anull",
            ":a:0]",
            "atrim=",
            "asetpts=",
            "volume=",
            "[abase]",
            "[aout]",
            "aresample=",
            "aformat=",
            "afade=",
            "amix=",
            "asplit=",
            "adelay=",
            "atempo=",
            "sidechaincompress=",
            "afftdn=",
            "acompressor=",
            "alimiter=",
            "highpass=",
            "lowpass=",
        )
        return any(token in line for token in audio_tokens)

    if stream == "video":
        selected = [line for line in lines if not is_audio_line(line)]
    elif stream == "audio":
        selected = [line for line in lines if is_audio_line(line)]
    else:
        raise ValueError(f"Flux inconnu : {stream}")
    return ";\n".join(selected) + "\n"


def _video_fade_filters(clip: TimelineClip) -> str:
    filters: list[str] = []
    if clip.video_fade_in_us > 0:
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
    if clip.audio_fade_in_us > 0:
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
    expression = property_keyframe_expression(
        keyframes,
        time_expression="t",
    )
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


def _safe_int(value: str) -> int:
    try:
        return int(value)
    except ValueError:
        return 0


def _fit_inside_1080p(width: int, height: int) -> tuple[int, int]:
    width = max(2, int(width))
    height = max(2, int(height))
    max_width, max_height = (1920, 1080) if width >= height else (1080, 1920)
    ratio = min(1.0, max_width / width, max_height / height)
    fitted_width = max(2, int(width * ratio) // 2 * 2)
    fitted_height = max(2, int(height * ratio) // 2 * 2)
    return fitted_width, fitted_height


def _fps_text(numerator: int, denominator: int) -> str:
    value = numerator / max(1, denominator)
    return f"{value:.2f}".rstrip("0").rstrip(".")
