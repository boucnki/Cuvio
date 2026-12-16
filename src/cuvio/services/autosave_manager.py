from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cuvio.core.exceptions import ProjectFormatError
from cuvio.core.models import Project


KEEP_VERSIONS = 3          # V0.18.12 : la sauvegarde + 2 précédentes
SESSION_FILE = "session-en-cours.json"


@dataclass(frozen=True, slots=True)
class RecoveryCandidate:
    path: Path
    project_id: str
    project_name: str
    saved_at: str
    original_project_path: Path | None
    newer_than_file: bool = True


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes

            kernel = ctypes.windll.kernel32  # type: ignore[attr-defined]
            handle = kernel.OpenProcess(0x1000, False, int(pid))   # QUERY_LIMITED_INFORMATION
            if not handle:
                return False
            code = ctypes.c_ulong()
            ok = kernel.GetExitCodeProcess(handle, ctypes.byref(code))
            kernel.CloseHandle(handle)
            return bool(ok) and code.value == 259                  # STILL_ACTIVE
        except Exception:  # noqa: BLE001
            return False
    try:
        os.kill(int(pid), 0)
    except OSError:
        return False
    return True


def _newer_than(saved_at: str, original: str | None) -> bool:
    """La sauvegarde automatique est-elle plus récente que le projet enregistré ?"""

    if not original:
        return True
    try:
        file_time = Path(original).stat().st_mtime
        return datetime.fromisoformat(saved_at).timestamp() > file_time + 1
    except (OSError, ValueError, TypeError):
        return True


class AutosaveManager:
    """Writes recoverable project snapshots outside the user's project file."""

    def __init__(self, root: str | Path | None = None) -> None:
        self.root = Path(root) if root is not None else self._default_root()

    def save(self, project: Project, project_path: Path | None) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        destination = self.root / f"{project.id}.autosave.cuvio.json"
        temporary = destination.with_suffix(destination.suffix + ".tmp")
        saved_at = datetime.now(UTC).isoformat(timespec="seconds")
        payload = project.to_dict()
        payload["recovery"] = {
            "saved_at": saved_at,
            "original_project_path": str(project_path) if project_path else None,
        }
        try:
            temporary.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            # V0.18.12 : on garde les 2 sauvegardes précédentes, au cas où la
            # dernière serait abîmée par le plantage lui-même.
            for index in range(KEEP_VERSIONS - 1, 0, -1):
                older = self._version(destination, index - 1)
                if older.exists():
                    os.replace(older, self._version(destination, index))
            os.replace(temporary, destination)
        except OSError as exc:
            temporary.unlink(missing_ok=True)
            raise ProjectFormatError(
                f"Impossible de créer la sauvegarde automatique : {exc}"
            ) from exc
        return destination

    def latest_recovery(self) -> RecoveryCandidate | None:
        if not self.root.is_dir():
            return None
        candidates: list[RecoveryCandidate] = []
        for path in [*self.root.glob("*.autosave.cuvio.json"), *self.root.glob("*.autosave.cutdeck.json")]:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                recovery = data.get("recovery", {})
                project_data = data.get("project", {})
                original = recovery.get("original_project_path")
                saved_at = str(recovery.get("saved_at", ""))
                candidates.append(
                    RecoveryCandidate(
                        path=path,
                        project_id=str(project_data.get("id", "")),
                        project_name=str(project_data.get("name", "Projet sans titre")),
                        saved_at=saved_at,
                        original_project_path=Path(original) if original else None,
                        newer_than_file=_newer_than(saved_at, original),
                    )
                )
            except (AttributeError, OSError, OverflowError, ValueError, TypeError):
                continue
        if not candidates:
            return None
        candidates.sort(key=lambda item: item.saved_at, reverse=True)
        return candidates[0]

    def load(self, candidate: RecoveryCandidate) -> Project:
        """Dernière sauvegarde, ou la précédente si elle est abîmée (V0.18.12)."""

        error: Exception | None = None
        for index in range(KEEP_VERSIONS):
            path = candidate.path if index == 0 else self._version(candidate.path, index)
            if index and not path.exists():
                continue
            try:
                return self._load_path(path)
            except ProjectFormatError as exc:
                error = error or exc
        raise error or ProjectFormatError("Sauvegarde automatique introuvable.")

    def _load_path(self, path: Path) -> Project:
        try:
            data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
            return Project.from_dict(data)
        except (
            AttributeError,
            OSError,
            OverflowError,
            ValueError,
            KeyError,
            TypeError,
        ) as exc:
            raise ProjectFormatError(
                f"Sauvegarde automatique illisible : {exc}"
            ) from exc

    def remove(self, project_id: str) -> None:
        if project_id:
            main = self.root / f"{project_id}.autosave.cuvio.json"
            for index in range(KEEP_VERSIONS):
                (main if index == 0 else self._version(main, index)).unlink(missing_ok=True)

    def set_aside(self, project_id: str) -> Path | None:
        """« Ignorer » ne détruit plus la sauvegarde : rangée 7 jours dans « Ignorées »."""

        main = self.root / f"{project_id}.autosave.cuvio.json"
        if not project_id or not main.exists():
            return None
        folder = self.root / "Ignorées"
        folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        target = folder / f"{project_id}.{stamp}.autosave.cuvio.json"
        try:
            os.replace(main, target)
        except OSError:
            return None
        self.remove(project_id)
        limit = datetime.now(UTC).timestamp() - 7 * 86400
        for old in folder.glob("*.json"):
            try:
                if old.stat().st_mtime < limit:
                    old.unlink()
            except OSError:
                pass
        return target

    @staticmethod
    def _version(main: Path, index: int) -> Path:
        return main if index == 0 else main.with_name(main.name + f".{index}")

    # -- V0.18.12 : savoir si la session précédente s'est mal terminée -------------

    def start_session(self, version: str = "") -> dict | None:
        """Lit le marqueur de la session précédente puis écrit le nôtre. Rend la
        session précédente si Cuvio ne s'est pas fermé normalement."""

        marker = self.root / SESSION_FILE
        previous = None
        try:
            data = json.loads(marker.read_text(encoding="utf-8"))
            if int(data.get("pid") or 0) != os.getpid() and not _pid_alive(int(data.get("pid") or 0)):
                previous = data
        except (OSError, ValueError, TypeError, AttributeError):
            previous = None
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            marker.write_text(json.dumps({
                "pid": os.getpid(), "version": version,
                "started": datetime.now(UTC).isoformat(timespec="seconds")}), encoding="utf-8")
        except OSError:
            pass
        return previous

    def end_session(self) -> None:
        try:
            marker = self.root / SESSION_FILE
            data = json.loads(marker.read_text(encoding="utf-8"))
            if int(data.get("pid") or 0) == os.getpid():
                marker.unlink(missing_ok=True)
        except (OSError, ValueError, TypeError, AttributeError):
            pass

    @staticmethod
    def _default_root() -> Path:
        if os.name == "nt":
            base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
            return base / "Cuvio" / "Autosave"
        return Path.home() / ".local" / "share" / "Cuvio" / "autosave"
