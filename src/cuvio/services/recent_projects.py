"""Projets récents (V0.14.5) : les 8 derniers projets ouverts ou enregistrés,
pour l'écran de démarrage. Mémorisés pour l'utilisateur (QSettings)."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSettings

RECENT_KEY = "projects/recent"
RECENT_LIMIT = 8


def _settings() -> QSettings:
    return QSettings()


def _stored() -> list[str]:
    try:
        value = _settings().value(RECENT_KEY, [])
    except Exception:  # noqa: BLE001 - un réglage abîmé ne doit rien bloquer
        return []
    if isinstance(value, str):
        value = [value] if value else []
    return [str(item) for item in (value or []) if item]


def recent_projects(*, existing_only: bool = True) -> list[Path]:
    paths = [Path(item) for item in _stored()]
    if existing_only:
        paths = [path for path in paths if path.is_file()]
    return paths[:RECENT_LIMIT]


def remember_project(path: str | Path) -> None:
    resolved = str(Path(path).expanduser().resolve())
    items = [resolved, *[item for item in _stored() if item.casefold() != resolved.casefold()]]
    try:
        _settings().setValue(RECENT_KEY, items[:RECENT_LIMIT])
    except Exception:  # noqa: BLE001
        pass


def forget_project(path: str | Path) -> None:
    target = str(Path(path).expanduser().resolve()).casefold()
    items = [item for item in _stored() if item.casefold() != target]
    try:
        _settings().setValue(RECENT_KEY, items)
    except Exception:  # noqa: BLE001
        pass


__all__ = ["RECENT_LIMIT", "forget_project", "recent_projects", "remember_project"]
