"""Local analysis engines used by Cuvio's IA workspace."""

from .silence_detector import (
    SilenceAnalysisConfig,
    SilenceAnalysisResult,
    SilenceProposal,
    analyze_frame_levels,
)
from .autozoom import AutoZoomConfig, build_autozoom_keyframes, speech_ranges
from .face_tracking import (
    FaceTrackPoint,
    FaceTrackingResult,
    face_position_at,
    stabilize_face_track,
)
from .scene_detection import (
    SceneCut,
    SceneDetectionConfig,
    SceneDetectionResult,
    composition_distance,
    detect_persistent_scene_changes,
    frame_composition_signature,
    normalized_scene_times,
)

__all__ = [
    "SilenceAnalysisConfig",
    "SilenceAnalysisResult",
    "SilenceProposal",
    "analyze_frame_levels",
    "AutoZoomConfig",
    "build_autozoom_keyframes",
    "speech_ranges",
    "FaceTrackPoint",
    "FaceTrackingResult",
    "face_position_at",
    "stabilize_face_track",
    "SceneCut",
    "SceneDetectionConfig",
    "SceneDetectionResult",
    "composition_distance",
    "detect_persistent_scene_changes",
    "frame_composition_signature",
    "normalized_scene_times",
]
