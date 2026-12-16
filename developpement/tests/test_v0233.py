"""V0.23.3 : un plan plus petit que la séquence Premiere (1080×1920 dans 2160×3840)
arrive à la taille du cadre, comme dans Premiere, et non à moitié."""

import os
import subprocess
import tempfile
import time

import pytest

from cuvio.services import interchange


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def window(app):
    os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="cd0233-")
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


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    folder = tmp_path_factory.mktemp("rushs233")
    for name, size in (("vertical_petit.mp4", "540x960"), ("vertical_grand.mp4", "1080x1920")):
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                        f"testsrc2=s={size}:r=25:d=3", "-pix_fmt", "yuv420p",
                        "-preset", "ultrafast", str(folder / name)], check=True)
    return folder


def _import(window, items, width=1080, height=1920):
    imported = interchange.ImportedTimeline(name="Vertical", width=width, height=height,
                                            fps=(30, 1), source_app="premiere")
    imported.clips = items
    original = interchange.read_timeline
    interchange.read_timeline = lambda *_a, **_k: imported
    try:
        result = window.controller.import_interchange("projet.xml")
    finally:
        interchange.read_timeline = original
    assert result
    return sorted(window.controller.project.timeline.clips, key=lambda c: c.timeline_start_us)


def _item(path, start, scale=None):
    return interchange.ImportedClip(path=str(path), kind="video", track=1, start_us=start,
                                    end_us=start + 1_000_000, in_us=0, out_us=1_000_000,
                                    scale=scale)


def test_smaller_clips_fill_the_premiere_frame(app, window, media):
    window.controller.new_project()
    small = media / "vertical_petit.mp4"
    big = media / "vertical_grand.mp4"
    clips = _import(window, [_item(small, 0), _item(small, 1_000_000, 100.0),
                             _item(small, 2_000_000, 150.0), _item(big, 3_000_000),
                             _item(big, 4_000_000, 50.0)])
    assert [round(c.scale_percent, 1) for c in clips] == [100.0, 100.0, 75.0, 100.0, 50.0]


def test_xml_roundtrip_keeps_the_frame_size(app, window, media, tmp_path):
    window.controller.new_project()
    clips = _import(window, [_item(media / "vertical_petit.mp4", 0)], 2160, 3840)
    assert clips[0].scale_percent == pytest.approx(100.0)
    path = tmp_path / "aller.xml"
    assert window.controller.export_interchange(str(path), "premiere")
    text = path.read_text(encoding="utf-8")
    assert "<value>400" in text                      # 540 px → 2160 px dans Premiere
    window.controller.new_project()
    assert window.controller.import_interchange(str(path))
    back = window.controller.project.timeline.clips[0]
    assert back.scale_percent == pytest.approx(100.0, abs=0.5)
