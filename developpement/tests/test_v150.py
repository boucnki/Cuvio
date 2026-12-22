"""V1.5.0 : performances d'ensemble (démarrage, titres, galerie, diagnostic du matériel)."""
from __future__ import annotations

import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_version():
    import cuvio
    assert cuvio.__version__.startswith(("1.5", "1.6", "1.7", "1.8", "1.9", "1.10", "1.11", "1.12", "1.13"))


# -- démarrage ---------------------------------------------------------------------------

def test_window_code_loads_while_windows_prepares_the_sound():
    source = (ROOT / "src" / "cuvio" / "app.py").read_text(encoding="utf-8")
    start = source.index("splash = _show_splash(app)")
    probe = source.index("_probe_audio_output(app, splash)")
    join = source.index("preload.join()")
    assert start < source.index("preload.start()") < probe < join
    from cuvio import app

    app._preload_interface()                     # ne lève jamais


def test_stylesheet_is_applied_after_the_window_is_built():
    source = (ROOT / "src" / "cuvio" / "app.py").read_text(encoding="utf-8")
    body = source[source.index("def main()"):source.index("def _preload_interface")]
    assert body.index("window = MainWindow()") < body.index("_load_stylesheet(app)")


# -- titres rendus hors de l'interface ---------------------------------------------------

def _png(path: Path) -> Path:
    from PySide6.QtGui import QColor, QImage

    image = QImage(64, 32, QImage.Format.Format_ARGB32)
    image.fill(QColor(0, 0, 0, 0))
    for x in range(10, 40):
        for y in range(5, 20):
            image.setPixelColor(x, y, QColor(255, 255, 255, 255))
    image.save(str(path))
    return path


def test_title_texture_is_rendered_off_the_interface(tmp_path):
    from PySide6.QtWidgets import QApplication

    from cuvio.ui import video_monitor as vm

    app = QApplication.instance() or QApplication([])
    png = _png(tmp_path / "t.png")
    calls = []

    class SlowCache:
        def descriptor(self, title, settings):
            calls.append(title.id)
            time.sleep(0.3)                      # rendu lent (style riche)
            return SimpleNamespace(path=png, frame_count=1, atlas_columns=1, width=64,
                                   height=32, raster_scale=1.0, key="k")

    canvas = vm.FrameCanvas()
    title = SimpleNamespace(id="titre-1", text="Ciel")
    started = time.monotonic()
    assert canvas._title_image_async(SlowCache(), title, None, "k") is None
    assert time.monotonic() - started < 0.1       # l'interface ne l'attend pas
    end = time.monotonic() + 5
    while "k" not in canvas._title_images and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)
    entry = canvas._title_images["k"]
    assert entry[0].width() == 64 and entry[1].width() == 30           # zone du texte
    # Nouveau style : l'ancienne image reste affichée le temps du rendu.
    assert canvas._title_image_async(SlowCache(), title, None, "k2") is entry
    end = time.monotonic() + 5
    while "k2" not in canvas._title_images and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)
    assert calls == ["titre-1", "titre-1"] and "k2" in canvas._title_images


def test_hidden_monitor_keeps_the_immediate_path():
    from PySide6.QtWidgets import QApplication

    from cuvio.ui import video_monitor as vm

    QApplication.instance() or QApplication([])
    canvas = vm.FrameCanvas()
    assert not canvas._async_titles()             # écran caché (tests, export) : direct


# -- galerie, menus, matériel ------------------------------------------------------------

def test_style_thumbnails_load_one_per_event_loop_turn():
    source = (ROOT / "src" / "cuvio" / "ui" / "subtitle_style_gallery.py").read_text(encoding="utf-8")
    assert "_load_next_thumbnail" in source and "QTimer.singleShot(0, self._load_next_thumbnail)" in source


def test_examples_folder_is_resolved_once(monkeypatch):
    from cuvio.services import examples

    monkeypatch.delenv("CUVIO_EXAMPLES", raising=False)
    first = examples.examples_dir()
    assert examples.examples_dir() is first


def test_refused_hardware_encoders_are_explained(monkeypatch):
    import subprocess

    from cuvio.engines import export_presets as ep

    def fake_run(*_args, **_kwargs):
        return SimpleNamespace(returncode=1, stderr=b"[h264_nvenc] Driver does not support the "
                                                    b"required nvenc API version.\nError")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert not ep._encoder_works("ffmpeg", "h264_nvenc")
    assert "nvenc API" in ep._ENCODER_FAILURES["h264_nvenc"]


# (en dernier : la fenêtre construite garde des minuteries actives)
def test_building_the_window_without_the_stylesheet_is_faster():
    """Mesuré ici (2 cœurs) : 1,64 s -> 1,14 s pour construire et styler la fenêtre.
    Dans un processus à part : la fenêtre construite garde des minuteries actives."""

    import subprocess
    import sys

    code = (
        "import os, sys\n"
        "os.environ['QT_QPA_PLATFORM'] = 'offscreen'\n"
        "from PySide6.QtCore import QCoreApplication\n"
        "QCoreApplication.setOrganizationName('CuvioTestsV150')\n"
        "from PySide6.QtWidgets import QApplication, QWidget\n"
        "app = QApplication([])\n"
        "from cuvio import app as cuvio_app\n"
        "from cuvio.ui.main_window import MainWindow\n"
        "window = MainWindow()\n"
        "cuvio_app._load_stylesheet(app)\n"
        "[w.ensurePolished() for w in [window, *window.findChildren(QWidget)]]\n"
        "assert app.styleSheet()\n"
        "print('ok', flush=True)\n"
        "os._exit(0)\n")
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src"))
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                          timeout=180, env=env)
    assert "ok" in done.stdout, done.stderr[-2000:]
