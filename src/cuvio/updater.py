"""V1.1.0 : mises à jour légères de la version installée (Cuvio-Setup.exe).

Chaque version publiée sur GitHub (Releases) contient :
  * Cuvio-Setup-X.Y.Z.exe        : l'installateur complet (Python + FFmpeg inclus) ;
  * Cuvio-Update-X.Y.Z.zip       : le code seul (quelques dizaines de Mo) ;
  * Cuvio-Update-X.Y.Z.zip.sha256 : son empreinte.
Cuvio compare sa version à la dernière publiée, télécharge le petit paquet, vérifie l'empreinte,
puis un script indépendant (copié dans un dossier temporaire) attend la fermeture de Cuvio,
remplace le code, garde l'ancien en secours et relance Cuvio. Si le moteur (Python, bibliothèques)
a changé, seul l'installateur complet convient : l'utilisateur en est informé.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable

from cuvio import __version__

# Le paquet ne remplace jamais runtime\ ni tools\ (moteur et FFmpeg) : voir apply_update.ENTRIES.
USER_AGENT = f"Cuvio/{__version__}"


def app_dir() -> Path:
    return Path(__file__).resolve().parents[2]


def update_repo() -> str:
    env = os.environ.get("CUVIO_UPDATE_REPO", "").strip()
    if env:
        return env
    try:
        data = json.loads((app_dir() / "resources" / "update.json").read_text(encoding="utf-8"))
        return str(data.get("repo", "")).strip()
    except (OSError, ValueError):
        return ""


def parse_version(text: str) -> tuple[int, ...]:
    numbers = re.findall(r"\d+", text.split("-")[0])
    return tuple(int(n) for n in numbers[:4]) or (0,)


def is_newer(candidate: str, current: str = __version__) -> bool:
    a, b = parse_version(candidate), parse_version(current)
    width = max(len(a), len(b))
    return a + (0,) * (width - len(a)) > b + (0,) * (width - len(b))


def installed_runtime_stamp() -> str:
    try:
        return (app_dir() / "runtime-stamp.txt").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _get(url: str, timeout: float = 15.0) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                                   "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - https
        return response.read()


def parse_release(release: dict) -> dict | None:
    """Réduit la réponse de l'API GitHub aux informations utiles (None si inutilisable)."""
    if release.get("draft") or release.get("prerelease"):
        return None
    tag = str(release.get("tag_name", ""))
    version = ".".join(str(n) for n in parse_version(tag)) if re.search(r"\d", tag) else ""
    if not version:
        return None
    info = {"version": version, "notes": str(release.get("body") or "").strip(),
            "page": str(release.get("html_url") or ""), "update_url": "", "sha_url": "",
            "setup_url": ""}
    for asset in release.get("assets") or []:
        name = str(asset.get("name", ""))
        url = str(asset.get("browser_download_url", ""))
        if re.fullmatch(r"Cuvio-Update-.*\.zip", name):
            info["update_url"] = url
        elif re.fullmatch(r"Cuvio-Update-.*\.zip\.sha256", name):
            info["sha_url"] = url
        elif re.fullmatch(r"Cuvio-Setup-.*\.exe", name):
            info["setup_url"] = url
        elif re.fullmatch(r"Cuvio-FFmpeg-.*\.zip", name):
            info["ffmpeg_url"] = url
        elif re.fullmatch(r"Cuvio-FFmpeg-.*\.zip\.sha256", name):
            info["ffmpeg_sha_url"] = url
    return info


def check_latest(timeout: float = 15.0) -> dict | None:
    """Dernière version publiée (None si aucune, ou si GitHub est injoignable)."""
    repo = update_repo()
    if not repo:
        return None
    try:
        data = json.loads(_get(f"https://api.github.com/repos/{repo}/releases/latest", timeout))
    except (OSError, ValueError):
        return None
    return parse_release(data) if isinstance(data, dict) else None


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def download(url: str, destination: Path, progress: Callable[[int, int], None] | None = None) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=30) as response, \
            destination.open("wb") as out:  # noqa: S310
        total = int(response.headers.get("Content-Length") or 0)
        done = 0
        while True:
            block = response.read(1 << 18)
            if not block:
                break
            out.write(block)
            done += len(block)
            if progress:
                progress(done, total)


def read_manifest(package: Path) -> dict:
    with zipfile.ZipFile(package) as archive:
        try:
            return json.loads(archive.read("manifest.json").decode("utf-8"))
        except (KeyError, ValueError):
            return {}


def engine_compatible(manifest: dict) -> bool:
    """Le paquet de code ne convient que si le moteur installé est celui qu'il attend."""
    needed = str(manifest.get("runtime_stamp", "")).strip()
    installed = installed_runtime_stamp()
    # Installation de la V1.0.0 : pas d'empreinte, mais le moteur est le même.
    return not needed or not installed or needed == installed


def is_safe_member(name: str) -> bool:
    from cuvio.apply_update import safe
    return safe(name)


def apply_package(package: Path, target: Path) -> None:
    """Remplace le code de `target` (ancien gardé en secours, restauré si échec)."""
    from cuvio.apply_update import apply
    apply(package, target)


def updates_folder() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    return (Path(base) if base else Path.home() / ".cuvio") / "Cuvio" / "updates"


def stage_update(info: dict, progress: Callable[[int, int], None] | None = None) -> Path:
    """Télécharge et contrôle le paquet ; lève RuntimeError avec un message lisible."""
    if not info.get("update_url"):
        raise RuntimeError("Cette version n'a pas de mise à jour légère : utilisez l'installateur.")
    package = updates_folder() / f"Cuvio-Update-{info['version']}.zip"
    try:
        download(info["update_url"], package, progress)
        expected = ""
        if info.get("sha_url"):
            expected = _get(info["sha_url"], 30).decode("utf-8", "ignore").split()[0].lower()
    except OSError as error:
        raise RuntimeError(f"Téléchargement impossible : {error}") from error
    if expected and sha256_of(package) != expected:
        package.unlink(missing_ok=True)
        raise RuntimeError("Le fichier téléchargé est altéré (empreinte différente).")
    manifest = read_manifest(package)
    if not engine_compatible(manifest):
        raise RuntimeError("engine")
    info["ffmpeg_pack"] = _stage_ffmpeg(info, manifest)
    return package


def installed_ffmpeg_stamp() -> str:
    try:
        return (app_dir() / "tools" / "ffmpeg-stamp.txt").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def ffmpeg_needed(manifest: dict) -> bool:
    """V1.6.0 : la version publiée embarque un autre FFmpeg que celui installé."""

    wanted = str(manifest.get("ffmpeg_stamp", "")).strip()
    return bool(wanted) and wanted != installed_ffmpeg_stamp()


def _stage_ffmpeg(info: dict, manifest: dict) -> Path | None:
    """Paquet FFmpeg (une centaine de Mo) téléchargé seulement s'il a changé."""

    if not ffmpeg_needed(manifest) or not info.get("ffmpeg_url"):
        return None
    pack = updates_folder() / f"Cuvio-FFmpeg-{info['version']}.zip"
    try:
        download(info["ffmpeg_url"], pack)
        expected = ""
        if info.get("ffmpeg_sha_url"):
            expected = _get(info["ffmpeg_sha_url"], 30).decode("utf-8", "ignore").split()[0].lower()
    except OSError as error:
        raise RuntimeError(f"Téléchargement de FFmpeg impossible : {error}") from error
    if expected and sha256_of(pack) != expected:
        pack.unlink(missing_ok=True)
        raise RuntimeError("Le FFmpeg téléchargé est altéré (empreinte différente).")
    return pack


def launch_apply(package: Path, ffmpeg_pack: Path | None = None) -> None:
    """Lance, hors de Cuvio, le script qui remplace le code après la fermeture."""
    helper = Path(tempfile.mkdtemp(prefix="cuvio-maj-")) / "apply_update.py"
    shutil.copyfile(Path(__file__).with_name("apply_update.py"), helper)
    python = Path(sys.executable)
    exe = python.with_name("python.exe") if python.name.lower() == "pythonw.exe" else python
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    subprocess.Popen([str(exe), str(helper), str(package), str(app_dir()), str(os.getpid()),
                      str(app_dir() / "Cuvio.exe"), str(ffmpeg_pack or "")],
                     creationflags=flags, close_fds=True,
                     cwd=str(helper.parent))
