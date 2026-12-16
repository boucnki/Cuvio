from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable

from cuvio.core.exceptions import AnalysisCancelled, AnalysisError
from cuvio.core.models import MediaAsset, TimelineClip
from cuvio.engines.ai import (
    AutoZoomConfig,
    FaceTrackingResult,
    SilenceAnalysisResult,
    build_autozoom_keyframes,
    speech_ranges,
)
from cuvio.services.face_tracking_service import FaceTrackingService
from cuvio.services.diagnostic_service import diagnostic_log
from cuvio.services.silence_analysis_service import SilenceAnalysisService


@dataclass(frozen=True, slots=True)
class AutoZoomAnalysisResult:
    silence: SilenceAnalysisResult
    face_tracking: FaceTrackingResult

    @property
    def clip_id(self) -> str:
        return self.silence.clip_id


class AutoZoomService:
    """Analyze a clip locally and turn speech regions into scale keyframes."""

    def __init__(
        self,
        silence_service: SilenceAnalysisService | None = None,
        face_service: FaceTrackingService | None = None,
    ) -> None:
        self.silence_service = silence_service or SilenceAnalysisService()
        self.face_service = face_service or FaceTrackingService(
            tools=self.silence_service.tools
        )

    def generate(
        self,
        media: MediaAsset,
        clip: TimelineClip,
        config: AutoZoomConfig,
        *,
        sequence_width: int = 1920,
        sequence_height: int = 1080,
        progress: Callable[[int], None] | None = None,
        cancel_event: threading.Event | None = None,
        replace_existing: bool = True,
    ):
        started_at = time.monotonic()
        settings = config.normalized()
        diagnostic_log(
            "autozoom_analysis_start",
            clip_id=clip.id,
            media_id=media.id,
            media=media.filename,
            timeline_start_us=clip.timeline_start_us,
            source_in_us=clip.source_in_us,
            source_out_us=clip.source_out_us,
            sequence_size=[sequence_width, sequence_height],
            media_size=[media.width, media.height],
            config={
                "intensity_percent": settings.intensity_percent,
                "minimum_speech_ms": settings.minimum_speech_ms,
                "transition_ms": settings.transition_ms,
                "face_tracking_enabled": settings.face_tracking_enabled,
            },
            replace_existing=bool(replace_existing),
            existing_keyframes=[item.to_dict() for item in clip.transform_keyframes],
        )
        if not media.has_video:
            raise AnalysisError("L’autozoom nécessite un clip vidéo.")
        if not media.has_audio:
            raise AnalysisError("L’autozoom utilise la piste audio du clip pour repérer la parole.")
        cancelled = cancel_event or threading.Event()
        report = progress or (lambda _value: None)
        if cancelled.is_set():
            raise AnalysisCancelled()

        minimum_speech_us = settings.minimum_speech_ms * 1_000
        if clip.duration_us < minimum_speech_us:
            silence = SilenceAnalysisResult(
                clip_id=clip.id,
                media_id=media.id,
                timeline_start_us=clip.timeline_start_us,
                source_in_us=clip.source_in_us,
                clip_duration_us=clip.duration_us,
                effective_threshold_db=-38.0,
                noise_floor_db=-120.0,
                proposals=(),
            )
            face_tracking = FaceTrackingResult(
                clip_id=clip.id,
                points=(),
                sampled_frames=0,
                detected_frames=0,
                available=True,
                detail="Clip trop court pour un mouvement d’autozoom fluide.",
            )
            report(100)
            diagnostic_log(
                "autozoom_analysis_skipped",
                clip_id=clip.id,
                reason="clip_too_short",
                clip_duration_us=clip.duration_us,
                minimum_speech_us=minimum_speech_us,
                duration_ms=round((time.monotonic() - started_at) * 1_000),
            )
            return [], AutoZoomAnalysisResult(silence, face_tracking)

        # Reuse the conservative local detector. Margins are intentionally
        # small so the zoom follows speech without eating into its first words.
        from cuvio.engines.ai import SilenceAnalysisConfig

        silence = self.silence_service.analyze(
            media,
            clip,
            SilenceAnalysisConfig(
                threshold_db=-38.0,
                min_silence_ms=450,
                margin_before_ms=0,
                margin_after_ms=0,
                adaptive_threshold=True,
            ),
            progress=lambda value: report(round(value * 0.54)),
            cancel_event=cancelled,
        )
        if cancelled.is_set():
            raise AnalysisCancelled()
        spoken_ranges = speech_ranges(
            silence,
            minimum_speech_ms=settings.minimum_speech_ms,
        )
        if not spoken_ranges:
            face_tracking = FaceTrackingResult(
                clip_id=clip.id,
                points=(),
                sampled_frames=0,
                detected_frames=0,
                available=True,
                detail="Aucune parole assez longue ; suivi du visage ignoré.",
            )
        elif settings.face_tracking_enabled:
            face_tracking = self.face_service.analyze(
                media,
                clip,
                progress=lambda value: report(55 + round(value * 0.40)),
                cancel_event=cancelled,
            )
        else:
            face_tracking = FaceTrackingResult(
                clip_id=clip.id,
                points=(),
                sampled_frames=0,
                detected_frames=0,
                available=True,
                detail="Suivi du visage désactivé.",
            )
        if cancelled.is_set():
            raise AnalysisCancelled()
        report(97)
        base = (
            clip.transform_keyframes[0]
            if not replace_existing and clip.transform_keyframes
            else None
        )
        keyframes = build_autozoom_keyframes(
            silence,
            base_position_x=base.position_x if base else clip.position_x,
            base_position_y=base.position_y if base else clip.position_y,
            base_scale_percent=base.scale_percent if base else clip.scale_percent,
            config=settings,
            face_points=face_tracking.points,
            media_width=media.width,
            media_height=media.height,
            sequence_width=sequence_width,
            sequence_height=sequence_height,
        )
        report(100)
        diagnostic_log(
            "autozoom_analysis_complete",
            clip_id=clip.id,
            duration_ms=round((time.monotonic() - started_at) * 1_000),
            speech_proposals=len(silence.proposals),
            silence_result=silence.to_dict(),
            face_tracking=face_tracking.to_dict(),
            keyframes=[item.to_dict() for item in keyframes],
        )
        return keyframes, AutoZoomAnalysisResult(silence, face_tracking)

    def cancel(self) -> None:
        self.silence_service.cancel()
        self.face_service.cancel()


__all__ = ["AutoZoomAnalysisResult", "AutoZoomService"]
