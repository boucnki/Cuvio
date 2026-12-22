"""V0.24.0 : CutDeck devient Cuvio. Rien ne se perd : anciens dossiers, réglages,
projets .cutdeck.json et entrée de connecteur « cutdeck » sont repris ou remplacés."""

import json
import re
from pathlib import Path

import cuvio
from cuvio import legacy
from cuvio.claude_connector import install
from cuvio.services.media_relink import collection_folder
from cuvio.services.project_manager import ProjectManager

ROOT = Path(__file__).resolve().parents[2]


def test_version_and_name():
    assert cuvio.__version__.startswith(("1.0", "1.1", "1.2", "1.3", "1.4", "1.5", "1.6", "1.7", "1.8", "1.9", "1.10", "1.11", "1.12", "1.13"))
    assert (ROOT / "INSTALLER_CUVIO.bat").is_file() and (ROOT / "LANCER_CUVIO.bat").is_file()
    assert (ROOT / "run_cuvio.py").is_file()
    assert (ROOT / "resources" / "icons" / "cuvio.ico").is_file()
    assert (ROOT / "resources" / "icons" / "cuvio.png").is_file()
    assert not (ROOT / "src" / "cutdeck").exists()


def test_no_visible_cutdeck_left_in_the_code():
    allowed = {"legacy.py", "install.py", "app.py", "transcription_service.py",
               "bridge.py", "claude_link.py"}   # V1.13.0 : ancienne extension CutDeck   # reprise de l'ancien nom
    offenders = []
    for path in (ROOT / "src" / "cuvio").rglob("*.py"):
        if path.name in allowed:
            continue
        text = path.read_text(encoding="utf-8")
        if re.search(r"CutDeck|CUTDECK", text):
            offenders.append(path.name)
    assert offenders == []


def test_old_data_folder_moves_but_the_shared_python_stays(tmp_path):
    local = tmp_path / "Local"
    old = local / "CutDeck"
    (old / "Runtime" / "PythonEnv").mkdir(parents=True)
    (old / "models" / "whisper").mkdir(parents=True)
    (old / "models" / "whisper" / "m.bin").write_text("x")
    (old / "mes-styles.json").write_text("{}")
    moved = legacy.migrate_user_data({"LOCALAPPDATA": str(local)}, home=tmp_path / "home")
    assert (local / "Cuvio" / "models" / "whisper" / "m.bin").is_file()
    assert (local / "Cuvio" / "mes-styles.json").is_file()
    assert (old / "Runtime" / "PythonEnv").is_dir()          # un venv ne se déplace pas
    assert not (old / "models").exists()
    assert "CutDeck/models" in moved


def test_migration_never_overwrites_and_is_repeatable(tmp_path):
    local = tmp_path / "Local"
    (local / "CutDeck").mkdir(parents=True)
    (local / "CutDeck" / "mes-styles.json").write_text("ancien")
    (local / "Cuvio").mkdir()
    (local / "Cuvio" / "mes-styles.json").write_text("nouveau")
    env = {"LOCALAPPDATA": str(local)}
    legacy.migrate_user_data(env, home=tmp_path / "h")
    legacy.migrate_user_data(env, home=tmp_path / "h")
    assert (local / "Cuvio" / "mes-styles.json").read_text() == "nouveau"
    assert (local / "CutDeck" / "mes-styles.json").read_text() == "ancien"


def test_documents_and_videos_folders_follow(tmp_path):
    home = tmp_path / "h"
    (home / "Documents" / "CutDeck" / "Ma bibliothèque").mkdir(parents=True)
    (home / "Documents" / "CutDeck" / "Ma bibliothèque" / "son.wav").write_text("x")
    legacy.migrate_user_data({}, home=home)
    assert (home / "Documents" / "Cuvio" / "Ma bibliothèque" / "son.wav").is_file()


def test_user_settings_named_cutdeck_still_work():
    env = {"CUTDECK_PIXABAY_KEY": "k", "CUVIO_PEXELS_KEY": "p", "CUTDECK_PEXELS_KEY": "autre"}
    assert legacy.alias_environment(env) == 1
    assert env["CUVIO_PIXABAY_KEY"] == "k"
    assert env["CUVIO_PEXELS_KEY"] == "p"          # le nouveau nom l'emporte


def test_qsettings_are_copied_once():
    from PySide6.QtCore import QSettings

    old = QSettings("CutDeck", "CutDeck")
    old.clear()
    new = QSettings("Cuvio", "Cuvio")
    new.clear()
    old.setValue("tour/done", True)
    old.setValue("export/dossier", "D:/Videos")
    old.sync()
    assert legacy.migrate_qsettings() == 2
    assert str(QSettings("Cuvio", "Cuvio").value("export/dossier")) == "D:/Videos"
    old.setValue("export/dossier", "E:/Autre")
    old.sync()
    assert legacy.migrate_qsettings() == 0          # déjà repris : pas d'écrasement
    assert str(QSettings("Cuvio", "Cuvio").value("export/dossier")) == "D:/Videos"
    old.clear()
    QSettings("Cuvio", "Cuvio").clear()


def test_shared_python_found_in_the_old_folder(tmp_path, monkeypatch):
    from cuvio.services import transcription_service as ts

    local = tmp_path / "Local"
    (local / "CutDeck" / "Runtime").mkdir(parents=True)
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    assert ts.runtime_root() == local / "CutDeck" / "Runtime"
    (local / "Cuvio" / "Runtime").mkdir(parents=True)
    assert ts.runtime_root() == local / "Cuvio" / "Runtime"


def test_claude_config_replaces_the_old_entry_and_keeps_the_others():
    text = json.dumps({"mcpServers": {"cutdeck": {"command": "ancien"}, "autre": {"command": "x"}}})
    data = install.merge_config(text, {"command": "nouveau"})
    assert set(data["mcpServers"]) == {"cuvio", "autre"}
    assert data["mcpServers"]["cuvio"]["command"] == "nouveau"


def test_chatgpt_config_replaces_the_old_section():
    text = (
        "model = 'x'\n\n[mcp_servers.cutdeck]\ncommand = 'ancien'\nargs = ['a']\n\n"
        "[mcp_servers.cutdeck.env]\nA = '1'\n\n[mcp_servers.autre]\ncommand = 'y'\n"
    )
    merged = install.merge_chatgpt_config(text, install.chatgpt_block("py", "script"))
    assert "cutdeck" not in merged
    assert merged.count("[mcp_servers.cuvio]") == 1
    assert "[mcp_servers.autre]" in merged and "model = 'x'" in merged


def test_old_project_files_open_and_save_in_place(tmp_path):
    manager = ProjectManager()
    project = manager.new_project("Film")
    old = tmp_path / "film.cutdeck.json"
    saved = manager.save(project, old)
    assert saved.name == "film.cutdeck.json"                     # pas de double extension
    assert manager.load(saved).name == "Film"
    fresh = manager.save(project, tmp_path / "neuf")
    assert fresh.name == "neuf.cuvio.json"
    assert collection_folder(old).name == "film_medias"          # dossier de médias inchangé
    assert collection_folder(tmp_path / "neuf.cuvio.json").name == "neuf_medias"


def test_connector_server_is_named_cuvio():
    from cuvio.claude_connector import mcp_server

    reply = mcp_server.handle({"id": 1, "method": "initialize", "params": {}})
    assert reply["result"]["serverInfo"]["name"] == "cuvio"
