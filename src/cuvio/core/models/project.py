from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any

from cuvio import __version__ as CUVIO_VERSION
from cuvio.core.project_schema import (
    CURRENT_PROJECT_SCHEMA_VERSION,
    detect_project_schema_version,
    migrate_project_payload,
    validate_required_features,
)
from uuid import uuid4

from .marker import Marker
from .sequence import SEQUENCE_KEYS, SequenceSlot
from .media import MediaAsset
from .subtitle import (
    Speaker,
    SubtitleCue,
    SubtitleLanguageTrack,
    SubtitleTrackSettings,
    normalized_subtitles,
)
from .timeline import Timeline


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass(slots=True)
class ProjectSettings:
    width: int = 1920
    height: int = 1080
    fps_numerator: int = 25
    fps_denominator: int = 1
    audio_sample_rate: int = 48_000
    # V0.14.6 : séquence neuve ; le premier clip vidéo posé fixe son format et
    # sa fréquence (comme Premiere). Faux dès qu'on règle le format soi-même.
    format_auto: bool = False

    def to_dict(self) -> dict[str, int]:
        data = asdict(self)
        if not self.format_auto:
            data.pop("format_auto", None)
        else:
            data["format_auto"] = True
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ProjectSettings:
        return cls(
            width=int(data.get("width", 1920)),
            height=int(data.get("height", 1080)),
            fps_numerator=int(data.get("fps_numerator", 25)),
            fps_denominator=max(1, int(data.get("fps_denominator", 1))),
            audio_sample_rate=int(data.get("audio_sample_rate", 48_000)),
            format_auto=bool(data.get("format_auto", False)),
        )


@dataclass(slots=True)
class Project:
    name: str = "Projet sans titre"
    id: str = field(default_factory=lambda: str(uuid4()))
    settings: ProjectSettings = field(default_factory=ProjectSettings)
    media: dict[str, MediaAsset] = field(default_factory=dict)
    timeline: Timeline = field(default_factory=Timeline)
    subtitles: list[SubtitleCue] = field(default_factory=list)
    subtitle_timeline_signature: str = ""
    subtitle_track: SubtitleTrackSettings = field(default_factory=SubtitleTrackSettings)
    # V0.13.0 : langue de la piste active (« » = inconnue), langue d'origine
    # si elle a été traduite, et pistes des autres langues.
    subtitle_language: str = ""
    subtitle_translated_from: str = ""
    subtitle_languages: list[SubtitleLanguageTrack] = field(default_factory=list)
    # V0.13.3 : personnes qui parlent, et leurs couleurs dans les sous-titres.
    speakers: list[Speaker] = field(default_factory=list)
    subtitle_speaker_colors: bool = False
    required_features: list[str] = field(default_factory=list)
    # V0.14.4 : marqueurs (chapitres YouTube, navigation).
    markers: list = field(default_factory=list)
    # V0.14.6 : séquences du projet ; celle dont ``data`` est None est ouverte
    # et ses données sont les champs ci-dessus.
    sequences: list[SequenceSlot] = field(default_factory=lambda: [SequenceSlot()])
    created_at: str = field(default_factory=_utc_now)
    modified_at: str = field(default_factory=_utc_now)

    def __post_init__(self) -> None:
        self._repair_sequences()

    # -- séquences (V0.14.6) -----------------------------------------------------

    def _repair_sequences(self) -> None:
        if not self.sequences:
            self.sequences = [SequenceSlot()]
        open_slots = [slot for slot in self.sequences if slot.data is None]
        if not open_slots:
            self.sequences[0].data = None
        for slot in open_slots[1:]:
            # Deux séquences « ouvertes » : la seconde reçoit une copie vide.
            slot.data = Project().capture_sequence()

    @property
    def active_sequence(self) -> SequenceSlot:
        return next(slot for slot in self.sequences if slot.data is None)

    @property
    def active_sequence_id(self) -> str:
        return self.active_sequence.id

    def sequence(self, sequence_id: str) -> SequenceSlot | None:
        return next((slot for slot in self.sequences if slot.id == sequence_id), None)

    def capture_sequence(self) -> dict[str, Any]:
        """Les données de la séquence ouverte, au format du fichier projet."""

        full = self.to_dict(include_sequences=False)
        payload = {key: full[key] for key in SEQUENCE_KEYS if key in full}
        payload["settings"] = dict(full["project"]["settings"])
        payload["required_features"] = list(full.get("required_features", []))
        return payload

    def load_sequence(self, payload: dict[str, Any]) -> None:
        """Remplace les champs de séquence par ``payload`` (sans toucher aux médias)."""

        synthetic: dict[str, Any] = {
            "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
            "required_features": list(payload.get("required_features", []) or []),
            "project": {"settings": dict(payload.get("settings", {}) or {})},
            "media": [],
        }
        for key in SEQUENCE_KEYS:
            if key in payload:
                synthetic[key] = payload[key]
        loaded = Project.from_dict(synthetic)
        self.settings = loaded.settings
        self.timeline = loaded.timeline
        self.subtitles = loaded.subtitles
        self.subtitle_timeline_signature = loaded.subtitle_timeline_signature
        self.subtitle_track = loaded.subtitle_track
        self.subtitle_language = loaded.subtitle_language
        self.subtitle_translated_from = loaded.subtitle_translated_from
        self.subtitle_languages = loaded.subtitle_languages
        self.speakers = loaded.speakers
        self.subtitle_speaker_colors = loaded.subtitle_speaker_colors
        self.markers = loaded.markers
        for feature in loaded.required_features:
            if feature not in self.required_features:
                self.required_features.append(feature)

    def activate_sequence(self, sequence_id: str, *, playhead_us: int = 0) -> bool:
        """Ouvre une autre séquence ; range l'ouverte. Faux si rien ne change."""

        target = self.sequence(sequence_id)
        current = self.active_sequence
        if target is None or target is current:
            return False
        payload = self.capture_sequence()
        current.playhead_us = max(0, int(playhead_us))
        incoming = target.data or {}
        self.load_sequence(incoming)
        current.data = payload
        target.data = None
        return True

    def touch(self) -> None:
        self.modified_at = _utc_now()

    def to_dict(self, *, include_sequences: bool = True) -> dict[str, Any]:
        required_features = list(dict.fromkeys(self.required_features))
        if self.timeline.title_clips and "native_titles" not in required_features:
            required_features.append("native_titles")
        # Older V0.4.6 builds knew the basic title record but would silently
        # discard outline, shadow and background fields when re-saving it.
        # Negotiate the extended style contract explicitly to prevent loss.
        if (
            self.timeline.title_clips
            and "native_title_styles_v2" not in required_features
        ):
            required_features.append("native_title_styles_v2")
        advanced_title_properties = {
            "scale_x_percent",
            "scale_y_percent",
            "crop_left_percent",
            "crop_right_percent",
            "directional_blur_px",
            "directional_blur_angle_degrees",
        }
        if any(
            title.scale_x_percent != 100.0
            or title.scale_y_percent != 100.0
            or title.crop_left_percent != 0.0
            or title.crop_right_percent != 0.0
            or title.directional_blur_px != 0.0
            or title.directional_blur_angle_degrees != 0.0
            or bool(advanced_title_properties.intersection(title.property_keyframes))
            for title in self.timeline.title_clips
        ) and "native_title_animation_v1" not in required_features:
            required_features.append("native_title_animation_v1")
        if any(
            not title.animation.is_empty for title in self.timeline.title_clips
        ) and "native_title_animation_composition_v1" not in required_features:
            required_features.append("native_title_animation_composition_v1")
        if any(
            title.style.letter_spacing_px != 0.0
            or title.style.text_case != "normal"
            or title.style.fill_gradient_enabled
            or (
                title.style.secondary_outline_rgba[3] > 0.0
                and title.style.secondary_outline_width_px > 0.0
            )
            or (
                title.style.extrusion_rgba[3] > 0.0
                and title.style.extrusion_depth_px > 0.0
            )
            or (
                title.style.glow_rgba[3] > 0.0
                and title.style.glow_radius_px > 0.0
            )
            or title.style.decoration_line_enabled
            for title in self.timeline.title_clips
        ) and "native_title_visuals_v3" not in required_features:
            required_features.append("native_title_visuals_v3")
        bundled_font_families = {
            "inter",
            "manrope",
            "oswald",
            "playfair display",
            "lora",
            "space grotesk",
            "archivo black",
            "jetbrains mono",
        }
        if any(
            title.style.font_family.strip().casefold() in bundled_font_families
            for title in self.timeline.title_clips
        ) and "bundled_title_fonts_v1" not in required_features:
            required_features.append("bundled_title_fonts_v1")
        # Word timings and subtitle track settings would be silently dropped
        # by an older Cuvio re-saving the project: negotiate them.
        if (
            not self.subtitle_track.is_default()
            or any(cue.words for cue in self.subtitles)
        ) and "subtitle_track_v1" not in required_features:
            required_features.append("subtitle_track_v1")
        if self.subtitle_languages and "subtitle_languages_v1" not in required_features:
            required_features.append("subtitle_languages_v1")
        if (self.speakers or any(cue.speaker for cue in self.subtitles)) \
                and "speakers_v1" not in required_features:
            required_features.append("speakers_v1")
        if self.markers and "markers_v1" not in required_features:
            required_features.append("markers_v1")
        if include_sequences:
            # Une version plus ancienne perdrait les autres séquences en
            # réenregistrant : on le négocie.
            if len(self.sequences) > 1 and "sequences_v1" not in required_features:
                required_features.append("sequences_v1")
            for slot in self.sequences:
                for feature in (slot.data or {}).get("required_features", []) or []:
                    if feature not in required_features:
                        required_features.append(feature)
        data = {
            "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
            "application_version": CUVIO_VERSION,
            "required_features": required_features,
            "project": {
                "id": self.id,
                "name": self.name,
                "created_at": self.created_at,
                "modified_at": self.modified_at,
                "settings": self.settings.to_dict(),
            },
            "media": [asset.to_dict() for asset in self.media.values()],
            "timeline": self.timeline.to_dict(),
            "subtitles": [cue.to_dict() for cue in normalized_subtitles(self.subtitles)],
            "subtitle_timeline_signature": self.subtitle_timeline_signature,
            "subtitle_track": self.subtitle_track.to_dict(),
        }
        if self.subtitle_language or self.subtitle_languages:
            data["subtitle_language"] = self.subtitle_language
            data["subtitle_translated_from"] = self.subtitle_translated_from
            data["subtitle_languages"] = [item.to_dict() for item in self.subtitle_languages]
        if self.speakers or self.subtitle_speaker_colors:
            data["speakers"] = [speaker.to_dict() for speaker in self.speakers]
            data["subtitle_speaker_colors"] = bool(self.subtitle_speaker_colors)
        if self.markers:
            from cuvio.core.models.marker import sorted_markers

            data["markers"] = [marker.to_dict() for marker in sorted_markers(self.markers)]
        if include_sequences:
            data["active_sequence_id"] = self.active_sequence_id
            data["sequences"] = [slot.to_dict() for slot in self.sequences]
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Project:
        # Internal playback snapshots are already V2. Avoid deep-copying their
        # complete media/timeline payload on every Play; only legacy input pays
        # the one-time migration cost.
        if detect_project_schema_version(data) != CURRENT_PROJECT_SCHEMA_VERSION:
            data, _migration = migrate_project_payload(data)
        required_features = validate_required_features(data)
        project_data = data.get("project", {})
        media_items = [MediaAsset.from_dict(item) for item in data.get("media", [])]
        return cls(
            id=str(project_data.get("id") or uuid4()),
            name=str(project_data.get("name", "Projet sans titre")),
            created_at=str(project_data.get("created_at", _utc_now())),
            modified_at=str(project_data.get("modified_at", _utc_now())),
            settings=ProjectSettings.from_dict(project_data.get("settings", {})),
            media={asset.id: asset for asset in media_items},
            timeline=Timeline.from_dict(data.get("timeline", {})),
            subtitles=normalized_subtitles([
                SubtitleCue.from_dict(item)
                for item in data.get("subtitles", [])
                if isinstance(item, dict)
            ]),
            subtitle_timeline_signature=str(
                data.get("subtitle_timeline_signature", "")
            ),
            subtitle_track=SubtitleTrackSettings.from_dict(data.get("subtitle_track")),
            subtitle_language=str(data.get("subtitle_language", "") or ""),
            subtitle_translated_from=str(data.get("subtitle_translated_from", "") or ""),
            subtitle_languages=[
                SubtitleLanguageTrack.from_dict(item)
                for item in data.get("subtitle_languages", []) or []
                if isinstance(item, dict)
            ],
            speakers=[
                Speaker.from_dict(item) for item in data.get("speakers", []) or []
                if isinstance(item, dict) and item.get("id")
            ],
            subtitle_speaker_colors=bool(data.get("subtitle_speaker_colors", False)),
            required_features=list(required_features),
            markers=[
                Marker.from_dict(item) for item in data.get("markers", [])
                if isinstance(item, dict)
            ],
            sequences=_sequences_from(data),
        )


def _sequences_from(data: dict[str, Any]) -> list[SequenceSlot]:
    raw = data.get("sequences")
    if not isinstance(raw, list) or not raw:
        return [SequenceSlot()]
    slots = [SequenceSlot.from_dict(item) for item in raw if isinstance(item, dict)]
    if not slots:
        return [SequenceSlot()]
    active_id = str(data.get("active_sequence_id") or "")
    open_slots = [slot for slot in slots if slot.data is None]
    if active_id and any(slot.id == active_id for slot in open_slots):
        keep = active_id
    elif open_slots:
        keep = open_slots[0].id
    else:
        keep = ""
    if not keep:
        slots[0].data = None
        keep = slots[0].id
    for slot in slots:
        if slot.data is None and slot.id != keep:
            slot.data = {}
    return slots
