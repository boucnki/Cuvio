"""V0.20 : transitions — 77 transitions FFmpeg qui marchent entre deux plans
entiers (images figées s'il en manque), même rendu dans l'aperçu et l'export."""

import os
import subprocess
import tempfile
import time
from pathlib import Path

import numpy as np
import pytest

from cuvio.core.models.transition import TRANSITION_KINDS, transition_label
from cuvio.core.transition_library import library_families, library_items
from cuvio.core.xfade_catalog import XFADE_CATALOG, combine_filters

ROOT = Path(__file__).resolve().parents[2]


def test_catalog_is_complete_and_browsable():
    items = library_items()
    assert len(items) >= 75
    assert len(XFADE_CATALOG) >= 72
    kinds = {item.kind for item in items}
    assert kinds <= TRANSITION_KINDS
    for kind in ("crossfade", "push", "slide_left", "cinema_shutter", "xf_heart", "xf_flash",
                 "xf_zoom_through", "xf_glitch", "xf_circle_open", "xf_wipe_left"):
        assert kind in kinds
    families = library_families(items)
    assert sum(len(f.items) for f in families) == len(items)
    assert all(f.label != "Autres" for f in families)
    labels = [transition_label(k) for k in kinds]
    assert len(set(labels)) == len(labels)              # pas deux fois le même nom
    for item in items:                                 # une vignette animée chacune
        assert (ROOT / "resources" / "transition_previews" / f"{item.kind}.jpg").is_file(), item.kind


@pytest.mark.parametrize("kind", sorted(XFADE_CATALOG))
def test_every_transition_graph_runs_and_goes_from_a_to_b(kind):
    lines = ["[0]fps=10/1,format=rgba[sa]", "[1]fps=10/1,format=rgba[sb]"]
    lines += combine_filters(kind, "sa", "sb", "t", width=64, height=36, fps="10/1",
                             duration_s=1.0, prefix="p")
    done = subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
         "testsrc2=s=64x36:r=10:d=1,colorchannelmixer=rr=1:gg=0.2:bb=0.1:rb=0.6",
         "-f", "lavfi", "-i",
         "testsrc2=s=64x36:r=10:d=1,colorchannelmixer=rr=0.1:gg=0.2:bb=1:br=0.6",
         "-filter_complex",
         ";".join(lines), "-map", "[t]", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        capture_output=True, check=True)
    frames = np.frombuffer(done.stdout, np.uint8).reshape(-1, 36, 64, 3).astype(float)
    assert 9 <= len(frames) <= 11
    first, last = frames[0], frames[-1]
    assert first[..., 0].mean() > first[..., 2].mean() or kind in ("xf_circle_crop",
                                                                   "xf_rect_crop")
    assert last[..., 2].mean() > last[..., 0].mean() or kind in ("xf_circle_crop",
                                                                 "xf_rect_crop")


# -- sur la timeline -------------------------------------------------------------------------


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def window(app):
    os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="cd0200-")
    os.environ["CUVIO_NO_TOUR"] = "1"
    from PySide6.QtWidgets import QMessageBox

    from cuvio.ui.main_window import MainWindow

    MainWindow._offer_recovery = lambda self: None
    QMessageBox.critical = staticmethod(lambda *args, **kwargs: None)
    win = MainWindow()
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
def two_shots(tmp_path_factory):
    folder = tmp_path_factory.mktemp("plans")
    for name, color in (("A.mp4", "red"), ("B.mp4", "blue")):
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                        f"color=c={color}:s=320x180:r=25:d=2", "-pix_fmt", "yuv420p",
                        str(folder / name)], check=True)
    return folder


def _two_whole_clips(app, window, two_shots):
    controller = window.controller
    controller.new_project()
    controller.import_media([str(two_shots / "A.mp4"), str(two_shots / "B.mp4")])
    assert _wait(app, lambda: len(controller.project.media) == 2)
    ids = {m.filename: m.id for m in controller.project.media.values()}
    controller.add_media_to_timeline(ids["A.mp4"])
    assert _wait(app, lambda: controller.project.timeline.clips)
    controller.add_media_to_timeline(ids["B.mp4"])
    assert _wait(app, lambda: len(controller.project.timeline.clips) == 2)
    return controller


def test_every_transition_fits_between_two_whole_clips(app, window, two_shots):
    """Avant : « Les clips sont trop courts pour cette transition »."""

    from cuvio.core.transitions import transition_input_specs

    controller = _two_whole_clips(app, window, two_shots)
    for item in library_items():
        tid = controller.add_transition(item.kind, 800_000, 2_000_000)
        assert tid, item.kind
        transition = next(t for t in controller.project.timeline.transitions if t.id == tid)
        assert transition.kind == item.kind and transition.duration_us == 800_000
    # dernier posé : une transition V0.20 au centre, images figées des deux côtés
    controller.add_transition("crossfade", 800_000, 2_000_000)
    specs = {s.role: s for s in transition_input_specs(controller.project)}
    assert specs["outgoing"].pad_after_us == pytest.approx(400_000, abs=50_000)
    assert specs["incoming"].pad_before_us == pytest.approx(400_000, abs=50_000)
    assert controller.history.undo_label.startswith("Transition")


def test_whole_clip_crossfade_is_exported_mixed(app, window, two_shots, tmp_path):
    import dataclasses

    from cuvio.engines import export_presets as ep
    from cuvio.engines.export_engine import ExportEngine

    controller = _two_whole_clips(app, window, two_shots)
    assert controller.add_transition("crossfade", 1_000_000, 2_000_000)
    cpu = {name: name for name in ("libx264", "aac")}
    cpu.update(h264_hw=None, hevc_hw=None)
    settings = ep.build_export_settings(controller.project, ep.ExportChoice(), cpu)
    settings = dataclasses.replace(settings, range_start_us=1_000_000, range_end_us=3_000_000)
    out = tmp_path / "fondu.mp4"
    ExportEngine().export(controller.project, out, settings=settings)
    data = subprocess.run(["ffmpeg", "-v", "error", "-i", str(out), "-vf", "scale=32:18",
                           "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                          capture_output=True, check=True).stdout
    frames = np.frombuffer(data, np.uint8).reshape(-1, 18, 32, 3).astype(float)
    reds = [f[..., 0].mean() for f in frames]
    blues = [f[..., 2].mean() for f in frames]
    middle = len(frames) // 2
    assert reds[2] > 200 and blues[2] < 40                  # A avant la fenêtre
    assert 80 < reds[middle] < 180 and 80 < blues[middle] < 180   # mélange
    assert blues[-2] > 200 and reds[-2] < 40                # B après
    # progression régulière : jamais de saut (une coupe franche ferait > 100)
    assert max(abs(a - b) for a, b in zip(reds, reds[1:])) < 30


def test_claude_lists_transitions_by_family(app, window):
    from cuvio.claude_connector.editing import _transition_list

    listed = _transition_list(TRANSITION_KINDS)
    names = {entry["id"]: entry for entry in listed}
    assert names["xf_heart"]["nom"] == "Cœur" and names["xf_heart"]["famille"] == "Formes"
    assert len(listed) == len(TRANSITION_KINDS)


@pytest.mark.parametrize("kind", sorted(XFADE_CATALOG))
def test_incoming_shot_keeps_its_own_time(kind):
    """À la fin de la transition, on voit B à son instant réel (pas B en retard :
    sinon l'image saute quand la transition se termine)."""

    lines = ["[0]fps=10/1,format=rgba[sa]", "[1]fps=10/1,format=rgba,split[sb][ref]"]
    lines += combine_filters(kind, "sa", "sb", "t", width=96, height=54, fps="10/1",
                             duration_s=1.2, prefix="p")
    lines += ["[t]format=rgb24[tout]", "[ref]format=rgb24[rout]"]
    done = subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=red:s=96x54:r=10:d=1.2",
         "-f", "lavfi", "-i", "testsrc2=s=96x54:r=10:d=1.2", "-filter_complex",
         ";".join(lines), "-map", "[tout]", "-f", "rawvideo", "-pix_fmt", "rgb24",
         "pipe:1", "-map", "[rout]", "-f", "rawvideo", "-pix_fmt", "rgb24",
         str(Path(tempfile.gettempdir()) / f"ref_{kind}.raw"), "-y"],
        capture_output=True, check=True)
    out = np.frombuffer(done.stdout, np.uint8).reshape(-1, 54, 96, 3).astype(float)
    ref = np.frombuffer((Path(tempfile.gettempdir()) / f"ref_{kind}.raw").read_bytes(),
                        np.uint8).reshape(-1, 54, 96, 3).astype(float)
    last = min(len(out), len(ref)) - 1
    assert np.abs(out[last] - ref[last]).mean() < 30, kind
