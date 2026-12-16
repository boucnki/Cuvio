"""« Mes styles » (V0.4.9.11): subtitle looks saved by the user.

Stored once per Windows account (not in a project) so they can be reused in
every project: ``%LOCALAPPDATA%/Cuvio/mes-styles.json``.  A saved style is
a complete set of track values (base style, every style field and option,
animations, position, words per caption).
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
from copy import deepcopy
from pathlib import Path
from typing import Any

from cuvio.core.models import SUBTITLE_STYLE_IDS

# Track values a saved style carries.
SAVED_KEYS = (
    "style_id", "style", "style_parameters", "word_effect", "entry_animation",
    "exit_animation", "animation_speed_percent", "position_y_percent", "max_words",
)
MAX_USER_STYLES = 60
_LOCK = threading.Lock()


def user_styles_path() -> Path:
    override = os.environ.get("CUVIO_USER_STYLES")
    if override:
        return Path(override)
    local = os.environ.get("LOCALAPPDATA", "").strip()
    base = Path(local) / "Cuvio" if local else Path(tempfile.gettempdir()) / "Cuvio"
    return base / "mes-styles.json"


def _clean(entry: Any) -> dict[str, Any] | None:
    if not isinstance(entry, dict):
        return None
    name = str(entry.get("name", "")).strip()[:60]
    values = entry.get("values")
    if not name or not isinstance(values, dict):
        return None
    values = {key: deepcopy(values[key]) for key in SAVED_KEYS if key in values}
    if values.get("style_id") not in SUBTITLE_STYLE_IDS:
        values["style_id"] = "clean"
    return {"name": name, "values": values}


def load_user_styles() -> list[dict[str, Any]]:
    path = user_styles_path()
    with _LOCK:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
    items = data.get("styles", []) if isinstance(data, dict) else []
    styles = [item for item in (_clean(entry) for entry in items) if item]
    return styles[:MAX_USER_STYLES]


def _save(styles: list[dict[str, Any]]) -> None:
    path = user_styles_path()
    with _LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps({"version": 1, "styles": styles}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(temporary, path)


def track_look(track) -> dict[str, Any]:
    """The values of a track (or of a caption's effective track) to save."""

    data = track.to_dict()
    return {key: deepcopy(data[key]) for key in SAVED_KEYS if key in data}


def save_user_style(name: str, values: dict[str, Any]) -> list[dict[str, Any]]:
    """Add or replace (same name) a style; returns the new list."""

    entry = _clean({"name": name, "values": values})
    if entry is None:
        raise ValueError("Nom de style vide.")
    styles = [item for item in load_user_styles() if item["name"] != entry["name"]]
    styles.append(entry)
    styles = styles[-MAX_USER_STYLES:]
    _save(styles)
    return styles


def delete_user_style(name: str) -> list[dict[str, Any]]:
    styles = [item for item in load_user_styles() if item["name"] != name]
    _save(styles)
    return styles


def user_style(name: str) -> dict[str, Any] | None:
    for item in load_user_styles():
        if item["name"] == name:
            return deepcopy(item["values"])
    return None


__all__ = [
    "SAVED_KEYS", "delete_user_style", "load_user_styles", "save_user_style",
    "track_look", "user_style", "user_styles_path",
]
