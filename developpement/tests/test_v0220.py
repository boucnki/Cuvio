"""V0.22 : transitions professionnelles (morph cut, mise au point, zooms, élastiques,
rétro, matières, écran partagé, déformations, révélations, rampe de vitesse) et
son automatique des transitions."""

from cuvio.infrastructure.ffmpeg_tools import filter_complex_file_option
import json
import os
import subprocess
import tempfile
import time
from pathlib import Path

import numpy as np
import pytest

from cuvio.core.xfade_catalog import XFADE_CATALOG, combine_filters
from cuvio.core.xfade_pro import PRO_ENTRIES, PRO_FAMILIES

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def window(app):
    os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="cd0220-")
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


def _render(lines, width, height, a="", b="", fps=10, d=1.0):
    source_a = f"color=c=red:s={width}x{height}:r={fps}:d={d}{a}"
    source_b = f"color=c=blue:s={width}x{height}:r={fps}:d={d}{b}"
    done = subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", source_a,
         "-f", "lavfi", "-i", source_b,
         "-filter_complex", ";".join(lines), "-map", "[t]", "-f", "rawvideo",
         "-pix_fmt", "rgb24", "-"], capture_output=True, check=True)
    return np.frombuffer(done.stdout, np.uint8).reshape(-1, height, width, 3).astype(float)


def test_all_requested_transitions_are_in_the_library():
    from cuvio.core.transition_library import library_families, library_items

    kinds = {item.kind for item in library_items()}
    assert len(kinds) >= 120
    for kind, *_ in PRO_ENTRIES:
        assert kind in kinds and kind in XFADE_CATALOG
        assert (ROOT / "resources" / "transition_previews" / f"{kind}.jpg").is_file()
    families = {f.category for f in library_families()}
    assert set(PRO_FAMILIES) <= families
    assert all(f.label != "Autres" for f in library_families())
    labels = {XFADE_CATALOG[k].label for k, *_ in PRO_ENTRIES}
    for wanted in ("Morph cut (raccord invisible)", "Mise au point", "Zoom arrière",
                   "Zoom dans un détail", "Rampe de vitesse", "VHS", "Datamosh", "Encre",
                   "Fumée", "Coup de pinceau", "Papier déchiré", "Écran partagé",
                   "Tuiles qui se retournent", "Kaléidoscope", "Miroir", "Objectif déformant",
                   "Goutte d'eau", "Passage derrière le sujet", "Révélation par un texte",
                   "Révélation par un logo", "Séparation RVB", "Saut de pellicule"):
        assert wanted in labels


def test_zoom_point_follows_the_chosen_point():
    """Zoom vers le coin haut gauche : l'image A finit par montrer ce coin."""

    width, height = 160, 90
    a = ",drawbox=x=0:y=0:w=40:h=24:c=white:t=fill"
    results = {}
    for x, y in ((5, 5), (95, 95)):
        lines = ["[0]fps=10/1,format=rgba[sa]", "[1]fps=10/1,format=rgba[sb]"]
        lines += combine_filters("pro_zoom_point", "sa", "sb", "t", width=width, height=height,
                                 fps="10/1", duration_s=1.0, prefix="p",
                                 params={"point_x": x, "point_y": y})
        frames = _render(lines, width, height, a=a)
        results[(x, y)] = frames[4].mean()
    assert results[(5, 5)] > results[(95, 95)] + 40


def test_text_reveal_draws_the_text(app, tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    from cuvio.core.xfade_pro import reveal_mask

    made = reveal_mask(320, 180, text="SALUT")
    assert made is not None
    path, fx, fy = made
    assert path.is_file() and 0 < fx < 1 and 0 < fy < 1
    lines = ["[0]fps=10/1,format=rgba[sa]", "[1]fps=10/1,format=rgba[sb]"]
    lines += combine_filters("pro_text_reveal", "sa", "sb", "t", width=320, height=180,
                             fps="10/1", duration_s=1.0, prefix="p", params={"text": "SALUT"})
    assert any("movie=" in line for line in lines)
    frames = _render(lines, 320, 180)
    early = frames[2]
    blue = (early[..., 2] > 150) & (early[..., 0] < 100)
    assert 0.02 < blue.mean() < 0.6           # B seulement dans les lettres
    assert frames[-1][..., 2].mean() > 200     # puis B partout


def test_text_reveal_falls_back_without_qt(monkeypatch):
    import cuvio.core.xfade_pro as pro

    monkeypatch.setattr(pro, "reveal_mask", lambda *a, **k: None)
    lines = combine_filters("pro_logo_reveal", "sa", "sb", "t", width=64, height=36,
                            fps="10/1", duration_s=1.0, prefix="p")
    assert not any("movie=" in line for line in lines)


def test_properties_dialog_shows_the_settings(app):
    from cuvio.core.models.transition import TimelineTransition
    from cuvio.ui.transition_properties_dialog import TransitionPropertiesDialog

    transition = TimelineTransition(id="t1", kind="pro_zoom_point", outgoing_clip_id="a",
                                    incoming_clip_id="b", duration_us=800_000,
                                    recipe_parameters={"point_x": 20.0, "point_y": 70.0})
    dialog = TransitionPropertiesDialog(transition=transition)
    assert not dialog.pro_point_x.isHidden() and dialog.pro_text.isHidden()
    assert dialog.recipe_parameters == {"point_x": 20.0, "point_y": 70.0}
    dialog.pro_point_x.setValue(33)
    assert dialog.recipe_parameters["point_x"] == 33.0
    text = TimelineTransition(id="t2", kind="pro_text_reveal", outgoing_clip_id="a",
                              incoming_clip_id="b", duration_us=800_000)
    dialog = TransitionPropertiesDialog(transition=text)
    assert not dialog.pro_text.isHidden() and dialog.pro_point_x.isHidden()
    dialog.pro_text.setText("Bonjour")
    assert dialog.recipe_parameters == {"text": "Bonjour"}


def test_sound_is_placed_on_the_cut_and_undone_with_the_transition(app, window, two_shots):
    from cuvio.services.transition_sounds import peak_offset_us, sound_for, sound_path

    controller = _two_whole_clips(app, window, two_shots)
    controller.auto_transition_sound = True
    before = len(controller.project.timeline.clips)
    assert controller.add_transition("mv_whip_left", 800_000, 2_000_000)
    clips = controller.project.timeline.clips
    assert len(clips) == before + 1
    sound = next(c for c in clips if controller.project.media[c.media_id].filename == "whoosh-rapide.ogg")
    assert not controller.project.timeline.is_video_track(sound.track)
    peak = peak_offset_us(str(sound_path("whoosh-rapide.ogg")))
    assert 0 < peak < 380_000
    assert abs(sound.timeline_start_us + peak - 2_000_000) < 60_000
    assert sound.volume_db < 0
    controller.undo()
    assert len(controller.project.timeline.clips) == before
    assert not controller.project.timeline.transitions
    # fondus : silencieux ; réglage coupé : rien
    assert sound_for("crossfade") is None and sound_for("pro_morph_cut") is None
    assert controller.add_transition("crossfade", 800_000, 2_000_000)
    assert len(controller.project.timeline.clips) == before
    controller.auto_transition_sound = False
    assert controller.add_transition("xf_glitch", 800_000, 2_000_000)
    assert len(controller.project.timeline.clips) == before
    controller.auto_transition_sound = True


def test_claude_sets_options_and_can_skip_the_sound(app, window, two_shots):
    controller = _two_whole_clips(app, window, two_shots)
    controller.auto_transition_sound = True
    before = len(controller.project.timeline.clips)
    answers = []
    window.claude_link.tools("add_transition", {"kind": "pro_zoom_point", "time": 2.0,
                                                "point_x": 10, "point_y": 80, "sound": False},
                             answers.append)
    assert _wait(app, lambda: answers)
    assert answers[0]["ok"], answers[0]
    transition = controller.project.timeline.transitions[0]
    assert transition.recipe_parameters == {"point_x": 10, "point_y": 80}
    assert len(controller.project.timeline.clips) == before
    assert controller.auto_transition_sound is True


def test_behind_subject_uses_the_cutout_mask(app, window, two_shots, tmp_path):
    """Plan A détouré : le sujet de A reste devant pendant que B arrive."""

    from cuvio.services.live_preview_service import LivePreviewService
    from cuvio.services.subject_cutout_service import CACHE_VERSION, shared_service

    controller = _two_whole_clips(app, window, two_shots)
    controller.auto_transition_sound = False
    assert controller.add_transition("pro_behind_subject", 800_000, 2_000_000)
    left = min(controller.project.timeline.clips, key=lambda c: c.timeline_start_us)
    service = shared_service()
    key = "abc0220def0220"
    service.cache_root.mkdir(parents=True, exist_ok=True)
    # masque : un carré blanc au centre (le « sujet »)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "color=c=black:s=192x108:r=25:d=3,drawbox=x=72:y=30:w=48:h=48:c=white:t=fill",
                    "-pix_fmt", "gray", "-c:v", "ffv1", str(service.mask_path(key))], check=True)
    service.meta_path(key).write_text(json.dumps({
        "cache_version": CACHE_VERSION, "start_us": 0, "end_us": 3_000_000, "rate": 25,
        "width": 192, "height": 108, "frames": 75, "slots": 75}), encoding="utf-8")
    left.subject_key = key
    preview = LivePreviewService()
    prepared = preview.build_video_command(controller.project, 1_800_000,
                                           hardware_decode=False, end_us=2_300_000,
                                           prepare_package_bridges=False)
    script = " ".join(str(part) for part in prepared.command)
    script_path = prepared.command[prepared.command.index(filter_complex_file_option()) + 1]
    graph = Path(script_path).read_text(encoding="utf-8")
    assert "masque.mkv" in graph, graph[-1500:]
    done = subprocess.run(prepared.command, capture_output=True)
    assert done.returncode == 0, done.stderr[-600:]
    size = prepared.width * prepared.height * 3
    frames = np.frombuffer(done.stdout[: len(done.stdout) // size * size], np.uint8).reshape(
        -1, prepared.height, prepared.width, 3).astype(float)
    assert len(frames) >= 8
    # vers 2,1 s : B est arrivé presque partout, mais le centre est encore A (rouge)
    frame = frames[min(len(frames) - 1, 7)]
    h, w = prepared.height, prepared.width
    center = frame[int(h * 0.45):int(h * 0.55), int(w * 0.47):int(w * 0.53)]
    corner = frame[int(h * 0.05):int(h * 0.2), int(w * 0.02):int(w * 0.15)]
    assert center[..., 0].mean() > center[..., 2].mean(), script[-300:]
    assert corner[..., 2].mean() > corner[..., 0].mean()


def test_new_transitions_follow_through_edits_rules():
    from cuvio.core.transitions import _BLEND_MODES

    assert {"ink", "smoke", "tear", "brush", "tiles"} <= _BLEND_MODES
