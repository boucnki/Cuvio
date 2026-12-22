"""V1.13.0 : plusieurs médias glissés d'un coup, onglet IA > Montage, connecteur Claude
(nouveau dossier de Claude Desktop, ancienne extension CutDeck), carte d'ennui cohérente."""

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def window(app):
    os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="cd1130-")
    os.environ["CUVIO_NO_TOUR"] = "1"
    from PySide6.QtWidgets import QMessageBox

    from cuvio.ui.main_window import MainWindow

    MainWindow._offer_recovery = lambda self: None
    QMessageBox.critical = staticmethod(lambda *args, **kwargs: None)
    win = MainWindow()
    win._quiet_dialogs = True
    app.processEvents()
    yield win
    win.controller._set_dirty(False)
    win.claude_link.shutdown()
    win.close()
    win.deleteLater()
    app.processEvents()


def _wait(app, predicate, timeout=60.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_version():
    import cuvio
    from cuvio.claude_connector import mcp_server

    assert cuvio.__version__.startswith("1.13")
    assert mcp_server.SERVER_VERSION == cuvio.__version__


# -- plusieurs médias ------------------------------------------------------------------------


def test_multi_selection_survives_a_library_refresh(app, window, tmp_path):
    controller = window.controller
    controller.new_project()
    paths = []
    for index in range(4):
        path = tmp_path / f"m{index}.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                        f"testsrc2=s=160x90:r=25:d={1 + index}", "-pix_fmt", "yuv420p",
                        str(path)], check=True)
        paths.append(str(path))
    controller.import_media(paths)
    assert _wait(app, lambda: len(controller.project.media) == 4)
    library = window.media_widget
    library.list_widget.selectAll()
    assert len(library.selected_media_ids) == 4
    # un aperçu prêt, un média retrouvé… : la liste est reconstruite
    library.set_media(controller.project.media)
    assert len(library.selected_media_ids) == 4
    ids = library.selected_media_ids
    window.timeline_panel.view.insertMediaListRequested.emit(ids, 0, 0)
    assert _wait(app, lambda: len(controller.project.timeline.clips) == 4)


# -- onglet IA > Montage ---------------------------------------------------------------------


def test_ai_tab_has_a_montage_category(app, window):
    from cuvio.ui.ai_panel import MONTAGE_GROUP, MONTAGE_TOOLS

    panel = window.ai_panel
    button = panel.categories.button(MONTAGE_GROUP)
    assert button.text() == "Montage"
    window.sidebar_tabs.setCurrentWidget(window.ai_tab)
    button.click()
    assert not panel.montage_hint.isHidden()
    for command_id, *_rest in MONTAGE_TOOLS:
        assert not panel.montage_tiles[command_id].isHidden()
    assert panel.voice_section.header.isHidden()
    panel.categories.button(1).click()
    assert panel.montage_tiles["sequence.attention"].isHidden()
    panel.categories.button(0).click()
    # plus dans le menu Séquence, toujours dans la palette (Ctrl+K)
    for command_id, *_rest in MONTAGE_TOOLS:
        assert not window.commands.registry.get(command_id).menu
        assert window.commands.action(command_id) is not None
    assert window.commands.registry.get("multicam.create").menu == "Séquence"


def test_montage_tile_runs_its_command(app, window, monkeypatch):
    calls = []
    monkeypatch.setattr(window.commands, "trigger", lambda cid: calls.append(cid) or
                        type("R", (), {"ok": True, "reason": ""})())
    window.ai_panel.montage_tiles["sequence.copy_style"].click()
    assert calls == ["sequence.copy_style"]


# -- connecteur Claude -----------------------------------------------------------------------


def test_new_claude_desktop_data_folder_is_plugged_in(tmp_path):
    from cuvio.claude_connector import install

    local = tmp_path / "Local"
    old = local / "Packages" / "Claude_pzs8sxrjxfjjc" / "LocalCache" / "Roaming" / "Claude"
    new = local / "Claude-Data" / "claude_pzs8sxrjxfjjc"
    for folder in (old, new):
        folder.mkdir(parents=True)
        (folder / "claude_desktop_config.json").write_text(
            json.dumps({"mcpServers": {"autre": {"command": "x"}}}), encoding="utf-8")
    (old / ".user-data-left.claude_pzs8sxrjxfjjc").write_text("{}", encoding="utf-8")
    (new / "Claude Extensions" / "local.mcpb.cutdeck.cutdeck").mkdir(parents=True)
    env = {"LOCALAPPDATA": str(local), "APPDATA": str(tmp_path / "Roaming")}
    candidates = install.config_candidates(env)
    assert new / "claude_desktop_config.json" in candidates
    assert install.pick_configs(candidates) == [new / "claude_desktop_config.json"]
    written = install.install_into_claude_desktop(environ=env, python=sys.executable,
                                                  folder=tmp_path / "srv")
    assert written == [new / "claude_desktop_config.json"]
    data = json.loads((new / "claude_desktop_config.json").read_text(encoding="utf-8"))
    assert set(data["mcpServers"]) == {"autre", "cuvio"}
    assert install.legacy_extensions(env) == [new / "Claude Extensions" / "local.mcpb.cutdeck.cutdeck"]


OLD_SERVER = '''
import json, os, socket, sys
from pathlib import Path
SERVER_VERSION = "0.18.3"
def _version(text):
    return tuple(int(p) for p in text.split(".") if p.isdigit())
def newer_copy():
    fresh = Path(os.environ["LOCALAPPDATA"]) / "CutDeck" / "Claude" / "mcp_server.py"
    for line in fresh.read_text(encoding="utf-8").splitlines():
        if line.startswith("SERVER_VERSION = "):
            v = line.split("=", 1)[1].strip().strip("\\"'")
            return fresh if _version(v) > _version(SERVER_VERSION) else None
if __name__ == "__main__":
    fresh = newer_copy()
    if fresh is not None:
        import runpy
        runpy.run_path(str(fresh), run_name="__main__")
    else:
        print("ANCIEN")
'''


def test_old_cutdeck_extension_reaches_cuvio(app, tmp_path, monkeypatch):
    """Chez Clément : l'extension CutDeck (V0.18.3) de Claude Desktop cherchait le pont
    dans %LOCALAPPDATA%\\CutDeck et répondait « CutDeck ne répond pas »."""

    from cuvio.claude_connector.bridge import ClaudeBridge

    local = tmp_path / "Local"
    (local / "CutDeck").mkdir(parents=True)
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    bridge = ClaudeBridge(lambda m, p, reply: reply({"ok": True, "data": {"outil": m}}))
    assert bridge.start()
    try:
        legacy = local / "CutDeck" / "claude-bridge.json"
        info = json.loads(legacy.read_text(encoding="utf-8"))
        assert info["port"] == bridge.port and info["token"] == bridge.token
        relay = local / "CutDeck" / "Claude" / "mcp_server.py"
        assert relay.is_file() and 'SERVER_VERSION = "1.13' in relay.read_text(encoding="utf-8")
        old = tmp_path / "ext" / "server" / "mcp_server.py"
        old.parent.mkdir(parents=True)
        old.write_text(OLD_SERVER, encoding="utf-8")
        messages = (json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {},
            "clientInfo": {"name": "t", "version": "1"}}}) + "\n")
        env = {**os.environ, "LOCALAPPDATA": str(local), "PYTHONIOENCODING": "utf-8"}
        done = subprocess.run([sys.executable, str(old)], input=messages, capture_output=True,
                              text=True, encoding="utf-8", timeout=30, env=env)
        first = json.loads(done.stdout.splitlines()[0])
        assert first["result"]["serverInfo"]["name"] == "cuvio", done.stdout + done.stderr
    finally:
        bridge.stop()
    assert not (local / "CutDeck" / "claude-bridge.json").exists()


def test_no_legacy_bridge_on_a_new_pc(tmp_path, monkeypatch):
    from cuvio.claude_connector.bridge import ClaudeBridge

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    bridge = ClaudeBridge(lambda m, p, reply: reply({"ok": True}))
    assert bridge.start()
    bridge.stop()
    assert not (tmp_path / "CutDeck").exists()


# -- carte d'ennui ---------------------------------------------------------------------------


def test_fixed_static_shots_are_not_flagged_again():
    """Chez Clément, « Tout corriger » une 2e fois recoupait encore 19 plans : les
    morceaux de 5 s étaient toujours « figés » (seuil 4 s)."""

    from cuvio.services import attention_map as am
    from cuvio.services.highlights import Signals

    levels = np.full(600, -20.0, np.float32) + np.tile(np.array([0, -6, 2, -3, 1], np.float32), 120)
    signals = Signals(duration_us=60_000_000, levels=levels,
                      motion=np.full(60, 0.03, np.float32))
    first = am.analyze(signals, changes_us=[0])
    static = [z for z in first.zones if z.kind == "plan_fige"]
    assert static
    cuts = sorted({0, *[t for z in static for t in z.splits]})
    again = am.analyze(signals, changes_us=cuts)
    assert not [z for z in again.zones if z.kind == "plan_fige"], [z.to_dict() for z in again.zones]
