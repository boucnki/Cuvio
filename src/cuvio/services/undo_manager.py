from __future__ import annotations

from dataclasses import dataclass
import json
import time
from typing import Any
import zlib


@dataclass(frozen=True, slots=True)
class HistoryEntry:
    label: str
    before: bytes
    after: bytes


class UndoManager:
    """Bounded, project-snapshot history independent from the UI."""

    def __init__(
        self,
        limit: int = 100,
        max_bytes: int = 64 * 1024 * 1024,
    ) -> None:
        self.limit = max(1, int(limit))
        self.max_bytes = max(1, int(max_bytes))
        self._undo: list[HistoryEntry] = []
        self._redo: list[HistoryEntry] = []
        self._merge_key: object = None
        self._merge_time = 0.0
        self._merge_holding = False

    @property
    def can_undo(self) -> bool:
        return bool(self._undo)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo)

    @property
    def undo_label(self) -> str:
        return self._undo[-1].label if self._undo else ""

    @property
    def redo_label(self) -> str:
        return self._redo[-1].label if self._redo else ""

    # V0.9.2 : un glissement de curseur = un seul Ctrl+Z. Un réglage continu
    # (même ``merge_key``) se fond dans l'entrée précédente si le bouton de la
    # souris est encore enfoncé, ou s'il suit de moins de MERGE_WINDOW_S un
    # enregistrement fait bouton enfoncé (validation différée en fin de
    # geste). Deux clics séparés restent deux étapes.
    MERGE_WINDOW_S = 1.2

    def record(
        self,
        label: str,
        before: dict[str, Any],
        after: dict[str, Any],
        *,
        merge_key: object = None,
        holding: bool = False,
        now: float | None = None,
    ) -> None:
        if before == after:
            return
        now = time.monotonic() if now is None else float(now)
        if (
            merge_key is not None
            and merge_key == self._merge_key
            and self._undo
            and not self._redo
            and (
                holding
                or (self._merge_holding and now - self._merge_time <= self.MERGE_WINDOW_S)
            )
        ):
            last = self._undo[-1]
            after_blob = self._pack(after)
            if after_blob == last.before:
                # Retour à l'état de départ : le geste n'a rien changé.
                self._undo.pop()
                self._merge_key = None
                return
            self._undo[-1] = HistoryEntry(label=last.label, before=last.before, after=after_blob)
            self._merge_time = now
            self._merge_holding = self._merge_holding or holding
            return
        self._merge_key = merge_key
        self._merge_time = now
        self._merge_holding = bool(holding)
        before_blob = self._pack(before)
        if self._undo and self._undo[-1].after == before_blob:
            before_blob = self._undo[-1].after
        self._undo.append(
            HistoryEntry(
                label=str(label),
                before=before_blob,
                after=self._pack(after),
            )
        )
        if len(self._undo) > self.limit:
            del self._undo[: len(self._undo) - self.limit]
        self._redo.clear()
        while self._undo and self.memory_bytes > self.max_bytes:
            del self._undo[0]

    @staticmethod
    def _pack(snapshot: dict[str, Any]) -> bytes:
        encoded = json.dumps(
            snapshot,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return zlib.compress(encoded, level=1)

    @staticmethod
    def _unpack(snapshot: bytes) -> dict[str, Any]:
        return json.loads(zlib.decompress(snapshot))

    @property
    def memory_bytes(self) -> int:
        unique = {
            id(blob): blob
            for entry in (*self._undo, *self._redo)
            for blob in (entry.before, entry.after)
        }
        return sum(len(blob) for blob in unique.values())

    def undo(self) -> tuple[str, dict[str, Any]] | None:
        if not self._undo:
            return None
        entry = self._undo.pop()
        self._redo.append(entry)
        self._merge_key = None
        return entry.label, self._unpack(entry.before)

    def redo(self) -> tuple[str, dict[str, Any]] | None:
        if not self._redo:
            return None
        entry = self._redo.pop()
        self._undo.append(entry)
        self._merge_key = None
        return entry.label, self._unpack(entry.after)

    def clear(self) -> None:
        self._undo.clear()
        self._redo.clear()
        self._merge_key = None
