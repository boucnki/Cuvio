"""Installation du connecteur dans Claude Desktop (V0.18.0).

Cuvio fabrique une extension Claude Desktop (``Cuvio.mcpb``, un zip avec
``manifest.json`` et le connecteur) qui lance le connecteur avec le Python de
Cuvio. Ouvrir le fichier l'installe dans Claude Desktop. Solution de secours :
la configuration à coller dans ``claude_desktop_config.json``.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import zipfile
from datetime import datetime
from pathlib import Path

from cuvio.claude_connector import mcp_server

SERVER_FILE = Path(mcp_server.__file__).resolve()
BUNDLE_NAME = "Cuvio.mcpb"


def connector_folder() -> Path:
    local = os.environ.get("LOCALAPPDATA")
    root = Path(local) if local else Path.home() / ".cuvio"
    return root / "Cuvio" / "Claude"


def console_python(executable: str | None = None) -> str:
    """Le Python de Cuvio, en version console (``python.exe`` plutôt que
    ``pythonw.exe``) : le connecteur parle par l'entrée et la sortie standard."""

    path = Path(executable or sys.executable)
    if path.name.lower() == "pythonw.exe":
        candidate = path.with_name("python.exe")
        if candidate.is_file():
            return str(candidate)
    return str(path)


def manifest(python: str, version: str) -> dict:
    return {
        "manifest_version": "0.3",
        "name": "cuvio",
        "display_name": "Cuvio",
        "version": version,
        "description": "Pilote Cuvio, le logiciel de montage ouvert sur ce PC.",
        "long_description": (
            "Claude lit le projet ouvert dans Cuvio : timeline, médias, "
            "transcription, image du lecteur, commandes et sons. Cuvio doit être "
            "ouvert, avec « Autoriser Claude à piloter Cuvio » coché (menu Claude). "
            "Tout reste sur ce PC."
        ),
        "author": {"name": "Cuvio"},
        "server": {
            "type": "python",
            "entry_point": "server/mcp_server.py",
            "mcp_config": {
                "command": python,
                "args": ["${__dirname}/server/mcp_server.py"],
                "env": {"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"},
            },
        },
        "tools": [{"name": tool["name"], "description": tool["description"]}
                  for tool in mcp_server.TOOLS],
        "tools_generated": True,
        "keywords": ["montage", "vidéo", "cuvio"],
        "license": "Gratuit",
        "compatibility": {"platforms": ["win32", "darwin", "linux"]},
    }


def build_bundle(folder: Path | None = None, *, python: str | None = None,
                 version: str | None = None) -> Path:
    from cuvio import __version__

    folder = Path(folder) if folder else connector_folder()
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / BUNDLE_NAME
    temp = target.with_suffix(".tmp")
    data = manifest(python or console_python(), version or __version__)
    with zipfile.ZipFile(temp, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", json.dumps(data, ensure_ascii=False, indent=2))
        archive.write(SERVER_FILE, "server/mcp_server.py")
        icon = _icon()
        if icon is not None:
            archive.write(icon, "icon.png")
    os.replace(temp, target)
    return target


def _icon() -> Path | None:
    root = Path(__file__).resolve().parents[3] / "resources"
    for name in ("icons/cuvio.png", "cuvio.png", "icon.png"):
        if (root / name).is_file():
            return root / name
    return None


def manual_config(folder: Path | None = None, *, python: str | None = None) -> str:
    """Bloc à coller dans ``claude_desktop_config.json`` (secours), avec une copie
    du connecteur dans le dossier de Cuvio."""

    folder = Path(folder) if folder else connector_folder()
    folder.mkdir(parents=True, exist_ok=True)
    script = folder / "mcp_server.py"
    shutil.copyfile(SERVER_FILE, script)
    return json.dumps({"mcpServers": {"cuvio": {
        "command": python or console_python(),
        "args": [str(script)],
        "env": {"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"},
    }}}, ensure_ascii=False, indent=2)


# -- branchement direct (sans .mcpb) -----------------------------------------------------

SERVER_NAME = "cuvio"
LEGACY_SERVER_NAME = "cutdeck"      # ancien nom (avant la V0.24) : remplacé, jamais gardé en double


def config_candidates(environ=os.environ) -> list[Path]:
    """Où Claude Desktop peut garder sa configuration : installation classique
    (``%APPDATA%\\Claude``, ou un dossier voisin comme ``Claude-3p``), puis version du
    Microsoft Store (``Packages\\Claude_*`` ou ``*Claude*``)."""

    found: list[Path] = []

    def add(path: Path) -> None:
        if path not in found:
            found.append(path)

    appdata = environ.get("APPDATA")
    if appdata:
        root = Path(appdata)
        add(root / "Claude" / "claude_desktop_config.json")
        if root.is_dir():
            for folder in sorted(root.glob("Claude*")):
                add(folder / "claude_desktop_config.json")
    local = environ.get("LOCALAPPDATA")
    if local:
        # V1.13.0 : Claude Desktop (fin 2026) range ses données dans
        # %LOCALAPPDATA%\Claude-Data\<installation>\ ; l'ancien dossier du Store
        # n'est plus lu (fichier « .user-data-left »). Chez Clément, Cuvio écrivait
        # dans l'ancien : Claude ne voyait jamais « cuvio ».
        data_root = Path(local) / "Claude-Data"
        if data_root.is_dir():
            for folder in sorted(data_root.iterdir()):
                if folder.is_dir():
                    add(folder / "claude_desktop_config.json")
        packages = Path(local) / "Packages"
        if packages.is_dir():
            for package in sorted(packages.glob("*Claude*")):
                roaming = package / "LocalCache" / "Roaming"
                add(roaming / "Claude" / "claude_desktop_config.json")
                if roaming.is_dir():
                    for folder in sorted(roaming.glob("Claude*")):
                        add(folder / "claude_desktop_config.json")
    return found


def pick_configs(candidates: list[Path]) -> list[Path]:
    """Tous les fichiers de configuration qui existent (on n'en sait pas lequel Claude
    lit : on les branche tous) ; sinon un dossier Claude qui existe ; sinon le premier."""

    existing = [path for path in candidates if path.is_file()
                and not _left_behind(path)]
    if existing:
        return existing
    existing = [path for path in candidates if path.is_file()]
    if existing:
        return existing
    for path in candidates:
        if path.parent.is_dir():
            return [path]
    if not candidates:
        raise OSError("Dossier de configuration de Claude introuvable.")
    return [candidates[0]]


def legacy_extensions(environ=os.environ) -> list[Path]:
    """Extensions « CutDeck » (.mcpb d'avant la V0.24) encore installées dans Claude."""

    found = []
    for config in config_candidates(environ):
        folder = config.parent / "Claude Extensions"
        try:
            found += [child for child in folder.iterdir()
                      if child.is_dir() and "cutdeck" in child.name.lower()]
        except OSError:
            continue
    return found


def _left_behind(path: Path) -> bool:
    """Dossier que Claude a quitté (ses données sont parties dans Claude-Data)."""

    try:
        return any(child.name.startswith(".user-data-left") for child in path.parent.iterdir())
    except OSError:
        return False


def pick_config(candidates: list[Path]) -> Path:
    return pick_configs(candidates)[0]


def merge_config(config_text: str, entry: dict) -> dict:
    """Ajoute l'entrée « cuvio » sans toucher aux autres serveurs."""

    data = json.loads(config_text) if config_text.strip() else {}
    if not isinstance(data, dict):
        raise ValueError("le fichier de configuration n'est pas un objet JSON")
    servers = data.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        raise ValueError("« mcpServers » n'est pas un objet JSON")
    servers.pop(LEGACY_SERVER_NAME, None)
    servers[SERVER_NAME] = entry
    return data


def install_into_claude_desktop(*, environ=os.environ, python: str | None = None,
                                folder: Path | None = None) -> list[Path]:
    """Copie le connecteur, écrit l'entrée dans chaque ``claude_desktop_config.json``
    trouvé (après en avoir gardé une copie) et renvoie les fichiers modifiés.
    ``ValueError`` / ``OSError`` si aucun n'a pu l'être : rien n'est alors modifié."""

    if folder is None:
        local = environ.get("LOCALAPPDATA")
        base = Path(local) if local else Path.home() / ".cuvio"
        folder = base / "Cuvio" / "Claude"
    folder.mkdir(parents=True, exist_ok=True)
    script = folder / "mcp_server.py"
    shutil.copyfile(SERVER_FILE, script)
    entry = {
        "command": python or console_python(),
        "args": [str(script)],
        "env": {"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"},
    }
    written: list[Path] = []
    errors: list[Exception] = []
    for config in pick_configs(config_candidates(environ)):
        try:
            config.parent.mkdir(parents=True, exist_ok=True)
            text = config.read_text(encoding="utf-8-sig") if config.is_file() else ""
            data = merge_config(text, entry)         # lève avant toute écriture
            if text.strip():
                stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
                shutil.copyfile(config, config.with_name(f"{config.stem}.sauvegarde-{stamp}.json"))
            temp = config.with_suffix(".tmp")
            temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(temp, config)
        except (ValueError, OSError) as exc:     # JSONDecodeError est une ValueError
            errors.append(exc)
        else:
            written.append(config)
    if not written:
        raise errors[0]
    return written


def reveal(path: Path) -> None:
    """Ouvre l'Explorateur sur ``path`` (sélectionné), ou son dossier hors Windows."""

    import subprocess

    if sys.platform == "win32":
        subprocess.Popen(["explorer", f"/select,{path}"])   # noqa: S603,S607
    else:
        subprocess.Popen(["xdg-open", str(path.parent)])    # noqa: S603,S607


# -- ChatGPT (V0.23.1) ---------------------------------------------------------------------
#
# L'application ChatGPT pour ordinateur (Windows et macOS) lance les serveurs MCP locaux
# déclarés dans ``~/.codex/config.toml`` (fichier partagé avec Codex ; ``CODEX_HOME`` le
# déplace). Le même connecteur sert : il parle MCP sur l'entrée et la sortie standard.

CHATGPT_SECTION = f"mcp_servers.{SERVER_NAME}"
CHATGPT_LEGACY_SECTION = f"mcp_servers.{LEGACY_SERVER_NAME}"


def chatgpt_config_path(environ=os.environ) -> Path:
    home = environ.get("CODEX_HOME")
    if home:
        return Path(home) / "config.toml"
    profile = environ.get("USERPROFILE") or environ.get("HOME")
    root = Path(profile) if profile else Path.home()
    return root / ".codex" / "config.toml"


def _toml_string(value: str) -> str:
    """Chaîne TOML : littérale ('...') quand c'est possible, pratique pour les chemins
    Windows ; sinon chaîne échappée."""

    if "'" not in value and "\n" not in value:
        return f"'{value}'"
    return json.dumps(value, ensure_ascii=False)


def chatgpt_block(python: str, script: str) -> str:
    return (
        f"[{CHATGPT_SECTION}]\n"
        f"command = {_toml_string(python)}\n"
        f"args = [{_toml_string(script)}]\n"
        "env = { PYTHONIOENCODING = \"utf-8\", PYTHONUTF8 = \"1\" }\n"
        "startup_timeout_sec = 30\n"
        "tool_timeout_sec = 300\n"
    )


_HEADER = re.compile(r"""^\s*\[\[?\s*([A-Za-z0-9_.\-"' ]+?)\s*\]\]?\s*(#.*)?$""")


def _header_name(line: str) -> str | None:
    match = _HEADER.match(line)
    if match is None:
        return None
    return match.group(1).replace('"', "").replace("'", "").replace(" ", "")


def merge_chatgpt_config(text: str, block: str) -> str:
    """Remplace la section ``[mcp_servers.cuvio]`` (et ses sous-tables) par ``block``,
    sans toucher au reste du fichier."""

    kept: list[str] = []
    skipping = False
    for line in text.splitlines():
        name = _header_name(line)
        if name is not None:
            skipping = any(name == section or name.startswith(section + ".")
                           for section in (CHATGPT_SECTION, CHATGPT_LEGACY_SECTION))
        if not skipping:
            kept.append(line)
    while kept and not kept[-1].strip():
        kept.pop()
    body = "\n".join(kept)
    return (body + "\n\n" if body else "") + block


def install_into_chatgpt(*, environ=os.environ, python: str | None = None,
                         folder: Path | None = None) -> Path:
    """Copie le connecteur et l'inscrit dans ``config.toml`` (une copie de l'ancien
    fichier est gardée à côté). Renvoie le fichier écrit."""

    if folder is None:
        local = environ.get("LOCALAPPDATA")
        base = Path(local) if local else Path.home() / ".cuvio"
        folder = base / "Cuvio" / "Claude"
    folder.mkdir(parents=True, exist_ok=True)
    script = folder / "mcp_server.py"
    shutil.copyfile(SERVER_FILE, script)
    config = chatgpt_config_path(environ)
    config.parent.mkdir(parents=True, exist_ok=True)
    text = config.read_text(encoding="utf-8-sig") if config.is_file() else ""
    merged = merge_chatgpt_config(text, chatgpt_block(python or console_python(), str(script)))
    if text.strip():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        shutil.copyfile(config, config.with_name(f"config.sauvegarde-{stamp}.toml"))
    temp = config.with_suffix(".tmp")
    temp.write_text(merged, encoding="utf-8")
    os.replace(temp, config)
    return config


def chatgpt_manual(python: str | None = None, folder: Path | None = None) -> tuple[str, str]:
    """Commande et argument à saisir dans ChatGPT › Paramètres › Serveurs MCP (STDIO)."""

    folder = Path(folder) if folder else connector_folder()
    return python or console_python(), str(folder / "mcp_server.py")
