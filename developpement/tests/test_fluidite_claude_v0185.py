"""V0.18.5 : Cuvio ne gèle plus pendant que Claude travaille. Diagnostic de
Clément : 288 gels de 400-580 ms ; causes : « le fichier existe-t-il ? » sur un
disque D: en veille, ouverture du journal à chaque ligne, rafraîchissement
complet après chaque petite opération de Claude. Plus : un export qui attend
le réveil du disque au lieu d'échouer (« Médias introuvables »)."""
import json
import os
import subprocess
import tempfile
import time
from pathlib import Path

import pytest


def test_slow_file_checks_are_remembered_fast_ones_are_not(tmp_path, monkeypatch):
    from cuvio.core.models import media as media_module

    path = tmp_path / "rush.mp4"
    path.write_bytes(b"x")
    asset = media_module.MediaAsset(id="m", filename="rush.mp4", source_path=str(path),
                                    duration_us=1, width=2, height=2, fps_numerator=25)
    assert asset.is_online
    path.unlink()
    assert not asset.is_online                 # disque rapide : jamais gardé
    path.write_bytes(b"x")
    monkeypatch.setattr(media_module, "_SLOW_STAT_S", -1.0)   # tout est « lent »
    assert asset.is_online
    path.unlink()
    assert asset.is_online                     # réponse lente gardée quelques secondes
    media_module.forget_online_cache()
    assert not asset.is_online


def test_export_does_not_wait_for_a_file_really_gone(tmp_path):
    from cuvio.core.models import Project, TimelineClip
    from cuvio.core.models.media import MediaAsset
    from cuvio.engines.export_engine import _missing_media

    project = Project()
    project.media["m"] = MediaAsset(id="m", filename="parti.mp4",
                                    source_path=str(tmp_path / "parti.mp4"), duration_us=1,
                                    width=2, height=2, fps_numerator=25)
    project.timeline.clips.append(TimelineClip(id="c", media_id="m", timeline_start_us=0,
                                               source_in_us=0, source_out_us=1_000_000))
    started = time.monotonic()
    missing = _missing_media(project, {"m"})
    assert [a.filename for a in missing] == ["parti.mp4"]
    assert time.monotonic() - started < 2.0


def test_diagnostic_journal_stays_open_but_readable(tmp_path):
    from cuvio.services.diagnostic_service import DiagnosticService

    service = DiagnosticService(tmp_path / "journal.log")
    service.write("un", valeur=1)
    service.write("deux", valeur=2)
    lines = [json.loads(line) for line in service.path.read_text(encoding="utf-8").splitlines()]
    assert [line["event"] for line in lines] == ["un", "deux"]
    assert service._handle is not None and not service._handle.closed
    # Journal retiré (ménage) : il est recréé.
    service._close_handle()
    service.path.unlink()
    service._sequence = 63
    service.write("trois")
    assert "trois" in service.path.read_text(encoding="utf-8")
    # Rotation : le fichier plein part en « -precedent ».
    service.MAX_BYTES = 10
    service._sequence = 127
    service.write("quatre")
    assert (tmp_path / "journal-precedent.log").is_file()
    assert "quatre" in service.path.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def window(app):
    os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="cdclaude185-")
    os.environ["CUVIO_NO_TOUR"] = "1"
    from cuvio.ui.main_window import MainWindow

    MainWindow._offer_recovery = lambda self: None
    win = MainWindow()
    win.show()
    app.processEvents()
    yield win
    win.claude_link.shutdown()
    win.hide()
    win.deleteLater()


def _call(app, window, method, params):
    answers = []
    window.claude_link.tools(method, params, answers.append)
    end = time.time() + 60
    while not answers and time.time() < end:
        app.processEvents()
        time.sleep(0.01)
    assert answers and answers[0]["ok"], answers
    return answers[0]["data"]


def test_claude_tool_refreshes_cutdeck_once(app, window, tmp_path):
    source = tmp_path / "a.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc=s=320x180:d=6:r=25", "-f", "lavfi", "-i", "sine=d=6",
                    "-shortest", "-pix_fmt", "yuv420p", str(source)], check=True)
    window.controller.new_project()
    media = _call(app, window, "import_media", {"paths": [str(source)]})["medias"][0]["id"]
    data = _call(app, window, "assemble", {"segments": [
        {"media_id": media, "start": 0, "end": 2}, {"media_id": media, "start": 2, "end": 4},
        {"media_id": media, "start": 4, "end": 6}]})
    ids = [c["clip_id"] for c in data["clips"]]
    refreshes = []
    window.controller.timelineChanged.connect(refreshes.append)
    try:
        result = _call(app, window, "edit_clips", {"changes": [
            {"clip_id": ids[0], "volume_db": -3, "scale_percent": 110, "fade_in": 0.3},
            {"clip_id": ids[1], "volume_db": -6, "rotation": 2, "source_in": 2.5},
            {"clip_id": ids[2], "speed_percent": 200, "opacity_percent": 90}]})
    finally:
        window.controller.timelineChanged.disconnect(refreshes.append)
    assert len(refreshes) == 1, len(refreshes)
    assert result["annuler"].startswith("Claude : ")
    clips = {c.id: c for c in window.controller.project.timeline.clips}
    assert clips[ids[0]].volume_db == pytest.approx(-3)
    assert clips[ids[2]].speed_percent == pytest.approx(200)
    # Un seul Ctrl+Z défait tout, et l'outil n'a pas laissé sa version « muette ».
    _call(app, window, "undo", {})
    assert window.controller.project.timeline.clips[0].volume_db == pytest.approx(0)
    assert "_timeline_mutated" not in vars(window.controller)
