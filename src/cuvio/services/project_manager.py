from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from cuvio.core.exceptions import ProjectFormatError
from cuvio.core.models import Project
from cuvio.core.project_schema import (
    CURRENT_PROJECT_SCHEMA_VERSION,
    migrate_project_payload,
)
from cuvio.engines.timeline_engine import TimelineEngine


class ProjectManager:
    SCHEMA_VERSION = CURRENT_PROJECT_SCHEMA_VERSION

    def new_project(self, name: str = "Projet sans titre") -> Project:
        project = Project(name=name)
        # V0.14.6 : le premier clip vidéo posé fixera format et fréquence.
        project.settings.format_auto = True
        return project

    def save(self, project: Project, destination: str | Path) -> Path:
        path = Path(destination).expanduser().resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.name.lower().endswith((".cuvio.json", ".cutdeck.json")):
            if path.suffix.lower() == ".json":
                path = path.with_name(f"{path.stem}.cuvio.json")
            else:
                path = path.with_name(f"{path.name}.cuvio.json")

        self._update_relative_paths(project, path.parent)
        project.touch()
        payload = project.to_dict()
        encoded = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"

        temp_name: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                newline="\n",
                dir=path.parent,
                prefix=f".{path.name}.",
                suffix=".tmp",
                delete=False,
            ) as temp_file:
                temp_name = temp_file.name
                temp_file.write(encoded)
                temp_file.flush()
                os.fsync(temp_file.fileno())
            os.replace(temp_name, path)
        except OSError as exc:
            if temp_name:
                Path(temp_name).unlink(missing_ok=True)
            raise ProjectFormatError(
                f"Impossible d’enregistrer le projet : {exc}"
            ) from exc
        return path

    def load(self, source: str | Path) -> Project:
        path = Path(source).expanduser().resolve()
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ProjectFormatError(f"Impossible d’ouvrir ce projet : {exc}") from exc

        try:
            payload, _migration = migrate_project_payload(payload)
            project = Project.from_dict(payload)
            self._resolve_media_paths(project, path.parent)
            self._validate_project(project)
        except (AttributeError, KeyError, OverflowError, TypeError, ValueError) as exc:
            raise ProjectFormatError(
                f"Le projet est incomplet ou endommagé : {exc}"
            ) from exc
        return project

    def _validate_project(self, project: Project) -> None:
        fps_n = max(1, int(project.settings.fps_numerator))
        fps_d = max(1, int(project.settings.fps_denominator))
        engine = TimelineEngine(
            project.timeline,
            transition_tolerance_us=max(1, round(500_000 * fps_d / fps_n)),
        )
        for clip in project.timeline.clips:
            if clip.media_id not in project.media:
                raise ProjectFormatError(
                    "Un clip fait référence à un média absent du projet."
                )
            media = project.media[clip.media_id]
            if clip.source_out_us > media.duration_us + 1_000:
                raise ProjectFormatError(
                    "Un clip dépasse la durée de son média source."
                )
        engine.validate()

    @staticmethod
    def _update_relative_paths(project: Project, project_directory: Path) -> None:
        for asset in project.media.values():
            try:
                asset.relative_path = os.path.relpath(
                    asset.source_path, project_directory
                )
            except ValueError:
                asset.relative_path = None

    @staticmethod
    def _resolve_media_paths(project: Project, project_directory: Path) -> None:
        for asset in project.media.values():
            absolute = Path(asset.source_path)
            if absolute.is_file() or not asset.relative_path:
                continue
            relative_candidate = (project_directory / asset.relative_path).resolve()
            if relative_candidate.is_file():
                asset.source_path = str(relative_candidate)
