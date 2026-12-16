"""Reprise des données de CutDeck, l'ancien nom du logiciel (avant la V0.24).

Cuvio retrouve tout seul ce que CutDeck avait rangé sur le PC : réglages, sons,
modèles de transcription, styles et projets récents. Rien n'est supprimé ni
écrasé : un dossier est déplacé seulement si sa destination n'existe pas encore.
Le moteur Python partagé (``Runtime``) reste où il est : un environnement
virtuel ne se déplace pas.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import MutableMapping

OLD_NAME = "CutDeck"
NEW_NAME = "Cuvio"
# Garde le moteur Python partagé : un venv ne survit pas à un changement de dossier.
KEEP_IN_PLACE = {"Runtime"}


def alias_environment(environ: MutableMapping[str, str] | None = None) -> int:
    """``CUTDECK_X`` (réglage posé par l'utilisateur) vaut aussi ``CUVIO_X``."""
    env = os.environ if environ is None else environ
    added = 0
    for key in list(env):
        if key.upper().startswith("CUTDECK_"):
            new_key = "CUVIO_" + key[len("CUTDECK_"):]
            if new_key not in env:
                env[new_key] = env[key]
                added += 1
    return added


def _move_children(old: Path, new: Path, skip: set[str] = frozenset()) -> list[str]:
    moved: list[str] = []
    if not old.is_dir():
        return moved
    try:
        new.mkdir(parents=True, exist_ok=True)
    except OSError:
        return moved
    for child in old.iterdir():
        if child.name in skip:
            continue
        target = new / child.name
        if target.exists():
            continue
        try:
            shutil.move(str(child), str(target))
            moved.append(child.name)
        except OSError:
            continue
    try:
        old.rmdir()  # seulement si le dossier est vide
    except OSError:
        pass
    return moved


def migrate_user_data(environ: MutableMapping[str, str] | None = None,
                      home: Path | None = None) -> list[str]:
    """Déplace les dossiers de CutDeck vers ceux de Cuvio. Renvoie ce qui a bougé."""
    env = os.environ if environ is None else environ
    home = Path(home) if home is not None else Path.home()
    moved: list[str] = []
    local = (env.get("LOCALAPPDATA") or "").strip()
    pairs: list[tuple[Path, Path, set[str]]] = []
    if local:
        pairs.append((Path(local) / OLD_NAME, Path(local) / NEW_NAME, set(KEEP_IN_PLACE)))
    pairs += [
        (home / ".cutdeck" / OLD_NAME, home / ".cuvio" / NEW_NAME, set(KEEP_IN_PLACE)),
        (home / ".cutdeck", home / ".cuvio", set()),
        (home / "Documents" / OLD_NAME, home / "Documents" / NEW_NAME, set()),
        (home / "Videos" / OLD_NAME, home / "Videos" / NEW_NAME, set()),
    ]
    for old, new, skip in pairs:
        for name in _move_children(old, new, skip):
            moved.append(f"{old.name}/{name}")
    return moved


def migrate_qsettings() -> int:
    """Copie les réglages enregistrés par CutDeck (registre Windows) vers Cuvio."""
    try:
        from PySide6.QtCore import QSettings
    except Exception:  # noqa: BLE001 - réglages facultatifs
        return 0
    new = QSettings(NEW_NAME, NEW_NAME)
    if new.allKeys():
        return 0
    old = QSettings(OLD_NAME, OLD_NAME)
    keys = old.allKeys()
    for key in keys:
        new.setValue(key, old.value(key))
    new.sync()
    return len(keys)


def migrate_everything() -> dict[str, object]:
    """Point d'entrée au démarrage. Ne lève jamais d'exception."""
    report: dict[str, object] = {"env": 0, "folders": [], "settings": 0}
    try:
        report["env"] = alias_environment()
        report["folders"] = migrate_user_data()
        report["settings"] = migrate_qsettings()
    except Exception as error:  # noqa: BLE001 - la reprise ne doit jamais bloquer le lancement
        report["error"] = str(error)
    return report
