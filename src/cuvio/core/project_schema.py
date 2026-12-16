from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Callable

from cuvio.core.exceptions import ProjectFormatError


LEGACY_PROJECT_SCHEMA_VERSION = 1
CURRENT_PROJECT_SCHEMA_VERSION = 2

# V0.4.6.0 reserves the feature-negotiation contract but deliberately does not
# enable native titles yet. A later Cuvio build will add ``native_titles``
# only when its model and renderer are actually available.
SUPPORTED_PROJECT_FEATURES: frozenset[str] = frozenset(
    {
        "native_titles",
        "native_title_styles_v2",
        "native_title_animation_v1",
        "native_title_animation_composition_v1",
        "native_title_visuals_v3",
        "bundled_title_fonts_v1",
        "subtitle_track_v1",
        "subtitle_languages_v1",
        "speakers_v1",
        "markers_v1",
        "sequences_v1",
    }
)


@dataclass(frozen=True, slots=True)
class ProjectMigrationReport:
    source_version: int
    target_version: int
    applied_steps: tuple[str, ...] = ()

    @property
    def migrated(self) -> bool:
        return self.source_version != self.target_version


def _looks_like_schema_v1(payload: dict[str, Any]) -> bool:
    """Recognise projects written before the schema marker was mandatory."""

    return (
        isinstance(payload.get("project"), dict)
        and isinstance(payload.get("timeline"), dict)
        and isinstance(payload.get("media", []), list)
    )


def detect_project_schema_version(payload: dict[str, Any]) -> int:
    raw_version = payload.get("schema_version")
    if raw_version is None and _looks_like_schema_v1(payload):
        return LEGACY_PROJECT_SCHEMA_VERSION
    if isinstance(raw_version, bool) or not isinstance(raw_version, int):
        raise ProjectFormatError(
            f"Version de projet invalide : {raw_version!r}."
        )
    return raw_version


def _migrate_v1_to_v2(payload: dict[str, Any]) -> dict[str, Any]:
    timeline = payload.get("timeline")
    if not isinstance(timeline, dict):
        raise ProjectFormatError("La timeline du projet est absente ou invalide.")

    # The field is reserved now so enabling TitleClip later does not require a
    # second structural migration. It remains empty in V0.4.6.0 and therefore
    # cannot alter the visual or audible result of a legacy project.
    timeline.setdefault("title_clips", [])
    payload.setdefault("required_features", [])
    payload["schema_version"] = 2
    return payload


_MIGRATIONS: dict[int, Callable[[dict[str, Any]], dict[str, Any]]] = {
    1: _migrate_v1_to_v2,
}


def migrate_project_payload(
    source: dict[str, Any],
) -> tuple[dict[str, Any], ProjectMigrationReport]:
    """Return a migrated deep copy; never mutate the caller's payload."""

    if not isinstance(source, dict):
        raise ProjectFormatError("Le fichier projet doit contenir un objet JSON.")

    payload = deepcopy(source)
    source_version = detect_project_schema_version(payload)
    if source_version > CURRENT_PROJECT_SCHEMA_VERSION:
        raise ProjectFormatError(
            "Ce projet a été créé par une version plus récente de Cuvio "
            f"(schéma {source_version})."
        )
    if source_version < LEGACY_PROJECT_SCHEMA_VERSION:
        raise ProjectFormatError(
            f"Version de projet non prise en charge : {source_version!r}."
        )

    current = source_version
    steps: list[str] = []
    while current < CURRENT_PROJECT_SCHEMA_VERSION:
        migration = _MIGRATIONS.get(current)
        if migration is None:
            raise ProjectFormatError(
                f"Aucune migration n'est disponible depuis le schéma {current}."
            )
        payload = migration(payload)
        next_version = detect_project_schema_version(payload)
        if next_version != current + 1:
            raise ProjectFormatError(
                f"Migration de projet invalide : {current} vers {next_version}."
            )
        steps.append(f"v{current}->v{next_version}")
        current = next_version

    payload["required_features"] = list(validate_required_features(payload))
    return payload, ProjectMigrationReport(
        source_version=source_version,
        target_version=current,
        applied_steps=tuple(steps),
    )


def validate_required_features(payload: dict[str, Any]) -> tuple[str, ...]:
    """Validate feature negotiation without mutating the supplied payload."""

    raw_features = payload.get("required_features", [])
    if not isinstance(raw_features, list) or any(
        not isinstance(item, str) or not item.strip() for item in raw_features
    ):
        raise ProjectFormatError("La liste des fonctionnalités du projet est invalide.")
    features = tuple(dict.fromkeys(item.strip() for item in raw_features))
    unsupported = sorted(set(features) - SUPPORTED_PROJECT_FEATURES)
    if unsupported:
        raise ProjectFormatError(
            "Ce projet utilise des fonctionnalités non prises en charge par "
            f"cette version de Cuvio : {', '.join(unsupported)}."
        )
    return features
