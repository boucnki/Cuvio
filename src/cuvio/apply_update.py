"""Script autonome (bibliothèque standard seulement) : applique une mise à jour de Cuvio.

Lancé par cuvio.updater.launch_apply, depuis une copie dans le dossier temporaire :
    python apply_update.py <paquet.zip> <dossier Cuvio> <pid de Cuvio> <Cuvio.exe>
"""

from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

ENTRIES = ("src", "resources", "aide", "exemples", "run_cuvio.py", "requirements.txt",
           "README.md", "Cuvio.exe", "manifest.json")


def log_path() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    folder = (Path(base) if base else Path.home() / ".cuvio") / "Cuvio" / "logs"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "update.log"


def log(message: str) -> None:
    try:
        with log_path().open("a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n")
    except OSError:
        pass


def wait_for_exit(pid: int, timeout: float = 300.0) -> bool:
    if os.name != "nt":
        return True
    SYNCHRONIZE = 0x00100000
    handle = ctypes.windll.kernel32.OpenProcess(SYNCHRONIZE, False, pid)
    if not handle:
        return True  # déjà terminé
    try:
        return ctypes.windll.kernel32.WaitForSingleObject(handle, int(timeout * 1000)) == 0
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


def safe(name: str) -> bool:
    parts = Path(name.replace("\\", "/")).parts
    return bool(parts) and not Path(name).is_absolute() and ".." not in parts and parts[0] in ENTRIES


def apply(package: Path, target: Path) -> None:
    staging = target / "update-staging"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    with zipfile.ZipFile(package) as archive:
        members = [m for m in archive.infolist() if safe(m.filename)]
        if not any(m.filename.replace("\\", "/").startswith("src/") for m in members):
            raise RuntimeError("paquet sans code Cuvio")
        for member in members:
            archive.extract(member, staging)
    done: list[tuple[Path, Path]] = []
    try:
        for entry in ENTRIES:
            source = staging / entry
            if not source.exists():
                continue
            destination = target / entry
            if destination.exists():
                backup = target / f"{entry}.old"
                if backup.is_dir():
                    shutil.rmtree(backup, ignore_errors=True)
                elif backup.exists():
                    backup.unlink()
                destination.rename(backup)
                done.append((destination, backup))
            source.rename(destination)
            log(f"remplacé : {entry}")
    except Exception:
        for destination, backup in reversed(done):
            if destination.is_dir():
                shutil.rmtree(destination, ignore_errors=True)
            elif destination.exists():
                destination.unlink()
            backup.rename(destination)
        shutil.rmtree(staging, ignore_errors=True)
        raise
    shutil.rmtree(staging, ignore_errors=True)
    for _destination, backup in done:
        if backup.is_dir():
            shutil.rmtree(backup, ignore_errors=True)
        else:
            backup.unlink(missing_ok=True)


def apply_tools(pack: Path, target: Path) -> None:
    """V1.6.0 : remplace FFmpeg (dossier ``tools``) ; l'ancien revient si ça échoue."""

    staging = target / "tools-staging"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    with zipfile.ZipFile(pack) as archive:
        members = [m for m in archive.infolist()
                   if Path(m.filename.replace("\\", "/")).parts[:1] == ("tools",)
                   and ".." not in Path(m.filename.replace("\\", "/")).parts
                   and not Path(m.filename).is_absolute()]
        names = {Path(m.filename.replace("\\", "/")).name.lower() for m in members}
        if "ffmpeg.exe" not in names and "ffmpeg" not in names:
            raise RuntimeError("paquet FFmpeg incomplet")
        for member in members:
            archive.extract(member, staging)
    current, backup = target / "tools", target / "tools.old"
    shutil.rmtree(backup, ignore_errors=True)
    if current.exists():
        current.rename(backup)
    try:
        (staging / "tools").rename(current)
    except Exception:
        if backup.exists() and not current.exists():
            backup.rename(current)
        raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    shutil.rmtree(backup, ignore_errors=True)
    log("FFmpeg remplacé")


def main(argv: list[str]) -> int:
    package, target, pid, exe = Path(argv[1]), Path(argv[2]), int(argv[3]), Path(argv[4])
    tools_pack = Path(argv[5]) if len(argv) > 5 and argv[5] else None
    log(f"mise à jour : {package.name}")
    if not wait_for_exit(pid):
        log("Cuvio ne s'est pas fermé : mise à jour reportée.")
        return 1
    time.sleep(1.0)
    try:
        apply(package, target)
        log("mise à jour terminée")
    except Exception as error:  # noqa: BLE001
        log(f"ÉCHEC : {error}")
    try:
        if tools_pack is not None:
            apply_tools(tools_pack, target)
    except Exception as error:  # noqa: BLE001
        log(f"ÉCHEC : {error}")
    try:
        subprocess.Popen([str(exe)], cwd=str(target))
    except OSError as error:
        log(f"relance impossible : {error}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
