"""Médias manquants (V0.14.3) : empreinte, recherche dans un dossier, rassemblement.

- :func:`media_fingerprint` : « taille:sha1 » du premier et du dernier Mo du
  fichier. Rapide même sur un disque réseau (2 Mo lus), et assez sûr pour
  reconnaître un fichier renommé ou déplacé.
- :func:`find_media_in_folder` : retrouve d'un coup les médias manquants dans un
  dossier (et ses sous-dossiers, 4 niveaux), par nom de fichier puis par
  empreinte quand on la connaît.
- :func:`plan_collection` / :func:`copy_collection` : « Rassembler le projet » :
  copie des médias à côté du projet.

Ce module ne dépend pas de Qt.
"""

from __future__ import annotations

import hashlib
import os
import shutil
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from cuvio.core.models import MediaAsset, Project

FINGERPRINT_CHUNK = 1024 * 1024
SEARCH_MAX_DEPTH = 4
SEARCH_MAX_FILES = 200_000


def media_fingerprint(path: str | Path) -> str | None:
    """« <taille>:<sha1 du premier Mo + dernier Mo> », ou ``None`` si illisible."""

    try:
        file_path = Path(path)
        size = file_path.stat().st_size
        digest = hashlib.sha1()
        with file_path.open("rb") as handle:
            digest.update(handle.read(FINGERPRINT_CHUNK))
            if size > FINGERPRINT_CHUNK:
                handle.seek(max(FINGERPRINT_CHUNK, size - FINGERPRINT_CHUNK))
                digest.update(handle.read(FINGERPRINT_CHUNK))
        return f"{size}:{digest.hexdigest()}"
    except OSError:
        return None


def fingerprint_size(fingerprint: str | None) -> int | None:
    if not fingerprint or ":" not in fingerprint:
        return None
    try:
        return int(fingerprint.split(":", 1)[0])
    except ValueError:
        return None


def missing_media(project: Project) -> list[MediaAsset]:
    return [asset for asset in project.media.values() if not asset.is_online]


@dataclass
class RelinkReport:
    found: dict[str, str] = field(default_factory=dict)      # media_id → nouveau chemin
    different: dict[str, str] = field(default_factory=dict)  # media_id → chemin au même nom, autre contenu
    not_found: list[str] = field(default_factory=list)       # media_id

    @property
    def summary(self) -> str:
        parts = []
        if self.found:
            parts.append(f"{len(self.found)} média(s) retrouvé(s)")
        if self.different:
            parts.append(f"{len(self.different)} même nom mais contenu différent (ignoré)")
        if self.not_found:
            parts.append(f"{len(self.not_found)} toujours introuvable(s)")
        return ", ".join(parts) + "." if parts else "Aucun média manquant."


def _walk(folder: Path, max_depth: int = SEARCH_MAX_DEPTH, max_files: int = SEARCH_MAX_FILES):
    """Fichiers du dossier, sous-dossiers compris, sans suivre les liens."""

    root = Path(folder)
    base_depth = len(root.parts)
    seen = 0
    for current, dirs, files in os.walk(root, followlinks=False):
        depth = len(Path(current).parts) - base_depth
        if depth >= max_depth:
            dirs[:] = []
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for name in files:
            seen += 1
            if seen > max_files:
                return
            yield Path(current) / name


def _candidates_by_name(folder: Path, names: set[str]) -> dict[str, list[Path]]:
    wanted = {name.casefold() for name in names}
    found: dict[str, list[Path]] = {}
    for path in _walk(folder):
        key = path.name.casefold()
        if key in wanted:
            found.setdefault(key, []).append(path)
    return found


def _matches(asset: MediaAsset, candidate: Path) -> bool | None:
    """True : même contenu ; False : autre contenu ; None : pas d'empreinte connue."""

    known = getattr(asset, "fingerprint", None)
    if not known:
        return None
    size = fingerprint_size(known)
    try:
        if size is not None and candidate.stat().st_size != size:
            return False
    except OSError:
        return False
    return media_fingerprint(candidate) == known


def find_media_in_folder(
    project: Project,
    folder: str | Path,
    media_ids: Iterable[str] | None = None,
) -> RelinkReport:
    """Cherche les médias manquants (ou ``media_ids``) dans ``folder``."""

    report = RelinkReport()
    assets = [
        asset for asset in project.media.values()
        if not asset.is_online and (media_ids is None or asset.id in set(media_ids))
    ]
    if not assets:
        return report
    folder_path = Path(folder)
    if not folder_path.is_dir():
        report.not_found = [asset.id for asset in assets]
        return report
    by_name = _candidates_by_name(folder_path, {Path(a.source_path).name for a in assets} | {a.filename for a in assets})
    for asset in assets:
        candidates = by_name.get(Path(asset.source_path).name.casefold(), []) \
            or by_name.get(asset.filename.casefold(), [])
        chosen: Path | None = None
        different: Path | None = None
        for candidate in sorted(candidates, key=lambda p: (len(p.parts), str(p))):
            verdict = _matches(asset, candidate)
            if verdict is None or verdict is True:
                chosen = candidate
                break
            different = different or candidate
        if chosen is not None:
            report.found[asset.id] = str(chosen.resolve())
        elif different is not None:
            report.different[asset.id] = str(different)
        else:
            report.not_found.append(asset.id)
    return report


def relink_single(project: Project, media_id: str, new_path: str | Path) -> RelinkReport:
    """Un média retrouvé à la main, puis ses voisins manquants dans le même dossier."""

    report = RelinkReport()
    asset = project.media.get(media_id)
    path = Path(new_path)
    if asset is None or not path.is_file():
        if asset is not None:
            report.not_found.append(media_id)
        return report
    verdict = _matches(asset, path)
    if verdict is False:
        report.different[media_id] = str(path)
    else:
        report.found[media_id] = str(path.resolve())
    others = [a.id for a in project.media.values() if not a.is_online and a.id != media_id]
    if others:
        siblings = find_media_in_folder(project, path.parent, others)
        report.found.update(siblings.found)
        report.different.update(siblings.different)
        report.not_found.extend(siblings.not_found)
    return report


# -- rassembler le projet ---------------------------------------------------------


@dataclass
class CollectItem:
    media_id: str
    source: Path
    destination: Path
    size: int


def collection_folder(project_path: str | Path) -> Path:
    path = Path(project_path)
    stem = path.name
    for suffix in (".cuvio.json", ".cutdeck.json", ".json"):
        if stem.lower().endswith(suffix):
            stem = stem[: -len(suffix)]
            break
    return path.parent / f"{stem}_medias"


def plan_collection(project: Project, destination: str | Path) -> tuple[list[CollectItem], list[str]]:
    """Ce qu'il faut copier (médias en ligne hors du dossier) et les médias
    laissés de côté (manquants). Deux noms identiques reçoivent un suffixe."""

    folder = Path(destination).resolve()
    items: list[CollectItem] = []
    skipped: list[str] = []
    taken: set[str] = set()
    for asset in sorted(project.media.values(), key=lambda a: a.filename.casefold()):
        source = Path(asset.source_path)
        if not asset.is_online:
            skipped.append(asset.id)
            continue
        resolved = source.resolve()
        try:
            resolved.relative_to(folder)
            continue                       # déjà dans le dossier de rassemblement
        except ValueError:
            pass
        name = resolved.name
        key = name.casefold()
        counter = 2
        while key in taken:
            name = f"{resolved.stem}-{counter}{resolved.suffix}"
            key = name.casefold()
            counter += 1
        taken.add(key)
        try:
            size = resolved.stat().st_size
        except OSError:
            skipped.append(asset.id)
            continue
        items.append(CollectItem(asset.id, resolved, folder / name, size))
    return items, skipped


def copy_collection(
    items: list[CollectItem],
    progress: Callable[[int, int, str], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> dict[str, str]:
    """Copie les fichiers ; renvoie media_id → nouveau chemin pour ceux copiés.
    Un fichier déjà présent avec la même taille n'est pas recopié."""

    done: dict[str, str] = {}
    total = sum(item.size for item in items) or 1
    copied = 0
    for index, item in enumerate(items):
        if cancelled is not None and cancelled():
            break
        if progress is not None:
            progress(int(copied * 100 / total), index, item.source.name)
        item.destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            same = item.destination.is_file() and item.destination.stat().st_size == item.size
            if not same:
                shutil.copy2(item.source, item.destination)
        except OSError:
            continue
        done[item.media_id] = str(item.destination)
        copied += item.size
    if progress is not None:
        progress(100, len(items), "")
    return done


__all__ = [
    "CollectItem", "RelinkReport", "collection_folder", "copy_collection",
    "find_media_in_folder", "fingerprint_size", "media_fingerprint", "missing_media",
    "plan_collection", "relink_single",
]
