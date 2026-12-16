"""Plusieurs séquences par projet (V0.14.6), comme dans Premiere.

Une séquence a son format, sa fréquence d'image, sa timeline, ses sous-titres
(langues, personnes qui parlent) et ses marqueurs ; les médias appartiennent au
projet et sont partagés.

La séquence ouverte vit directement dans les champs du :class:`Project`
(``settings``, ``timeline``, ``subtitles``…) : tout le reste de Cuvio
continue de lire ``project.timeline`` sans rien savoir des séquences. Les
autres séquences sont rangées sous forme de dictionnaires (le même format que
le fichier projet). Changer de séquence = ranger l'ouverte, déballer l'autre.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

# Champs du fichier projet qui appartiennent à une séquence.
SEQUENCE_KEYS: tuple[str, ...] = (
    "timeline",
    "subtitles",
    "subtitle_timeline_signature",
    "subtitle_track",
    "subtitle_language",
    "subtitle_translated_from",
    "subtitle_languages",
    "speakers",
    "subtitle_speaker_colors",
    "markers",
)


@dataclass(slots=True)
class SequenceSlot:
    name: str = "Séquence 1"
    id: str = field(default_factory=lambda: str(uuid4()))
    # None : c'est la séquence ouverte (ses données sont dans le projet).
    data: dict[str, Any] | None = None
    # Position de la tête de lecture quand on a quitté la séquence.
    playhead_us: int = 0

    @property
    def is_open(self) -> bool:
        return self.data is None

    def to_dict(self) -> dict[str, Any]:
        item: dict[str, Any] = {
            "id": self.id,
            "name": self.name,
            "playhead_us": int(self.playhead_us),
        }
        if self.data is not None:
            item["data"] = self.data
        return item

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SequenceSlot:
        payload = data.get("data")
        return cls(
            name=str(data.get("name") or "Séquence"),
            id=str(data.get("id") or uuid4()),
            data=payload if isinstance(payload, dict) else None,
            playhead_us=max(0, int(data.get("playhead_us", 0) or 0)),
        )


def unique_sequence_name(existing: list[str], base: str = "Séquence") -> str:
    """« Séquence 1 », « Séquence 2 »… ou « Nom », « Nom 2 », sans doublon."""

    taken = {name.strip().casefold() for name in existing}
    base = base.strip() or "Séquence"
    if base == "Séquence":
        number = 1
        while f"séquence {number}" in taken:
            number += 1
        return f"Séquence {number}"
    if base.casefold() not in taken:
        return base
    number = 2
    while f"{base} {number}".casefold() in taken:
        number += 1
    return f"{base} {number}"


def remap_ids(value: Any, mapping: dict[str, str]) -> Any:
    """Remplace partout les identifiants (chaînes exactes) d'un dictionnaire de
    séquence, par exemple les médias d'un projet importé."""

    if not mapping:
        return value
    if isinstance(value, str):
        return mapping.get(value, value)
    if isinstance(value, list):
        return [remap_ids(item, mapping) for item in value]
    if isinstance(value, dict):
        return {key: remap_ids(item, mapping) for key, item in value.items()}
    return value


__all__ = ["SEQUENCE_KEYS", "SequenceSlot", "remap_ids", "unique_sequence_name"]
