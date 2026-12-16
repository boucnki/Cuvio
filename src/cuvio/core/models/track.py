from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass(slots=True)
class TrackState:
    locked: bool = False
    muted: bool = False
    solo: bool = False
    visible: bool = True
    graphic: bool = False

    def to_dict(self) -> dict[str, bool]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TrackState:
        return cls(
            locked=bool(data.get("locked", False)),
            muted=bool(data.get("muted", False)),
            solo=bool(data.get("solo", False)),
            visible=bool(data.get("visible", True)),
            graphic=bool(data.get("graphic", False)),
        )
