"""V0.19.3 : multicam blindé pour 8 caméras — son principal au choix (ou
automatique), calage en chaîne, montage qui suit ce qui se passe dans chaque
caméra, plusieurs plans larges / caméras principales, fluidité."""

import os
import tempfile
import time

import numpy as np
import pytest

from cuvio.services import multicam_auto as auto
from cuvio.services.multicam_auto import VIEW_RATE, AutoAnalysis

RATE = 8000


def _scene(seconds=60, seed=3):
    rng = np.random.default_rng(seed)
    n = seconds * RATE
    blocks = n // 800
    env = np.repeat((rng.random(blocks) > 0.5) * rng.uniform(0.2, 1.0, blocks), 800)
    return (rng.standard_normal(n) * env * 0.3).astype(np.float32)


class _Media:
    def __init__(self, mid, samples, *, video=True):
        self.id = mid
        self.filename = mid
        self.data = samples
        self.duration_us = int(len(samples) / RATE * 1e6)
        self.has_audio = len(samples) > 0
        self.has_video = video
        self.is_image = False


def _decode(media, rate):
    return media.data


# -- son -------------------------------------------------------------------------------------


def test_audio_quality_and_automatic_main_sound():
    from cuvio.services.multicam import AngleSync, audio_quality, best_audio

    scene = _scene(30)
    rng = np.random.default_rng(1)
    clean = scene
    noisy = scene * 0.3 + 0.05 * rng.standard_normal(scene.size).astype(np.float32)
    clipped = np.clip(scene * 8.0, -1, 1)
    assert audio_quality(clean, RATE) > audio_quality(noisy, RATE)
    assert audio_quality(clean, RATE) > audio_quality(clipped, RATE)
    cams = [AngleSync("a", "a", audio_score=20, duration_us=10), AngleSync("b", "b", audio_score=30,
                                                                         duration_us=10)]
    assert best_audio(cams) == "b"                       # le son le plus net des caméras
    mic = AngleSync("m", "m", audio_score=5, has_video=False, duration_us=10)
    assert best_audio(cams + [mic]) == "m"              # un micro à part d'abord
    silent = AngleSync("s", "s", method="debut", has_audio=True)
    assert best_audio([silent]) is None


def test_chain_sync_through_another_camera():
    """Une caméra qui n'a rien en commun avec la référence est calée sur une
    autre caméra déjà sûre (8 caméras : celle du fond de la salle…)."""

    from cuvio.services.multicam import synchronize

    scene = _scene(70, seed=8)
    ref = scene[: 30 * RATE]
    middle = scene[20 * RATE: 55 * RATE] * 0.6
    late = scene[45 * RATE: 70 * RATE] * 1.3
    medias = [_Media("ref", ref), _Media("milieu", middle), _Media("fin", late)]
    result = synchronize(medias, ffmpeg="", decode=_decode, reference_id="ref")
    by = {a.media_id: a for a in result.angles}
    assert abs(by["milieu"].start_us - 20_000_000) < 3_000 and by["milieu"].reliable
    assert abs(by["fin"].start_us - 45_000_000) < 3_000 and by["fin"].reliable
    assert by["fin"].via == "milieu"


def test_reference_prefers_a_full_length_separate_sound():
    from cuvio.services.multicam import synchronize

    scene = _scene(40, seed=2)
    medias = [_Media("cam", scene[: 39 * RATE]), _Media("table", scene[: 38 * RATE] * 0.8,
                                                           video=False)]
    assert synchronize(medias, ffmpeg="", decode=_decode).reference_id == "table"
    short = [_Media("cam", scene[: 39 * RATE]), _Media("micro", scene[: 15 * RATE], video=False)]
    assert synchronize(short, ffmpeg="", decode=_decode).reference_id == "cam"


# -- montage ---------------------------------------------------------------------------------


def _angles(spans):
    return [{"media_id": f"m{i}", "name": f"cam{i + 1}.mp4", "start_us": int(a * 1e6),
             "duration_us": int((b - a) * 1e6), "video": True, "label": f"Angle {i + 1}"}
            for i, (a, b) in enumerate(spans)]


def _concert(cams, end=180.0, bpm=120.0):
    """``cams`` : liste de (mouvement moyen, visages)."""

    period = 60.0 / bpm
    beats = list(np.arange(0.25, end - 0.1, period))
    analysis = AutoAnalysis(end_s=end, angles=_angles([(0, end)] * len(cams)))
    analysis.beats = [float(b) for b in beats]
    analysis.downbeats = [i % 4 == 0 for i in range(len(beats))]
    analysis.energy = [0.6] * len(beats)
    analysis.bpm = bpm
    analysis.sections = [beats[48], beats[160]]
    analysis.speech = np.ones(int(end * 10), bool)
    length = int(end * VIEW_RATE)
    for i, (motion, faces) in enumerate(cams):
        analysis.motion[i] = motion
        analysis.faces[i] = faces
        analysis.curves[i] = {"act": np.full(length, motion, np.float32),
                              "face": np.full(length, faces, np.float32),
                              "good": np.ones(length, bool)}
    return analysis


def _seconds(plan, angle):
    return sum(b - a for a, b, i in plan.segments if i == angle) / 1e6


EIGHT = [(0.26, 0.15), (0.28, 0.20), (0.86, 0.41), (0.88, 0.44), (0.88, 0.47), (0.38, 0.27),
         (0.28, 0.35), (0.25, 0.14)]                    # mesures du concert à 8 caméras


def test_eight_cameras_roles_and_screen_time():
    analysis = _concert(EIGHT)
    profiles = auto.angle_profiles(analysis, list(range(8)))
    roles = {i: p["role"] for i, p in profiles.items()}
    assert {i for i, r in roles.items() if r == "principale"} == {2, 3, 4}
    assert {i for i, r in roles.items() if r == "large"} == {0, 1, 7}
    assert roles[5] == "coupe" and roles[6] == "coupe"
    for rhythm in ("pose", "normal", "dynamique"):
        plan = auto.plan(analysis, rhythm=rhythm, mode="musique")
        heroes = sum(_seconds(plan, i) for i in (2, 3, 4)) / analysis.end_s
        assert heroes > 0.55
        if rhythm != "pose":
            assert len({i for *_ab, i in plan.segments}) >= 6   # on voit presque tout le monde
        # pas d'aller-retour A-B-A-B entre deux caméras quand il y en a 8
        order = [i for *_ab, i in plan.segments]
        pingpong = sum(1 for k in range(len(order) - 3)
                       if order[k] == order[k + 2] and order[k + 1] == order[k + 3])
        assert pingpong <= len(order) * 0.1


def test_cut_follows_what_happens_in_the_cameras():
    """Le batteur (caméra fixe) fait un solo entre 60 et 72 s : on le montre à ce
    moment-là ; la caméra principale fait un mouvement brusque (inutilisable) entre
    100 et 104 s : on n'y est pas."""

    analysis = _concert([(0.9, 0.45), (0.25, 0.35), (0.24, 0.12)])
    act = analysis.curves[1]["act"]
    act[60 * VIEW_RATE: 72 * VIEW_RATE] = 1.0
    analysis.curves[0]["good"][100 * VIEW_RATE: 104 * VIEW_RATE] = False
    for variant in range(3):
        plan = auto.plan(analysis, rhythm="normal", mode="musique", variant=variant)
        solo = sum(max(0, min(b, 72e6) - max(a, 60e6)) for a, b, i in plan.segments if i == 1)
        elsewhere = _seconds(plan, 1) * 1e6 - solo
        assert solo / 12e6 > (elsewhere / (analysis.end_s - 12) / 1e6) * 1.5
        for a, b, i in plan.segments:
            if i == 0:
                assert b <= 100e6 + 1 or a >= 104e6 - 1


def test_similar_shots_are_not_cut_together():
    """Deux plans larges presque identiques ne se suivent pas (grosseur de plan)."""

    analysis = _concert([(0.9, 0.45), (0.25, 0.10), (0.25, 0.11), (0.3, 0.30)])
    plan = auto.plan(analysis, rhythm="dynamique", mode="musique")
    order = [i for *_ab, i in plan.segments]
    similar = sum(1 for a, b in zip(order, order[1:]) if {a, b} == {1, 2})
    assert similar <= 1


# -- contrôleur, fenêtres -------------------------------------------------------------------


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def window(app):
    os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="cd0193-")
    os.environ["CUVIO_NO_TOUR"] = "1"
    from cuvio.ui.main_window import MainWindow

    MainWindow._offer_recovery = lambda self: None
    from PySide6.QtWidgets import QMessageBox

    QMessageBox.critical = staticmethod(lambda *args, **kwargs: None)
    win = MainWindow()
    app.processEvents()
    yield win
    win.controller._set_dirty(False)
    win.claude_link.shutdown()
    win.close()
    win.deleteLater()
    app.processEvents()


def _wait(app, predicate, timeout=30.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture(scope="module")
def eight(tmp_path_factory):
    """8 petites caméras + un micro (fichiers réels)."""

    import subprocess
    import wave

    folder = tmp_path_factory.mktemp("huit")
    scene = _scene(14, seed=4)

    def wav(path, samples):
        data = (np.clip(samples, -1, 1) * 32767).astype("<i2")
        with wave.open(str(path), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(RATE)
            handle.writeframes(data.tobytes())

    wav(folder / "micro.wav", scene[: 13 * RATE])
    colors = ["red", "blue", "green", "yellow", "white", "gray", "purple", "orange"]
    for k, color in enumerate(colors):
        start = 0.25 * k
        wav(folder / f"s{k}.wav", scene[int(start * RATE): int((start + 12) * RATE)] * 0.5)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                        f"color=c={color}:s=160x90:d=12:r=25", "-i", str(folder / f"s{k}.wav"),
                        "-shortest", "-pix_fmt", "yuv420p", "-c:a", "aac",
                        str(folder / f"cam{k + 1}.mp4")], check=True)
    return folder


def test_eight_cameras_end_to_end(app, window, eight):
    from cuvio.services import multicam_edit
    from cuvio.services.multicam import synchronize
    from cuvio.ui.multicam_dialog import AnglesView, MulticamDialog

    controller = window.controller
    controller.new_project()
    files = [str(eight / f"cam{k}.mp4") for k in range(1, 9)] + [str(eight / "micro.wav")]
    controller.import_media(files)
    assert _wait(app, lambda: len(controller.project.media) == 9)
    medias = list(controller.project.media.values())
    dialog = MulticamDialog(controller, [m.id for m in medias], window, ffmpeg="ffmpeg")
    assert dialog.audio.currentData() == "auto"
    micro = next(m for m in medias if m.filename == "micro.wav")
    assert dialog.main_audio_id() == micro.id
    cam3 = next(m for m in medias if m.filename == "cam3.mp4")
    dialog.audio.setCurrentIndex(dialog.audio.findData(cam3.id))
    assert dialog.main_audio_id() == cam3.id
    dialog.audio.setCurrentIndex(0)
    dialog.deleteLater()
    result = synchronize(medias, ffmpeg="ffmpeg")
    by = {a.name: a for a in result.angles}
    for k in range(8):
        assert abs(by[f"cam{k + 1}.mp4"].start_us - by["cam1.mp4"].start_us
                   - 250_000 * k) < 45_000
    angles = result.normalized()
    assert controller.create_multicam_sequence(angles, audio_ids=[micro.id],
                                               main_audio_id=micro.id)
    timeline = controller.project.timeline
    assert len(multicam_edit.angles(timeline)) == 8
    assert len(multicam_edit.sound_sources(timeline)) == 9
    # changer le son principal : une étape d'annulation, calé comme la caméra
    assert controller.multicam_set_main_audio(cam3.id)
    a1 = [c for c in timeline.clips if c.track >= 2]
    assert len(a1) == 1 and a1[0].media_id == cam3.id
    assert abs(a1[0].timeline_start_us - next(a["start_us"] for a in
                                              multicam_edit.angles(timeline)
                                              if a["media_id"] == cam3.id)) < 2
    assert controller.history.undo_label == "Son principal"
    controller.undo()
    assert [c.media_id for c in controller.project.timeline.clips if c.track >= 2] == [micro.id]
    # la vue des angles : 8 caméras sur 2 rangées de 4
    view = AnglesView(controller, window, ffmpeg="")
    assert len(view.buttons) == 8 and view.grid.columnCount() == 4 and view.thumb == 240
    view.deleteLater()
    # le montage automatique depuis la fenêtre, puis la fenêtre de réglages
    window._multicam_auto_rushes = lambda item: type("R", (), {
        "fps": 4.0, "interest": [0.5] * 60, "segments": [(0.0, 15.0)], "faces": [],
        "motion": [0.3] * 60})()
    try:
        window._run_multicam_auto("dynamique", "musique", 0, -1)
        assert _wait(app, lambda: controller.history.undo_label == "Montage multicam automatique"
                     and getattr(window, "_multicam_auto_worker", None) is None, 90)
    finally:
        window._multicam_auto_rushes = None
    plans = sorted((c for c in controller.project.timeline.clips if c.track == 0),
                   key=lambda c: c.timeline_start_us)
    assert len(plans) >= 3
    window._show_multicam_auto()
    dialog = window.multicam_auto_dialog
    assert dialog.main.count() == 9 and dialog.audio.count() == 9
    assert dialog.audio.currentData() == micro.id
    dialog.audio.setCurrentIndex(dialog.audio.findData(cam3.id))
    assert controller.history.undo_label == "Son principal"
    dialog.hide()


def test_timeline_finds_clips_without_scanning_the_scene(app, window):
    view = window.timeline_panel.view
    app.processEvents()
    clips = [c for c in window.controller.project.timeline.clips]
    assert clips                                    # la séquence multicam du test précédent
    item = view._clip_item(clips[0].id)
    assert item is not None and item.clip.id == clips[0].id
    assert len(view._clip_items) >= len([c for c in clips
                                        if c.media_id in window.controller.project.media])
