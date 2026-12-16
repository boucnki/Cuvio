"""V0.20.2 : transitions posées dans un même plan coupé en deux (le test de
Clément) — chaque côté garde ses propres images, avertissement, et la coupe
évidente est trouvée même loin de la tête de lecture."""

import os
import subprocess
import tempfile
import time

import pytest


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def window(app):
    os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="cd0202-")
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
def rush(tmp_path_factory):
    path = tmp_path_factory.mktemp("rush") / "plan.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc2=s=320x180:r=25:d=6", "-pix_fmt", "yuv420p", str(path)], check=True)
    return path


def _split_shot(app, window, rush):
    controller = window.controller
    controller.new_project()
    controller.import_media([str(rush)])
    assert _wait(app, lambda: controller.project.media)
    controller.add_media_to_timeline(next(iter(controller.project.media)))
    assert _wait(app, lambda: controller.project.timeline.clips)
    clip = controller.project.timeline.clips[0]
    controller.split_at(3_000_000, [clip.id])
    app.processEvents()
    assert len(controller.project.timeline.clips) == 2
    return controller


def test_split_shot_is_a_through_edit_and_sides_keep_their_own_frames(app, window, rush):
    from cuvio.core.transitions import (blends_identical_sides, is_through_edit,
                                          transition_input_specs)

    controller = _split_shot(app, window, rush)
    left, right = sorted(controller.project.timeline.clips, key=lambda c: c.timeline_start_us)
    assert is_through_edit(controller.project, left, right)
    messages = []
    controller.statusMessage.connect(messages.append)
    tid = controller.add_transition("xf_wipe_right", 800_000, 3_000_000)
    assert tid
    transition = controller.project.timeline.transitions[0]
    assert blends_identical_sides(controller.project, transition)
    assert controller.transition_warning(tid)
    assert any("même plan" in m for m in messages)
    specs = {s.role: s for s in transition_input_specs(controller.project)}
    # A ne lit pas au-delà de sa coupe, B ne lit pas avant : images figées
    assert specs["outgoing"].source_start_us + specs["outgoing"].source_duration_us <= left.source_out_us + 1
    assert specs["outgoing"].pad_after_us == pytest.approx(400_000, abs=50_000)
    assert specs["incoming"].source_start_us >= right.source_in_us
    assert specs["incoming"].pad_before_us == pytest.approx(400_000, abs=50_000)


def test_motion_transitions_in_a_split_shot_are_not_flagged(app, window, rush):
    controller = _split_shot(app, window, rush)
    tid = controller.add_transition("mv_spin_blur", 800_000, 3_000_000)
    assert tid
    assert controller.transition_warning(tid) == ""


def test_only_cut_is_found_far_from_the_playhead(app, window, rush):
    """Avant : « Placez la tête de lecture sur une coupe » alors qu'il n'y en a qu'une."""

    controller = _split_shot(app, window, rush)
    assert controller.add_transition("xf_circle_open", 800_000, 500_000)
    assert controller.project.timeline.transitions[0].kind == "xf_circle_open"


def test_claude_is_told_about_the_split_shot(app, window, rush):
    _split_shot(app, window, rush)
    answers = []
    window.claude_link.tools("add_transition", {"kind": "xf_dissolve", "time": 3.0},
                             answers.append)
    assert _wait(app, lambda: answers)
    assert answers[0]["ok"], answers[0]
    assert "même plan" in str(answers[0])
