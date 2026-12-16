"""Chapitres YouTube depuis les marqueurs (V0.14.4).

YouTube veut une liste « MM:SS Titre », le premier chapitre à 00:00, au moins
trois chapitres de 10 s ou plus. On produit le texte prêt à coller dans la
description et on signale ce qui ne respecte pas ces règles.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from cuvio.core.models import Project
from cuvio.core.models.marker import sorted_markers

MIN_CHAPTER_US = 10_000_000
MIN_CHAPTERS = 3


def chapter_timecode(time_us: int) -> str:
    seconds = max(0, int(time_us)) // 1_000_000
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


@dataclass
class ChaptersResult:
    lines: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


def youtube_chapters(project: Project, *, first_name: str = "Intro") -> ChaptersResult:
    result = ChaptersResult()
    markers = sorted_markers(project.markers)
    if not markers:
        result.warnings.append("Aucun marqueur : place-en avec M là où commence chaque partie.")
        return result
    entries: list[tuple[int, str]] = []
    if markers[0].time_us > 0:
        entries.append((0, first_name))
        result.warnings.append(
            f"YouTube exige un chapitre à 00:00 : « {first_name} » a été ajouté.")
    for index, marker in enumerate(markers):
        name = marker.name.strip() or f"Chapitre {index + 1}"
        entries.append((int(marker.time_us), name))
    duration = int(project.timeline.duration_us)
    for position, (start, name) in enumerate(entries):
        end = entries[position + 1][0] if position + 1 < len(entries) else duration
        if end > start and end - start < MIN_CHAPTER_US:
            result.warnings.append(
                f"« {name} » dure moins de 10 s : YouTube ne l’affichera pas.")
    if len(entries) < MIN_CHAPTERS:
        result.warnings.append(
            f"YouTube demande au moins {MIN_CHAPTERS} chapitres ({len(entries)} pour l’instant).")
    result.lines = [f"{chapter_timecode(start)} {name}" for start, name in entries]
    return result


__all__ = ["ChaptersResult", "chapter_timecode", "youtube_chapters"]
