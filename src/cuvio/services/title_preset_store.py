from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from threading import RLock
from uuid import uuid4

from cuvio.core.models import TitleStyle
from cuvio.core.title_presets import (
    BUILTIN_PRESET_ID_ALIASES,
    TITLE_PRESET_SCHEMA_VERSION,
    TITLE_PRESET_CATEGORIES,
    TitlePreset,
    builtin_title_presets,
)


class TitlePresetStore:
    """Persistent, failure-tolerant catalogue for user title styles."""

    MAX_USER_PRESETS = 128
    MAX_RECENTS = 12

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path is not None else self.default_path()
        self._lock = RLock()
        self._user_presets: list[TitlePreset] = []
        self._favorites: set[str] = set()
        self._recents: list[str] = []
        self._load()

    @staticmethod
    def default_path() -> Path:
        local = os.environ.get("LOCALAPPDATA", "").strip()
        root = Path(local) if local else Path(tempfile.gettempdir()) / "Cuvio"
        return root / "title-presets-v1.json"

    @property
    def presets(self) -> tuple[TitlePreset, ...]:
        with self._lock:
            return (*builtin_title_presets(), *self._user_presets)

    @property
    def favorites(self) -> frozenset[str]:
        with self._lock:
            return frozenset(self._favorites)

    @property
    def recents(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._recents)

    def get(self, preset_id: str) -> TitlePreset | None:
        target = str(preset_id)
        return next((item for item in self.presets if item.id == target), None)

    def filtered(
        self,
        query: str = "",
        category: str = "",
        *,
        favorites_only: bool = False,
        recent_only: bool = False,
    ) -> tuple[TitlePreset, ...]:
        values = list(self.presets)
        if category:
            values = [item for item in values if item.category == category]
        if favorites_only:
            favorites = self.favorites
            values = [item for item in values if item.id in favorites]
        if recent_only:
            by_id = {item.id: item for item in values}
            values = [by_id[item] for item in self.recents if item in by_id]
        else:
            values = [item for item in values if item.matches(query)]
            category_order = {
                name: index for index, name in enumerate(TITLE_PRESET_CATEGORIES)
            }
            values.sort(key=lambda item: (
                category_order.get(item.category, len(category_order)),
                item.name.casefold(),
            ))
        if recent_only and query:
            values = [item for item in values if item.matches(query)]
        return tuple(values)

    def save_user(self, name: str, style: dict[str, object]) -> TitlePreset:
        label = str(name).strip()[:80]
        if not label:
            raise ValueError("Le preset doit avoir un nom.")
        preset = TitlePreset(
            id=f"user-{uuid4()}",
            name=label,
            category="Mes styles",
            description="Style utilisateur",
            tags=("utilisateur",),
            style=TitleStyle.from_dict(style).to_dict(),
            builtin=False,
        )
        with self._lock:
            if len(self._user_presets) >= self.MAX_USER_PRESETS:
                raise ValueError(
                    f"La bibliothèque est limitée à {self.MAX_USER_PRESETS} styles utilisateur."
                )
            self._user_presets.append(preset)
            self._persist_locked()
        return preset

    def delete_user(self, preset_id: str) -> bool:
        target = str(preset_id)
        with self._lock:
            before = len(self._user_presets)
            self._user_presets = [
                item for item in self._user_presets if item.id != target
            ]
            if len(self._user_presets) == before:
                return False
            self._favorites.discard(target)
            self._recents = [item for item in self._recents if item != target]
            self._persist_locked()
            return True

    def set_favorite(self, preset_id: str, favorite: bool) -> bool:
        target = str(preset_id)
        if self.get(target) is None:
            return False
        with self._lock:
            if favorite:
                self._favorites.add(target)
            else:
                self._favorites.discard(target)
            self._persist_locked()
        return True

    def mark_recent(self, preset_id: str) -> None:
        target = str(preset_id)
        if self.get(target) is None:
            return
        with self._lock:
            self._recents = [item for item in self._recents if item != target]
            self._recents.insert(0, target)
            del self._recents[self.MAX_RECENTS:]
            self._persist_locked()

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            return
        if not isinstance(data, dict) or data.get("schema_version") != TITLE_PRESET_SCHEMA_VERSION:
            return
        raw_presets = data.get("user_presets", [])
        if isinstance(raw_presets, list):
            for raw in raw_presets[: self.MAX_USER_PRESETS]:
                preset = TitlePreset.from_user_record(raw)
                if preset is not None and all(
                    item.id != preset.id for item in self._user_presets
                ):
                    self._user_presets.append(preset)
        known = {item.id for item in self.presets}
        def canonical_builtin_id(value: object) -> str:
            target = str(value)
            return BUILTIN_PRESET_ID_ALIASES.get(target, target)

        raw_favorites = data.get("favorites", [])
        if isinstance(raw_favorites, list):
            self._favorites = {
                canonical_builtin_id(value)
                for value in raw_favorites
                if canonical_builtin_id(value) in known
            }
        raw_recents = data.get("recents", [])
        if isinstance(raw_recents, list):
            self._recents = list(
                dict.fromkeys(
                    canonical_builtin_id(value)
                    for value in raw_recents
                    if canonical_builtin_id(value) in known
                )
            )[: self.MAX_RECENTS]

    def _persist_locked(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": TITLE_PRESET_SCHEMA_VERSION,
            "user_presets": [item.to_user_record() for item in self._user_presets],
            "favorites": sorted(self._favorites),
            "recents": list(self._recents),
        }
        handle, temporary = tempfile.mkstemp(
            prefix=f".{self.path.name}.", suffix=".tmp", dir=self.path.parent
        )
        try:
            with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
                json.dump(payload, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise
