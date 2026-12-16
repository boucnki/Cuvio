"""Marqueurs de la timeline (V0.14.4) : un repère nommé à un instant.

Ils servent aux chapitres YouTube (« 00:00 Intro », « 01:23 Le sujet ») et à
naviguer (marqueur précédent / suivant).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

MARKER_COLORS = ("#f5c76b", "#5e91ef", "#4ecf91", "#e8677f", "#a77af5")


@dataclass(slots=True)
class Marker:
    time_us: int
    name: str = ""
    color: str = MARKER_COLORS[0]
    id: str = field(default_factory=lambda: str(uuid4()))

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "time_us": int(self.time_us), "name": self.name, "color": self.color}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Marker:
        return cls(
            time_us=max(0, int(data.get("time_us", 0))),
            name=str(data.get("name", "") or ""),
            color=str(data.get("color") or MARKER_COLORS[0]),
            id=str(data.get("id") or uuid4()),
        )


def sorted_markers(markers) -> list[Marker]:
    return sorted(markers, key=lambda m: (int(m.time_us), m.name, m.id))


__all__ = ["MARKER_COLORS", "Marker", "sorted_markers"]
