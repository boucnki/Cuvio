"""V0.18.1 : Claude monte — outils d'écriture (une étape d'annulation chacun,
tout annulé si une partie échoue), analyse des rushs, planche d'images, liste
des outils demandée à Cuvio, connecteur qui se met à jour."""
import base64
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest import mock

import pytest

from cuvio.claude_connector import mcp_server

_SHARED: dict = {}


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def window(app):
    os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="cdclaude181-")
    os.environ["CUVIO_NO_TOUR"] = "1"
    from cuvio.ui.main_window import MainWindow

    MainWindow._offer_recovery = lambda self: None
    win = MainWindow()
    win.resize(1280, 800)
    win.show()
    app.processEvents()
    yield win
    win.claude_link.shutdown()
    win.hide()
    win.deleteLater()


@pytest.fixture(scope="module")
def rush(tmp_path_factory):
    folder = tmp_path_factory.mktemp("rushs")
    path = folder / "rush A.mp4"
    # 3 s de mire, coupe nette, 3 s d'une autre image : deux plans.
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                    "testsrc=s=320x180:d=3:r=25", "-f", "lavfi", "-i",
                    "smptebars=s=320x180:d=3:r=25", "-f", "lavfi", "-i", "sine=f=440:d=6",
                    "-filter_complex", "[0:v][1:v]concat=n=2:v=1[v]", "-map", "[v]",
                    "-map", "2:a", "-shortest", "-pix_fmt", "yuv420p", str(path)], check=True)
    second = folder / "rush B.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                    "testsrc2=s=320x180:d=4:r=25", "-f", "lavfi", "-i", "sine=f=660:d=4",
                    "-shortest", "-pix_fmt", "yuv420p", str(second)], check=True)
    return folder


def _wait(app, predicate, timeout=30.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    return False


def call(app, window, method, params=None, timeout=60.0):
    answers = []
    window.claude_link.tools(method, params or {}, answers.append)
    assert _wait(app, lambda: answers, timeout), method
    return answers[0]


def ok(app, window, method, params=None, **kw):
    answer = call(app, window, method, params, **kw)
    assert answer["ok"], answer
    return answer.get("data", answer)


def _fresh(app, window, rush):
    window.controller.new_project()
    data = ok(app, window, "import_media", {"paths": [str(rush)]})
    names = {m["nom"]: m["id"] for m in data["medias"]}
    assert set(names) == {"rush A.mp4", "rush B.mp4"}
    return names


# -- montage ------------------------------------------------------------------------


def test_assemble_is_one_undo_step(app, window, rush):
    media = _fresh(app, window, rush)
    timeline = window.controller.project.timeline
    data = ok(app, window, "assemble", {"segments": [
        {"media_id": media["rush A.mp4"], "start": 0.5, "end": 2.0},
        {"media_id": media["rush B.mp4"], "start": 1.0, "end": 3.0, "volume_db": -6},
        {"media_id": "rush A.mp4", "start": 3.5, "end": 5.0},
    ]})
    assert len(data["clips"]) == 3 and data["annuler"].startswith("Claude : Montage")
    clips = timeline.sorted_clips()
    assert [c.duration_us / 1e6 for c in clips] == pytest.approx([1.5, 2.0, 1.5], abs=0.05)
    assert clips[0].timeline_start_us == 0
    assert clips[1].timeline_start_us == clips[0].timeline_end_us
    assert abs(clips[1].source_in_us - 1_000_000) <= 40_000 and clips[1].volume_db == -6
    window.controller.undo()
    assert not window.controller.project.timeline.clips          # un seul Ctrl+Z


def test_a_failing_tool_changes_nothing(app, window, rush):
    media = _fresh(app, window, rush)
    ok(app, window, "assemble", {"segments": [{"media_id": media["rush A.mp4"], "end": 2}]})
    before = window.controller.project.to_dict()
    label = window.controller.history.undo_label
    answer = call(app, window, "assemble", {"segments": [
        {"media_id": media["rush B.mp4"], "end": 2}, {"media_id": "inconnu"}]})
    assert not answer["ok"] and "rien n'a été modifié" in answer["error"]
    after = window.controller.project.to_dict()
    assert after["timeline"] == before["timeline"]
    assert window.controller.history.undo_label == label
    answer = call(app, window, "edit_clips", {"changes": [{"clip_id": "nope", "volume_db": 3}]})
    assert not answer["ok"] and "introuvable" in answer["error"]


def test_edit_split_delete_and_cut_ranges(app, window, rush):
    media = _fresh(app, window, rush)
    data = ok(app, window, "assemble", {"segments": [
        {"media_id": media["rush A.mp4"], "start": 0, "end": 4},
        {"media_id": media["rush B.mp4"], "start": 0, "end": 4}]})
    first, second = (c["clip_id"] for c in data["clips"])
    ok(app, window, "edit_clips", {"changes": [
        {"clip_id": first, "volume_db": -3, "scale_percent": 120, "muted": True},
        {"clip_id": second, "color": {"saturation_percent": 130}}]})
    controller = window.controller
    clip = controller._clip(first)
    assert clip.volume_db == -3 and clip.scale_percent == 120 and clip.muted
    assert controller._clip(second).saturation_percent == 130
    assert controller.history.undo_label.startswith("Claude : Réglage de 2")
    ok(app, window, "split", {"time": 2.0})
    assert len(controller.project.timeline.clips) == 3
    duration = controller.project.timeline.duration_us
    ok(app, window, "cut_ranges", {"ranges": [[1.0, 2.0], [5.0, 5.5]]})
    assert abs(controller.project.timeline.duration_us - (duration - 1_500_000)) <= 80_000
    ids = [c.id for c in controller.project.timeline.sorted_clips()]
    ok(app, window, "delete_clips", {"clip_ids": [ids[0]]})
    assert controller.project.timeline.sorted_clips()[0].timeline_start_us == 0
    ok(app, window, "undo", {"steps": 1})
    assert len(controller.project.timeline.clips) == len(ids)
    ok(app, window, "redo")
    assert len(controller.project.timeline.clips) == len(ids) - 1


def test_effects_titles_transitions_sounds_markers(app, window, rush):
    media = _fresh(app, window, rush)
    ok(app, window, "assemble", {"segments": [
        {"media_id": media["rush A.mp4"], "end": 3}, {"media_id": media["rush B.mp4"], "end": 3}]})
    controller = window.controller
    timeline = controller.project.timeline
    catalogue = ok(app, window, "list_effects")
    assert {"punch_in", "secousse"} <= {e["id"] for e in catalogue["effets"]}
    assert "crossfade" in [t["id"] for t in catalogue["transitions"]] and catalogue["styles_de_titre"]
    assert "hormozi" in {s["id"] for s in catalogue["styles_de_sous_titres"]}
    ok(app, window, "apply_effect", {"effect": "punch_in", "time": 1.0, "with_sound": False})
    assert any("punch_in" in c.applied_recipes or c.property_keyframes for c in timeline.clips)
    data = ok(app, window, "add_title", {"text": "Jour 1", "start": 0.2, "duration": 2,
                                         "preset": "builtin-social-yellow", "size": 120,
                                         "animation_in": "pop", "animation_out": "fade_out"})
    title = timeline.title_clips[0]
    assert title.id == data["title_id"] and title.text == "Jour 1"
    assert title.style.font_size_px == 120
    ok(app, window, "edit_title", {"title_id": title.id, "text": "Jour 2", "duration": 1.5})
    assert timeline.title_clips[0].text == "Jour 2"
    assert abs(timeline.title_clips[0].duration_us - 1_500_000) <= 40_000
    ok(app, window, "add_transition", {"time": 3.0, "kind": "crossfade", "duration": 0.4})
    assert controller.project.timeline.transitions
    assert not call(app, window, "add_transition", {"time": 3.0, "kind": "teleport"})["ok"]
    sounds = ok(app, window, "search_sounds", {"query": "whoosh", "limit": 1})["sons"]
    placed = ok(app, window, "add_sound", {"sound_id": sounds[0]["id"], "time": 2.5,
                                           "volume_db": -4})
    clip = controller._clip(placed["clips"][0]["clip_id"])
    assert abs(clip.timeline_start_us - 2_500_000) <= 40_000 and clip.volume_db == -4
    ok(app, window, "add_marker", {"markers": [{"time": 1, "name": "Rire"},
                                               {"time": 4, "name": "Chute"}]})
    assert [m.name for m in controller.project.markers] == ["Rire", "Chute"]
    ok(app, window, "delete_title", {"title_id": title.id})
    assert not controller.project.timeline.title_clips


def test_music_is_fitted_to_the_edit(app, window, rush, tmp_path):
    media = _fresh(app, window, rush)
    ok(app, window, "assemble", {"segments": [{"media_id": media["rush B.mp4"], "end": 3}]})
    music = tmp_path / "musique.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=f=220:d=10", str(music)],
                   check=True)
    data = ok(app, window, "add_music", {"path": str(music), "duck": False})
    clip = window.controller._clip(data["clips"][0]["clip_id"])
    timeline = window.controller.project.timeline
    assert not timeline.is_video_track(clip.track) and clip.volume_db == -14
    assert abs(clip.timeline_end_us - 3_000_000) <= 50_000


def test_commands_selection_seek_and_blocked_commands(app, window, rush):
    media = _fresh(app, window, rush)
    data = ok(app, window, "assemble", {"segments": [{"media_id": media["rush A.mp4"], "end": 3}]})
    clip_id = data["clips"][0]["clip_id"]
    ok(app, window, "select", {"clip_ids": [clip_id]})
    assert window.timeline_panel.selected_clip_ids == [clip_id]
    ok(app, window, "seek", {"time": 1.2})
    assert abs(window.playback.timeline_position_us - 1_200_000) <= 40_000
    assert not call(app, window, "run_command", {"command_id": "file.open"})["ok"]
    assert not call(app, window, "run_command", {"command_id": "pas.une.commande"})["ok"]
    ran = []
    window.commands.commandRun.connect(ran.append)
    try:
        ok(app, window, "run_command", {"command_id": "view.zoom_fit"})
        assert _wait(app, lambda: ran)
    finally:
        window.commands.commandRun.disconnect(ran.append)
    assert ran == ["view.zoom_fit"]


def test_save_asks_before_overwriting_and_export_opens_the_window(app, window, rush, tmp_path):
    from PySide6.QtWidgets import QMessageBox

    media = _fresh(app, window, rush)
    ok(app, window, "assemble", {"segments": [{"media_id": media["rush A.mp4"], "end": 2}]})
    saved = ok(app, window, "save_project", {"path": str(tmp_path / "vlog")})
    assert saved["fichier"].endswith("vlog.cuvio.json") and Path(saved["fichier"]).is_file()
    ok(app, window, "save_project")                                  # même fichier : sans question
    other = tmp_path / "autre.cuvio.json"
    other.write_text("{}")
    with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
        refused = call(app, window, "save_project", {"path": str(other)})
    assert not refused["ok"] and other.read_text() == "{}"
    data = ok(app, window, "export_video", {"path": str(tmp_path / "vlog.mp4"),
                                            "preset": "vertical", "direct": False})
    dialog = window.claude_link.tools.editor._export_dialog
    assert dialog.isVisible() and dialog.preset_combo.currentData() == "vertical"
    assert data["fichier"].endswith("vlog.mp4")
    dialog.close()
    assert not window.export_queue.busy                                # rien sans l'utilisateur


# -- analyse des rushs ------------------------------------------------------------------


def _fake_cues(project, **_kwargs):
    from cuvio.core.models.subtitle import SubtitleCue, SubtitleWord

    return [SubtitleCue(200_000, 1_800_000, "Salut euh tout le monde", words=[
        SubtitleWord("Salut", 200_000, 600_000), SubtitleWord("euh", 700_000, 900_000),
        SubtitleWord("tout", 1_800_000 - 700_000, 1_800_000 - 500_000),
        SubtitleWord("le monde", 1_800_000 - 400_000, 1_800_000)]),
        SubtitleCue(3_200_000, 4_400_000, "On y va")]


def test_rush_analysis_job_report_and_cache(app, window, rush):
    from cuvio.services.transcription_service import TranscriptionService

    media = _fresh(app, window, rush)
    with mock.patch.object(TranscriptionService, "transcribe_project", side_effect=_fake_cues) as fake:
        job = ok(app, window, "analyze_rushes", {"media_ids": [media["rush A.mp4"]]})
        assert job["etat"] == "en_cours" and job["job_id"]
        done = ok(app, window, "get_job", {"job_id": job["job_id"], "wait": 40}, timeout=60)
        assert done["etat"] == "fini", done
        assert done["resultat"]["rushs"][0]["phrases"] == 2
        report = ok(app, window, "get_rush_analysis", {"media_id": media["rush A.mp4"]})
        assert report["duree"] == pytest.approx(6.0, abs=0.1)
        assert [p["texte"] for p in report["parole"]] == ["Salut euh tout le monde", "On y va"]
        assert report["silences"] == [[1.8, 3.2]]
        seconds = report["par_seconde"]
        assert len(seconds["interet_image"]) == 6 and set(seconds["parle"]) <= {"0", "1"}
        assert len(report["plans"]) >= 1 and report["meilleurs_moments"]
        cut = ok(app, window, "get_rush_analysis", {"media_id": media["rush A.mp4"],
                                                    "start": 3, "end": 6, "words": True})
        assert [p["texte"] for p in cut["parole"]] == ["On y va"]
        # Deuxième fois : le disque répond, Whisper n'est pas relancé.
        calls = fake.call_count
        window.claude_link.tools.editor._reports.clear()
        again = ok(app, window, "analyze_rushes", {"media_ids": [media["rush A.mp4"]]})
        ok(app, window, "get_job", {"job_id": again["job_id"], "wait": 40}, timeout=60)
        assert fake.call_count == calls
    unknown = call(app, window, "get_job", {"job_id": "zzz"})
    assert not unknown["ok"]


def test_media_frames_contact_sheet(app, window, rush):
    from PySide6.QtGui import QImage

    media = _fresh(app, window, rush)
    answer = call(app, window, "get_media_frames", {"media_id": media["rush A.mp4"],
                                                    "count": 6, "width": 160, "columns": 3})
    assert answer["ok"], answer
    text, image = answer["content"]
    picture = QImage.fromData(base64.b64decode(image["data"]))
    assert picture.width() == 480 and picture.height() == 2 * 90
    assert "rush A.mp4" in text["text"]


def test_make_subtitles_job_follows_the_transcription(app, window, rush):
    from cuvio.core.models.subtitle import SubtitleCue

    media = _fresh(app, window, rush)
    ok(app, window, "assemble", {"segments": [{"media_id": media["rush A.mp4"], "end": 4}]})
    transcription = window.transcription_controller

    def fake_start(choice):
        assert choice[0] == "fr"
        QTimerSingle(lambda: transcription.completed.emit([SubtitleCue(0, 1_000_000, "Bonjour")]))

    from PySide6.QtCore import QTimer

    QTimerSingle = lambda fn: QTimer.singleShot(10, fn)  # noqa: E731
    with mock.patch.object(type(transcription), "is_running",
                           new_callable=mock.PropertyMock, side_effect=[False, True]), \
            mock.patch.object(window, "_start_transcription", side_effect=fake_start):
        job = ok(app, window, "make_subtitles", {"language": "fr", "style": "hormozi"})
    done = ok(app, window, "get_job", {"job_id": job["job_id"], "wait": 10})
    assert done["etat"] == "fini" and done["resultat"]["sous_titres"] == 1
    track = window.controller.project.subtitle_track
    assert track.style_id == "hormozi" and track.burn_in
    assert not call(app, window, "make_subtitles", {"style": "inconnu"})["ok"]


# -- connecteur ------------------------------------------------------------------------


def test_connector_asks_cutdeck_for_its_tools(app, window, tmp_path, monkeypatch):
    names = [t["name"] for t in mcp_server.TOOLS]
    assert {"assemble", "analyze_rushes", "cut_ranges", "export_video"} <= set(names)
    assert len(names) == len(set(names))
    writes = {t["name"] for t in mcp_server.TOOLS if not t["annotations"]["readOnlyHint"]}
    assert "assemble" in writes and "get_timeline" not in writes
    # Sans Cuvio : la liste du fichier.
    monkeypatch.setenv("CUVIO_BRIDGE_FILE", str(tmp_path / "absent.json"))
    assert mcp_server.current_tools()[0] is mcp_server.TOOLS
    # Avec Cuvio : sa liste à lui (une version plus récente apporte ses outils).
    link = window.claude_link
    link.bridge._path = tmp_path / "bridge.json"
    assert link.set_enabled(True, quiet=True)
    monkeypatch.setenv("CUVIO_BRIDGE_FILE", str(tmp_path / "bridge.json"))
    extra = {"name": "outil_futur", "description": "x", "inputSchema": {"type": "object"}}
    with mock.patch.object(mcp_server, "TOOLS", mcp_server.TOOLS + [extra]):
        out = []
        thread = threading.Thread(target=lambda: out.append(mcp_server.current_tools()))
        thread.start()
        assert _wait(app, lambda: out)
    assert "outil_futur" in [t["name"] for t in out[0][0]]
    # Un outil inconnu du fichier passe quand même à Cuvio (qui répond).
    result = []
    thread = threading.Thread(target=lambda: result.append(mcp_server.run_tool("list_effects", {})))
    thread.start()
    assert _wait(app, lambda: result)
    assert not result[0]["isError"]
    link.set_enabled(False, quiet=True)


def test_connector_announces_new_tools(tmp_path, monkeypatch):
    import io

    lists = [[{"name": "a"}], [{"name": "a"}, {"name": "b"}]]
    state = {"n": 0}

    def fake():
        state["n"] += 1
        return (lists[0] if state["n"] == 1 else lists[1]), "x"

    monkeypatch.setattr(mcp_server, "current_tools", fake)

    class Slow(io.BytesIO):
        def __iter__(self):
            yield json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode() + b"\n"
            time.sleep(0.35)

    out = io.BytesIO()
    mcp_server.serve(Slow(), out, poll_s=0.05)
    lines = [json.loads(line) for line in out.getvalue().splitlines()]
    assert lines[0]["id"] == 1
    assert any(line.get("method") == "notifications/tools/list_changed" for line in lines[1:])


def test_older_installed_connector_hands_over_to_the_fresh_copy(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    fresh = tmp_path / "Cuvio" / "Claude" / "mcp_server.py"
    fresh.parent.mkdir(parents=True)
    old = tmp_path / "extension" / "mcp_server.py"
    old.parent.mkdir()
    old.write_text(Path(mcp_server.__file__).read_text(encoding="utf-8").replace(
        f'SERVER_VERSION = "{mcp_server.SERVER_VERSION}"', 'SERVER_VERSION = "0.18.0"'), encoding="utf-8")
    fresh.write_text(Path(mcp_server.__file__).read_text(encoding="utf-8").replace(
        f'SERVER_VERSION = "{mcp_server.SERVER_VERSION}"', 'SERVER_VERSION = "9.0.0"'), encoding="utf-8")
    assert mcp_server.newer_copy(old) == fresh
    assert mcp_server.newer_copy(fresh) is None
    fresh.write_text('SERVER_VERSION = "0.17.0"\n')
    assert mcp_server.newer_copy(old) is None
    # Le vrai processus : l'ancien fichier lance la copie récente, qui répond.
    fresh.write_text(Path(mcp_server.__file__).read_text(encoding="utf-8").replace(
        f'SERVER_VERSION = "{mcp_server.SERVER_VERSION}"', 'SERVER_VERSION = "9.0.0"'), encoding="utf-8")
    env = {**os.environ, "LOCALAPPDATA": str(tmp_path),
           "CUVIO_BRIDGE_FILE": str(tmp_path / "absent.json")}
    done = subprocess.run([sys.executable, "-I", str(old)], env=env, capture_output=True,
                          input=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                            "params": {}}).encode() + b"\n", timeout=30)
    reply = json.loads(done.stdout.splitlines()[0])
    assert reply["result"]["serverInfo"]["version"] == "9.0.0"


def test_enabling_claude_refreshes_the_connector_copy(app, window, tmp_path, monkeypatch):
    from cuvio.claude_connector import install

    monkeypatch.setattr(install, "connector_folder", lambda: tmp_path / "Claude")
    link = window.claude_link
    link.bridge._path = tmp_path / "bridge.json"
    link.set_enabled(True, quiet=True)
    copy = tmp_path / "Claude" / "mcp_server.py"
    assert copy.read_bytes() == Path(mcp_server.__file__).read_bytes()
    link.set_enabled(False, quiet=True)
