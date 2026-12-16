"""V0.23.1 : connecteur ChatGPT, best of et recadrage rapides sur les rushs longs,
import d'un projet Premiere Pro (.prproj)."""

import os
import subprocess
import sys
import tempfile
import time
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from prproj_fixture import write_prproj  # noqa: E402

from cuvio.services import interchange  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def window(app):
    os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="cd0231-")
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


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    folder = tmp_path_factory.mktemp("rushs231")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc2=s=320x240:r=25:d=10", "-f", "lavfi", "-i", "sine=f=440:d=10",
                    "-shortest", "-pix_fmt", "yuv420p", "-c:a", "aac", str(folder / "A.mp4")],
                   check=True)
    # un « rush » de 4 min : un carré blanc qui traverse l'image de gauche à droite
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "color=c=black:s=320x180:r=10:d=240", "-f", "lavfi", "-i",
                    "color=c=white:s=30x30:r=10:d=240", "-filter_complex",
                    "[0][1]overlay=x='10+t*1.1+20*sin(t*6)':y=70", "-pix_fmt", "yuv420p",
                    "-g", "20", str(folder / "long.mp4")], check=True)
    return folder


# -- connecteur ChatGPT -------------------------------------------------------------------------


def test_chatgpt_config_is_merged(tmp_path):
    from cuvio.claude_connector import install

    home = tmp_path / "codex"
    home.mkdir()
    config = home / "config.toml"
    config.write_text('model = "gpt-5"\n\n[mcp_servers.autre]\ncommand = "autre.exe"\n\n'
                      '[mcp_servers.cuvio]\ncommand = "ancien"\n[mcp_servers.cuvio.env]\n'
                      'A = "1"\n\n[profiles.rapide]\nmodel = "mini"\n', encoding="utf-8")
    python = r"C:\Users\Clément\AppData\Local\Cuvio\python\python.exe"
    written = install.install_into_chatgpt(environ={"CODEX_HOME": str(home)}, python=python,
                                           folder=tmp_path / "connecteur")
    assert written == config
    data = tomllib.loads(config.read_text(encoding="utf-8"))
    entry = data["mcp_servers"]["cuvio"]
    assert entry["command"] == python
    assert entry["args"] == [str(tmp_path / "connecteur" / "mcp_server.py")]
    assert entry["env"] == {"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
    assert "A" not in entry                                  # l'ancienne entrée est remplacée
    assert data["mcp_servers"]["autre"]["command"] == "autre.exe"
    assert data["profiles"]["rapide"]["model"] == "mini" and data["model"] == "gpt-5"
    assert (tmp_path / "connecteur" / "mcp_server.py").is_file()
    assert list(home.glob("config.sauvegarde-*.toml"))      # copie de l'ancien fichier
    # deuxième passage : toujours une seule entrée
    install.install_into_chatgpt(environ={"CODEX_HOME": str(home)}, python=python,
                                 folder=tmp_path / "connecteur")
    assert config.read_text(encoding="utf-8").count("[mcp_servers.cuvio]") == 1
    # sans CODEX_HOME : %USERPROFILE%\.codex\config.toml, créé s'il manque
    fresh = install.install_into_chatgpt(environ={"USERPROFILE": str(tmp_path / "moi")},
                                         python="python.exe", folder=tmp_path / "connecteur")
    assert fresh == tmp_path / "moi" / ".codex" / "config.toml"
    assert tomllib.loads(fresh.read_text(encoding="utf-8"))["mcp_servers"]["cuvio"]


def test_chatgpt_installer_and_menu(window):
    bat = ROOT / "INSTALLER_CHATGPT.bat"
    raw = bat.read_bytes()
    assert b"\r\n" in raw and b"brancher.py\" chatgpt" in raw
    assert window.commands.action("claude.install_chatgpt") is not None
    window.claude_link.install_chatgpt()
    assert window.claude_link._chatgpt_dialog.isVisible()
    window.claude_link._chatgpt_dialog.close()


def test_the_badge_names_the_app_that_drives(window):
    from cuvio.claude_connector import mcp_server

    answer = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "clientInfo": {"name": "codex-mcp-client"}}})
    assert answer["result"]["serverInfo"]["name"] == "cuvio"
    assert mcp_server._STATE["client"] == "codex-mcp-client"
    link = window.claude_link
    link.bridge.client_name = "codex-mcp-client"
    assert link.agent_name() == "ChatGPT"
    link.bridge.client_name = "claude-ai"
    assert link.agent_name() == "Claude"
    mcp_server._STATE["client"] = ""


# -- rushs longs ---------------------------------------------------------------------------------


def test_long_clip_reframe_jumps_instead_of_decoding_everything(media, monkeypatch):
    from cuvio.core.models.clip import TimelineClip
    from cuvio.services import auto_reframe

    assert auto_reframe.sample_plan(20) == (80, True)
    assert auto_reframe.sample_plan(2000) == (auto_reframe.MAX_SAMPLES, False)
    monkeypatch.setattr(auto_reframe, "MAX_SAMPLES", 24)
    clip = TimelineClip(id="c", media_id="m", timeline_start_us=0, source_in_us=0,
                        source_out_us=240_000_000, track=0)
    item = SimpleNamespace(width=320, height=180, source_path=str(media / "long.mp4"),
                           has_video=True, is_image=False)

    class NoFaces:
        def detect(self, frame):
            return True, None

    seen: list[float] = []
    started = time.time()
    track, method = auto_reframe.analyze_clip(clip, item, "ffmpeg", progress=seen.append,
                                              detector_factory=lambda w, h: NoFaces())
    assert time.time() - started < 60
    assert seen and seen[-1] == pytest.approx(1.0) and seen == sorted(seen)
    assert method == "mouvement"
    assert track.point_at(230_000_000)[0] > track.point_at(10_000_000)[0] + 0.4
    # Annuler arrête tout de suite
    calls = {"n": 0}

    def cancel():
        calls["n"] += 1
        return calls["n"] > 2

    started = time.time()
    auto_reframe.analyze_clip(clip, item, "ffmpeg", cancel=cancel,
                              detector_factory=lambda w, h: NoFaces())
    assert time.time() - started < 30


def test_long_clip_motion_for_the_best_of(media):
    from cuvio.core.models.clip import TimelineClip
    from cuvio.services import highlights

    clip = TimelineClip(id="c", media_id="m", timeline_start_us=0, source_in_us=0,
                        source_out_us=240_000_000, track=0)
    item = SimpleNamespace(width=320, height=180, source_path=str(media / "long.mp4"),
                           has_video=True, is_image=False)
    seen: list[float] = []
    values = highlights._clip_motion_sampled("ffmpeg", item, clip, 96, 54, progress=seen.append)
    assert len(values) >= 100 and seen[-1] == pytest.approx(1.0)
    assert all(0 <= t <= 240 for t, _v in values)
    assert max(v for _t, v in values) > 0


def test_best_of_reports_progress_while_rendering(app, window, media):
    from cuvio.ui import pro_tools

    controller = window.controller
    controller.new_project()
    controller.import_media([str(media / "A.mp4")])
    assert _wait(app, lambda: len(controller.project.media) == 1)
    controller.add_media_to_timeline(next(iter(controller.project.media)))
    assert _wait(app, lambda: controller.project.timeline.clips)
    seen: list[int] = []
    job = pro_tools._highlights_job(controller.project, window._ffmpeg_path(), 4_000_000,
                                    use_laughs=False)
    worker = SimpleNamespace(stop=False, progressed=SimpleNamespace(
        emit=lambda value, text: seen.append(value)))
    result = job(worker)
    assert result is not None and result["chosen"]
    assert seen == sorted(seen) and seen[-1] == 90 and len(set(seen)) >= 3, seen


# -- projet Premiere Pro -------------------------------------------------------------------------


def test_prproj_reader(media, tmp_path):
    path = write_prproj(tmp_path / "projet.prproj", str(media / "A.mp4"))
    assert interchange.prproj_sequences(path) == [("Montage", 4), ("Courte", 1)]
    timeline = interchange.read_timeline(path)
    assert (timeline.name, timeline.width, timeline.height, timeline.fps) == (
        "Montage", 1080, 1920, (25, 1))
    video = [c for c in timeline.clips if c.kind == "video"]
    assert [(c.start_us, c.end_us, c.in_us, c.out_us) for c in video] == [
        (0, 2_000_000, 1_000_000, 3_000_000), (2_000_000, 4_000_000, 4_000_000, 8_000_000)]
    assert video[1].speed == pytest.approx(200.0) and video[0].fit_frame
    assert interchange.read_timeline(path, "Courte").name == "Courte"
    assert interchange._pr_fps(8_475_667_200) == (30000, 1001)
    with pytest.raises(interchange.InterchangeError, match="FCP 7 XML"):
        interchange.read_timeline(tmp_path / "projet.drp")


def test_prproj_import_from_the_project_menu(app, window, media, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog

    path = write_prproj(tmp_path / "projet.prproj", str(media / "A.mp4"))
    controller = window.controller
    controller.new_project()
    asked = {}

    def pick(*args, **kwargs):
        asked["filter"] = args[3] if len(args) > 3 else kwargs.get("filter", "")
        return str(path), ""

    monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(pick))
    window._import_project()
    assert "*.prproj" in asked["filter"] and "*.xml" in asked["filter"]
    assert _wait(app, lambda: controller.project.timeline.clips)
    settings = controller.project.settings
    assert (settings.width, settings.height) == (1080, 1920)
    clips = sorted(controller.project.timeline.clips, key=lambda c: c.timeline_start_us)
    assert len(clips) == 2                                  # le son reste dans ses plans
    assert not clips[0].muted and clips[0].scale_percent == pytest.approx(100.0)
    assert clips[1].speed_percent == pytest.approx(200.0)
    assert clips[1].source_in_us == 4_000_000
    names = [slot.name for slot in controller.project.sequences]
    assert any(name.startswith("Montage") for name in names)


def test_claude_imports_a_prproj_sequence(app, window, media, tmp_path):
    path = write_prproj(tmp_path / "projet.prproj", str(media / "A.mp4"))
    window.controller.new_project()
    answers = []
    window.claude_link.tools("exchange_xml", {"action": "import", "path": str(path),
                                              "sequence": "Courte"}, answers.append)
    assert _wait(app, lambda: answers)
    assert answers[0]["ok"], answers[0]
    assert len(window.controller.project.timeline.clips) == 1
