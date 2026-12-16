"""Modèles de projet (V0.14.4) : vlog YouTube, Short 9:16, podcast.

Un modèle règle le format, la fréquence et la piste de sous-titres d'un
nouveau projet. Il ne touche jamais à un projet existant.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from cuvio.core.models import Project
from cuvio.core.models.subtitle import SubtitleTrackSettings


@dataclass(frozen=True)
class ProjectTemplate:
    key: str
    label: str
    description: str
    width: int
    height: int
    fps_numerator: int = 30
    fps_denominator: int = 1
    # Champs de SubtitleTrackSettings (style_id, max_words, position_y_percent…).
    subtitles: dict[str, Any] = field(default_factory=dict)
    icon: str = ""


TEMPLATES: tuple[ProjectTemplate, ...] = (
    ProjectTemplate(
        "youtube", "Vlog YouTube", "16:9 en 1080p à 30 i/s, sous-titres sobres en bas.",
        1920, 1080, 30, 1,
        {"style_id": "clean", "max_words": 0, "max_lines": 2, "position_y_percent": 82.0},
        icon="▭",
    ),
    ProjectTemplate(
        "short", "Short 9:16", "Vertical 1080×1920 à 30 i/s, sous-titres gros, mot à mot, au centre.",
        1080, 1920, 30, 1,
        {"style_id": "block", "max_words": 3, "max_lines": 1, "position_y_percent": 62.0,
         "word_effect": "highlight"},
        icon="▯",
    ),
    ProjectTemplate(
        "podcast", "Podcast", "16:9 à 25 i/s pour la voix : sous-titres lisibles, deux lignes.",
        1920, 1080, 25, 1,
        {"style_id": "clean", "max_words": 0, "max_lines": 2, "position_y_percent": 80.0},
        icon="◉",
    ),
)

_BY_KEY = {template.key: template for template in TEMPLATES}


def template(key: str) -> ProjectTemplate | None:
    return _BY_KEY.get(str(key))


def apply_template(project: Project, template: ProjectTemplate) -> Project:
    """Règle ``project`` (neuf) d'après le modèle et le renvoie."""

    settings = project.settings
    settings.width = int(template.width)
    settings.height = int(template.height)
    settings.fps_numerator = int(template.fps_numerator)
    settings.fps_denominator = max(1, int(template.fps_denominator))
    settings.format_auto = False      # le modèle a choisi le format
    base = SubtitleTrackSettings().to_dict()
    base.update({k: v for k, v in template.subtitles.items() if k != "style"})
    project.subtitle_track = SubtitleTrackSettings.from_dict(base)
    if project.subtitle_track.style_id:
        try:
            from cuvio.core.subtitle_styles import subtitle_style_definition

            values = subtitle_style_definition(project.subtitle_track.style_id).track_values()
            merged = project.subtitle_track.to_dict()
            for key, value in values.items():
                if key not in template.subtitles:
                    merged[key] = value
            project.subtitle_track = SubtitleTrackSettings.from_dict(merged)
        except Exception:  # noqa: BLE001 - un style inconnu laisse les réglages de base
            pass
    if project.name in ("", "Projet sans titre"):
        project.name = template.label
    return project


__all__ = ["ProjectTemplate", "TEMPLATES", "apply_template", "template"]
