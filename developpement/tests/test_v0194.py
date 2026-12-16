"""V0.19.4 : le montage multicam automatique ne garde que la partie sonore
(intro vide et silence de fin retirés)."""

import os
import subprocess
import tempfile
import time
import wave

import numpy as np
import pytest

from cuvio.services import multicam_auto as auto
from cuvio.services.multicam_auto import LEVEL_RATE, AutoAnalysis

RATE = 8000


def _levels(seconds, loud_from, loud_to):
    values = np.full(int(seconds * LEVEL_RATE), -90.0, np.float32)
    values[int(loud_from * LEVEL_RATE): int(loud_to * LEVEL_RATE)] = -18.0
    return values


def test_sound_window_finds_the_sound_with_a_little_air():
    window = auto.sound_window(_levels(60, 19, 45), 60.0)
    assert window is not None
    assert 17.5 <= window[0] <= 18.5          # ~1 s avant le son
    assert 46.5 <= window[1] <= 48.0          # ~2 s après


def test_sound_window_ignores_short_clicks_and_full_length_sound():
    values = _levels(60, 0, 60)
    assert auto.sound_window(values, 60.0) is None          # tout est sonore
    clicks = _levels(60, 30, 30.2)                           # un claquement isolé
    clicks[int(5 * LEVEL_RATE)] = -10.0
    assert auto.sound_window(clicks, 60.0) is None
    assert auto.sound_window(_levels(60, 2, 58), 60.0) is None   # gain trop petit


def _analysis(window):
    angles = [{"media_id": f"m{i}", "name": f"c{i}.mov", "start_us": 0,
               "duration_us": 60_000_000, "video": True, "label": f"Angle {i + 1}"}
              for i in range(3)]
    result = AutoAnalysis(end_s=60.0, angles=angles)
    result.beats = [k * 0.5 for k in range(120)]
    result.downbeats = [k % 4 == 0 for k in range(120)]
    result.energy = [0.5] * 120
    result.bpm = 120.0
    result.window = window
    return result


def test_plan_stays_inside_the_sound_window():
    analysis = _analysis((18.0, 47.0))
    planned = auto.plan(analysis, rhythm="normal", mode="musique")
    assert planned.window == (18.0, 47.0)
    assert planned.segments[0][0] == 18_000_000
    assert planned.segments[-1][1] == 47_000_000
    covered = sum(b - a for a, b, _i in planned.segments)
    assert covered == 29_000_000
    # trim=False : toute la séquence, comme avant
    full = auto.plan(analysis, rhythm="normal", mode="musique", trim=False)
    assert full.window is None and full.segments[0][0] == 0
    assert full.segments[-1][1] == 60_000_000
    # pas de partie sonore : tout
    assert auto.plan(_analysis(None), rhythm="dynamique", mode="musique").window is None
    # même chose pour le montage « parole » / régulier
    speech = auto.plan(analysis, rhythm="normal", mode="parole")
    assert speech.segments[0][0] == 18_000_000 and speech.segments[-1][1] == 47_000_000


# -- séquence -------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def window(app):
    os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="cd0194-")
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
def silent_ends(tmp_path_factory):
    """Deux caméras de 30 s : 8 s de silence, 12 s de bruit rythmé, 10 s de silence."""

    folder = tmp_path_factory.mktemp("silence")
    rng = np.random.default_rng(5)
    n = 30 * RATE
    signal = np.zeros(n, np.float32)
    middle = slice(8 * RATE, 20 * RATE)
    beat = (np.arange(12 * RATE) // (RATE // 4)) % 2
    signal[middle] = rng.standard_normal(12 * RATE).astype(np.float32) * 0.3 * (0.4 + beat)
    for k, color in enumerate(["red", "blue"]):
        path = folder / f"s{k}.wav"
        data = (np.clip(signal * (1.0 - 0.2 * k), -1, 1) * 32767).astype("<i2")
        with wave.open(str(path), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(RATE)
            handle.writeframes(data.tobytes())
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                        f"color=c={color}:s=160x90:d=30:r=25", "-i", str(path), "-shortest",
                        "-pix_fmt", "yuv420p", "-c:a", "aac", str(folder / f"cam{k + 1}.mp4")],
                       check=True)
    return folder


def test_auto_montage_trims_the_silence_and_undoes_in_one_step(app, window, silent_ends):
    from cuvio.core.models.timeline import AUDIO_TRACK_FIRST
    from cuvio.services import multicam_edit
    from cuvio.services.multicam import synchronize

    controller = window.controller
    controller.new_project()
    controller.import_media([str(silent_ends / "cam1.mp4"), str(silent_ends / "cam2.mp4")])
    assert _wait(app, lambda: len(controller.project.media) == 2)
    medias = list(controller.project.media.values())
    result = synchronize(medias, ffmpeg="ffmpeg")
    assert controller.create_multicam_sequence(result.normalized(), audio_ids=[medias[0].id],
                                               main_audio_id=medias[0].id)
    timeline = controller.project.timeline
    full = max(c.timeline_end_us for c in timeline.clips)
    assert full > 29_000_000
    window._multicam_auto_rushes = lambda item: type("R", (), {
        "fps": 4.0, "interest": [0.5] * 130, "segments": [(0.0, 31.0)], "faces": [],
        "motion": [0.3] * 130})()
    try:
        window._run_multicam_auto("normal", "musique", 0, -1)
        assert _wait(app, lambda: controller.history.undo_label == "Montage multicam automatique"
                     and getattr(window, "_multicam_auto_worker", None) is None)
    finally:
        window._multicam_auto_rushes = None
    timeline = controller.project.timeline
    plans = sorted((c for c in timeline.clips if c.track == 0), key=lambda c: c.timeline_start_us)
    end = max(c.timeline_end_us for c in timeline.clips)
    assert plans[0].timeline_start_us == 0
    assert 10_000_000 < end < 18_000_000                    # ~12 s de son + un peu d'air
    audio = [c for c in timeline.clips if c.track == AUDIO_TRACK_FIRST]
    assert len(audio) == 1 and audio[0].timeline_start_us == 0
    assert abs(audio[0].timeline_end_us - plans[-1].timeline_end_us) < 100_000
    # le son et l'image restent calés : même instant de la caméra 1 à l'image et au son
    own = [c for c in plans if c.media_id == audio[0].media_id]
    assert own
    for plan in own:
        assert abs((plan.source_in_us - plan.timeline_start_us)
                   - (audio[0].source_in_us - audio[0].timeline_start_us)) < 40_000
    assert audio[0].source_in_us > 5_000_000                # on a sauté l'intro vide
    # une seule étape d'annulation : tout revient
    controller.undo()
    after = controller.project.timeline
    assert max(c.timeline_end_us for c in after.clips) == full


def test_speech_plan_keeps_its_window_in_the_result():
    planned = auto.plan(_analysis((10.0, 40.0)), rhythm="posé", mode="parole")
    assert planned.window == (10.0, 40.0)
