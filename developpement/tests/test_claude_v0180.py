"""V0.18.0 : connecteur Claude (MCP) en lecture seule — protocole, pont local,
outils sur la vraie fenêtre, extension Claude Desktop (.mcpb)."""
import base64
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path

import pytest

from cuvio.claude_connector import mcp_server

_SHARED: dict = {}


@pytest.fixture(scope="module", autouse=True)
def _close_window():
    yield
    window = _SHARED.pop("window", None)
    if window is not None:
        window.claude_link.shutdown()
        window.hide()
        window.deleteLater()


@pytest.fixture()
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def _wait(app, predicate, timeout=20.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    return False


# -- protocole MCP ------------------------------------------------------------------


def test_mcp_handshake_and_tool_list():
    reply = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                               "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                          "clientInfo": {"name": "test"}}})
    result = reply["result"]
    assert result["protocolVersion"] == "2025-06-18"
    assert "tools" in result["capabilities"] and result["serverInfo"]["name"] == "cuvio"
    assert "Ctrl+Z" in result["instructions"]          # V0.18.1 : Claude monte
    # Version inconnue : le serveur propose la sienne.
    other = mcp_server.handle({"jsonrpc": "2.0", "id": 2, "method": "initialize",
                               "params": {"protocolVersion": "1999-01-01"}})
    assert other["result"]["protocolVersion"] in mcp_server.PROTOCOL_VERSIONS
    assert mcp_server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    tools = mcp_server.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})["result"]["tools"]
    names = [tool["name"] for tool in tools]
    assert names[:7] == ["get_status", "get_timeline", "list_media", "get_transcript",
                     "get_frame", "list_commands", "search_sounds"]
    for tool in tools:
        assert tool["description"] and tool["inputSchema"]["type"] == "object"
        if tool["name"] in names[:7]:
            assert tool["annotations"]["readOnlyHint"] is True
    error = mcp_server.handle({"jsonrpc": "2.0", "id": 4, "method": "nimporte/quoi"})
    assert error["error"]["code"] == -32601


def test_connector_explains_when_cutdeck_is_closed(tmp_path, monkeypatch):
    monkeypatch.setenv("CUVIO_BRIDGE_FILE", str(tmp_path / "absent.json"))
    result = mcp_server.run_tool("get_status", {})
    assert result["isError"] and "Autoriser Claude" in result["content"][0]["text"]
    # Fichier resté d'une session fermée : port fermé, même message.
    (tmp_path / "vieux.json").write_text(json.dumps({"port": 9, "token": "x"}))
    monkeypatch.setenv("CUVIO_BRIDGE_FILE", str(tmp_path / "vieux.json"))
    assert "Autoriser Claude" in mcp_server.run_tool("get_status", {})["content"][0]["text"]
    assert mcp_server.run_tool("supprimer_tout", {})["isError"]


# -- pont local ---------------------------------------------------------------------


def test_bridge_runs_requests_on_the_qt_thread_and_checks_the_token(app, tmp_path, monkeypatch):
    from PySide6.QtCore import QThread

    from cuvio.claude_connector.bridge import ClaudeBridge

    seen = []

    def handler(method, params, reply):
        seen.append((method, params, QThread.currentThread() is app.thread()))
        reply({"ok": True, "data": {"echo": params.get("x")}})

    path = tmp_path / "bridge.json"
    bridge = ClaudeBridge(handler, path=path)
    assert bridge.start() and path.is_file()
    info = json.loads(path.read_text())
    assert info["port"] == bridge.port and len(info["token"]) >= 24
    monkeypatch.setenv("CUVIO_BRIDGE_FILE", str(path))
    answers = []
    thread = threading.Thread(target=lambda: answers.append(
        mcp_server.run_tool("get_status", {"x": 7})))
    thread.start()
    assert _wait(app, lambda: answers)
    thread.join()
    assert seen == [("get_status", {"x": 7}, True)]
    assert json.loads(answers[0]["content"][0]["text"]) == {"echo": 7}
    # Mauvais code secret : refusé sans rien exécuter.
    path.write_text(json.dumps({**info, "token": "faux"}))
    refused = []
    thread = threading.Thread(target=lambda: refused.append(mcp_server.run_tool("get_status", {})))
    thread.start()
    assert _wait(app, lambda: refused)
    assert refused[0]["isError"] and "refusé" in refused[0]["content"][0]["text"]
    assert len(seen) == 1
    path.write_text(json.dumps(info))
    bridge.stop()
    assert not path.exists() and not bridge.running


def test_real_stdio_connector_talks_to_cuvio(app, tmp_path):
    """Le connecteur lancé comme par Claude Desktop (python mcp_server.py)."""

    from cuvio.claude_connector.bridge import ClaudeBridge

    path = tmp_path / "bridge.json"
    bridge = ClaudeBridge(lambda m, p, reply: reply({"ok": True, "data": {"outil": m}}), path=path)
    assert bridge.start()
    env = {**os.environ, "CUVIO_BRIDGE_FILE": str(path)}
    process = subprocess.Popen([sys.executable, "-I", mcp_server.__file__], stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, env=env)
    lines = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
         "params": {"name": "get_timeline", "arguments": {}}},
    ]
    process.stdin.write(b"".join(json.dumps(item).encode() + b"\n" for item in lines))
    process.stdin.close()
    out = []
    reader = threading.Thread(target=lambda: out.append(process.stdout.read()))
    reader.start()
    assert _wait(app, lambda: out, 30)
    process.wait(10)
    replies = [json.loads(line) for line in out[0].splitlines()]
    assert [r["id"] for r in replies] == [1, 2]
    assert json.loads(replies[1]["result"]["content"][0]["text"]) == {"outil": "get_timeline"}
    bridge.stop()


# -- outils sur la vraie fenêtre ----------------------------------------------------


def _window():
    from PySide6.QtWidgets import QApplication

    if "window" not in _SHARED:
        app = QApplication.instance() or QApplication([])
        os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="cdclaude-")
        os.environ["CUVIO_NO_TOUR"] = "1"
        from cuvio.ui.main_window import MainWindow

        MainWindow._offer_recovery = lambda self: None
        window = MainWindow()
        window.resize(1280, 800)
        window.show()
        app.processEvents()
        _SHARED["window"] = window
    return _SHARED["window"]


def _call(app, window, method, params=None):
    answers = []
    window.claude_link.tools(method, params or {}, answers.append)
    assert _wait(app, lambda: answers, 30), method
    return answers[0]


def _video(folder: Path) -> str:
    path = folder / "plan.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=320x180:d=3:r=25",
                    "-f", "lavfi", "-i", "sine=f=440:d=3", "-shortest", "-pix_fmt", "yuv420p",
                    str(path)], check=True)
    return str(path)


def test_tools_read_the_open_project(app, tmp_path):
    from cuvio.core.models.subtitle import SubtitleCue

    window = _window()
    controller = window.controller
    assert controller.add_library_files([_video(tmp_path)], 0, None) == 1
    title_id = controller.add_title_at("BONJOUR", 500_000, duration_us=1_000_000)
    controller.project.subtitles = [SubtitleCue(0, 1_200_000, "Salut tout le monde"),
                                    SubtitleCue(1_500_000, 2_500_000, "On commence")]
    status = _call(app, window, "get_status")["data"]
    assert status["nombre"]["clips"] >= 1 and status["duree"] >= 2.9
    assert status["format"]["largeur"] > 0 and status["sequences"][0]["active"]
    timeline = _call(app, window, "get_timeline")["data"]
    clip = timeline["clips"][0]
    assert clip["media"] == "plan.mp4" and clip["debut"] == 0 and clip["piste"].startswith("V")
    assert any(t["id"] == title_id and t["texte"] == "BONJOUR" for t in timeline["titres"])
    late = _call(app, window, "get_timeline", {"start": 10, "end": 12})["data"]
    assert late["clips"] == [] and late["intervalle"] == [10.0, 12.0]
    media = _call(app, window, "list_media")["data"]["medias"]
    assert media[0]["nom"] == "plan.mp4" and media[0]["utilisations"] >= 1 and media[0]["son"]
    transcript = _call(app, window, "get_transcript", {"start": 1.3})["data"]["sous_titres"]
    assert [c["texte"] for c in transcript] == ["On commence"]
    commands = _call(app, window, "list_commands", {"query": "annuler"})["data"]["commandes"]
    assert any(c["id"] == "edit.undo" or "Annuler" in c["nom"] for c in commands)
    every = _call(app, window, "list_commands")["data"]["commandes"]
    assert {"claude.enable", "claude.install", "claude.help"} <= {c["id"] for c in every}
    sounds = _call(app, window, "search_sounds", {"query": "whoosh", "limit": 5})["data"]
    assert sounds["total"] >= 1 and len(sounds["sons"]) <= 5
    assert "whoosh" in sounds["sons"][0]["titre"].lower()
    assert not _call(app, window, "nimporte")["ok"]


def test_get_frame_returns_the_player_image(app, tmp_path):
    from PySide6.QtGui import QImage

    window = _window()
    if not window.controller.project.timeline.clips:
        window.controller.add_library_files([_video(tmp_path)], 0, None)
    answer = _call(app, window, "get_frame", {"time": 1.0, "width": 480})
    assert answer["ok"], answer
    text, image = answer["content"]
    assert image["mimeType"] == "image/png" and "480x" in text["text"]
    picture = QImage.fromData(base64.b64decode(image["data"]))
    assert picture.width() == 480 and picture.height() > 0
    assert abs(window.playback.timeline_position_us - 1_000_000) <= 40_000
    beyond = _call(app, window, "get_frame", {"time": 999})
    assert not beyond["ok"] and "dure" in beyond["error"]


def test_claude_menu_enables_the_bridge_and_shows_the_badge(app):
    window = _window()
    link = window.claude_link
    command = window.commands.registry.get("claude.enable")
    assert command.menu == "Claude" and "Claude" in window.menus
    assert not link.enabled and not link.badge.isVisible()
    window.commands.registry.run("claude.enable")
    assert link.enabled and link.bridge.path.is_file() and command.checked()
    assert link.badge.isVisible() and "Claude" in link.badge.text()
    link.bridge.activity.emit("get_timeline")
    assert "timeline" in link.badge.text()
    window.commands.registry.run("claude.enable")
    assert not link.enabled and not link.bridge.path.exists() and not link.badge.isVisible()


# -- extension Claude Desktop -------------------------------------------------------


def test_bundle_is_a_valid_claude_desktop_extension(tmp_path):
    from cuvio import __version__
    from cuvio.claude_connector import install

    bundle = install.build_bundle(tmp_path, python=r"C:\Cuvio\PythonEnv\Scripts\python.exe")
    assert bundle.name == "Cuvio.mcpb"
    with zipfile.ZipFile(bundle) as archive:
        assert set(archive.namelist()) >= {"manifest.json", "server/mcp_server.py"}
        manifest = json.loads(archive.read("manifest.json"))
        server = archive.read("server/mcp_server.py").decode()
    for key in ("manifest_version", "name", "version", "description", "author", "server"):
        assert manifest[key]
    assert manifest["version"] == __version__ and manifest["author"]["name"]
    config = manifest["server"]["mcp_config"]
    assert manifest["server"]["type"] == "python"
    assert config["command"].endswith("python.exe")
    assert config["args"] == ["${__dirname}/server/mcp_server.py"]
    assert [t["name"] for t in manifest["tools"]] == [t["name"] for t in mcp_server.TOOLS]
    # Le connecteur ne dépend que de la bibliothèque standard.
    assert "cuvio" not in "".join(line for line in server.splitlines()
                                    if line.startswith(("import", "from")))
    block = json.loads(install.manual_config(tmp_path, python="python.exe"))
    entry = block["mcpServers"]["cuvio"]
    assert Path(entry["args"][0]).is_file()


def test_console_python_is_used_instead_of_pythonw(tmp_path):
    from cuvio.claude_connector.install import console_python

    (tmp_path / "pythonw.exe").write_text("")
    (tmp_path / "python.exe").write_text("")
    assert console_python(str(tmp_path / "pythonw.exe")) == str(tmp_path / "python.exe")
    assert console_python(str(tmp_path / "python3")) == str(tmp_path / "python3")


# -- branchement direct dans Claude Desktop (sans .mcpb) ------------------------------


def test_plugging_into_claude_desktop_keeps_other_servers_and_a_backup(tmp_path):
    from cuvio.claude_connector import install

    appdata, local = tmp_path / "Roaming", tmp_path / "Local"
    (appdata / "Claude").mkdir(parents=True)
    config = appdata / "Claude" / "claude_desktop_config.json"
    config.write_text(json.dumps({"theme": "x", "mcpServers": {"autre": {"command": "node"}}}),
                      encoding="utf-8-sig")
    env = {"APPDATA": str(appdata), "LOCALAPPDATA": str(local)}
    written = install.install_into_claude_desktop(environ=env, python="C:/py/python.exe")
    assert written == [config]
    data = json.loads(config.read_text(encoding="utf-8"))
    assert data["theme"] == "x" and data["mcpServers"]["autre"] == {"command": "node"}
    entry = data["mcpServers"]["cuvio"]
    assert entry["command"] == "C:/py/python.exe" and Path(entry["args"][0]).is_file()
    assert len(list(config.parent.glob("claude_desktop_config.sauvegarde-*.json"))) == 1
    install.install_into_claude_desktop(environ=env, python="C:/py/python.exe")     # rejouable
    again = json.loads(config.read_text(encoding="utf-8"))
    assert list(again["mcpServers"]) == ["autre", "cuvio"]


def test_plugging_in_creates_the_file_and_refuses_a_broken_one(tmp_path):
    from cuvio.claude_connector import install

    appdata, local = tmp_path / "Roaming", tmp_path / "Local"
    env = {"APPDATA": str(appdata), "LOCALAPPDATA": str(local)}
    created = install.install_into_claude_desktop(environ=env, python="python.exe")[0]
    assert "cuvio" in json.loads(created.read_text())["mcpServers"]
    created.write_text("{ pas du json", encoding="utf-8")
    with pytest.raises(ValueError):
        install.install_into_claude_desktop(environ=env, python="python.exe")
    assert created.read_text() == "{ pas du json"                  # rien d'écrasé
    created.write_text('{"mcpServers": []}', encoding="utf-8")
    with pytest.raises(ValueError):
        install.install_into_claude_desktop(environ=env, python="python.exe")


def test_microsoft_store_install_is_found(tmp_path):
    from cuvio.claude_connector import install

    store = tmp_path / "Local" / "Packages" / "Claude_abc123" / "LocalCache" / "Roaming" / "Claude"
    store.mkdir(parents=True)
    (store / "claude_desktop_config.json").write_text("{}")
    env = {"APPDATA": str(tmp_path / "Roaming"), "LOCALAPPDATA": str(tmp_path / "Local")}
    assert install.pick_config(install.config_candidates(env)) == store / "claude_desktop_config.json"


def test_root_installer_script_runs_with_the_cutdeck_python(tmp_path):
    root = Path(__file__).resolve().parents[2]
    env = {**os.environ, "APPDATA": str(tmp_path / "R"), "LOCALAPPDATA": str(tmp_path / "L"),
           "PYTHONPATH": ""}
    done = subprocess.run([sys.executable, str(root / "src" / "cuvio" / "claude_connector" / "brancher.py")], env=env,
                          capture_output=True, text=True, encoding="utf-8")
    assert done.returncode == 0 and "écrit dans la configuration" in done.stdout
    assert (tmp_path / "R" / "Claude" / "claude_desktop_config.json").is_file()
    bat = (root / "INSTALLER_CLAUDE.bat").read_bytes().decode("ascii", "replace")
    assert "brancher.py" in bat and "cuvio-runtime.txt" in bat and "\r\n" in bat


def test_dialog_plug_in_button_writes_the_config(app, tmp_path, monkeypatch):
    window = _window()
    monkeypatch.setenv("APPDATA", str(tmp_path / "R"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "L"))
    window.claude_link.install()
    app.processEvents()
    window.claude_link._plug_in()
    assert "branché" in window.claude_link._dialog.findChildren(
        type(window.claude_link.badge))[-1].text()
    assert (tmp_path / "R" / "Claude" / "claude_desktop_config.json").is_file()
    window.claude_link._dialog.close()
    window.claude_link.set_enabled(False, quiet=True)


def test_every_claude_config_found_is_plugged_in(tmp_path):
    """On ne sait pas lequel Claude lit (installation classique, dossier voisin, Store) :
    on les branche tous, et un fichier cassé n'empêche pas les autres."""

    from cuvio.claude_connector import install

    roaming, local = tmp_path / "Roaming", tmp_path / "Local"
    classic = roaming / "Claude" / "claude_desktop_config.json"
    sibling = roaming / "Claude-3p" / "claude_desktop_config.json"
    store = (local / "Packages" / "Claude_abc" / "LocalCache" / "Roaming" / "Claude"
             / "claude_desktop_config.json")
    broken = roaming / "ClaudeAncien" / "claude_desktop_config.json"
    for path, text in ((classic, "{}"), (sibling, '{"mcpServers": {"x": {}}}'),
                       (store, ""), (broken, "{ casse")):
        path.parent.mkdir(parents=True)
        path.write_text(text)
    env = {"APPDATA": str(roaming), "LOCALAPPDATA": str(local)}
    written = install.install_into_claude_desktop(environ=env, python="python.exe")
    assert set(written) == {classic, sibling, store}
    for path in written:
        assert "cuvio" in json.loads(path.read_text())["mcpServers"]
    assert broken.read_text() == "{ casse"
    assert json.loads(sibling.read_text())["mcpServers"]["x"] == {}


def test_dialog_mcpb_button_builds_the_extension(app, tmp_path, monkeypatch):
    from cuvio.claude_connector import install

    window = _window()
    monkeypatch.setenv("APPDATA", str(tmp_path / "R"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "L"))
    monkeypatch.setattr(install, "reveal", lambda path: None)
    window.claude_link.install()
    window.claude_link._mcpb()
    assert (tmp_path / "L" / "Cuvio" / "Claude" / "Cuvio.mcpb").is_file()
    window.claude_link._dialog.close()
    window.claude_link.set_enabled(False, quiet=True)


def test_root_script_also_builds_the_drag_and_drop_extension(tmp_path):
    root = Path(__file__).resolve().parents[2]
    env = {**os.environ, "APPDATA": str(tmp_path / "R"), "LOCALAPPDATA": str(tmp_path / "L"),
           "PYTHONPATH": ""}
    done = subprocess.run([sys.executable, str(root / "src" / "cuvio" / "claude_connector"
                                                / "brancher.py")], env=env, capture_output=True,
                          text=True, encoding="utf-8")
    assert done.returncode == 0 and "Cuvio.mcpb" in done.stdout and "Extensions" in done.stdout
