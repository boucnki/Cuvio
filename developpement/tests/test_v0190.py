"""V0.19.0 : multicam — calage par le son, séquence multicam, changements d'angle
(touches 1-9, en lecture comme Premiere), vue des angles, outils de Claude."""

import os
import subprocess
import tempfile
import time
import wave

import numpy as np
import pytest

RATE = 8000


def _scene(seconds=40, seed=3):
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


# -- calage ---------------------------------------------------------------------------------


def test_sync_finds_offsets_before_and_after_reference():
    from cuvio.services.multicam import synchronize

    scene = _scene()
    rng = np.random.default_rng(9)
    ref = scene[: 35 * RATE]
    late = scene[int(4.52 * RATE): 30 * RATE] * 0.4 + 0.01 * rng.standard_normal(
        30 * RATE - int(4.52 * RATE)).astype(np.float32)
    early = np.concatenate([np.zeros(int(2.0 * RATE), np.float32), scene[: 20 * RATE] * 1.8])
    silent = _Media("muette", np.zeros(0, np.float32))
    medias = [_Media("large", ref), _Media("serre", late), _Media("micro", early, video=False),
              silent]
    result = synchronize(medias, ffmpeg="", decode=_decode)
    by = {a.media_id: a for a in result.angles}
    assert result.reference_id == "large" and by["large"].method == "reference"
    assert abs(by["serre"].start_us - 4_520_000) < 2_000 and by["serre"].reliable
    assert abs(by["micro"].start_us + 2_000_000) < 2_000 and by["micro"].reliable
    assert by["muette"].method == "debut" and not by["muette"].reliable
    angles = result.normalized()
    assert min(a.start_us for a in angles) == 0
    assert abs(by["large"].start_us - 2_000_000) < 2_000


def test_unrelated_sound_is_flagged():
    from cuvio.services.multicam import synchronize

    medias = [_Media("a", _scene(seed=1)), _Media("b", _scene(seed=2))]
    result = synchronize(medias, ffmpeg="", decode=_decode)
    assert not next(a for a in result.angles if a.media_id == "b").reliable


@pytest.fixture(scope="module")
def shoot(tmp_path_factory):
    """Trois fichiers réels : plan large (0-14 s), plan serré (2,5-16 s, son plus
    faible et étouffé), micro à part (0-18 s)."""

    folder = tmp_path_factory.mktemp("multicam")
    scene = _scene(seconds=20, seed=5)

    def wav(path, samples):
        data = (np.clip(samples, -1, 1) * 32767).astype("<i2")
        with wave.open(str(path), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(RATE)
            handle.writeframes(data.tobytes())

    wav(folder / "large.wav", scene[: 14 * RATE])
    wav(folder / "serre.wav", np.convolve(scene[int(2.5 * RATE): 16 * RATE] * 0.5,
                                          np.ones(4) / 4, mode="same"))
    wav(folder / "micro.wav", scene[: 18 * RATE] * 1.5)
    for name, color, seconds in (("large", "blue", 14), ("serre", "red", 13.5)):
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                        f"color=c={color}:s=320x180:d={seconds}:r=25", "-i",
                        str(folder / f"{name}.wav"), "-shortest", "-pix_fmt", "yuv420p",
                        "-c:a", "aac", str(folder / f"{name}.mp4")], check=True)
    return folder


def test_sync_real_files(shoot):
    from cuvio.core.models import MediaAsset
    from cuvio.services.multicam import synchronize

    def media(name, video=True):
        return MediaAsset(id=name, source_path=str(shoot / name), filename=name,
                          duration_us=14_000_000, width=320, height=180, fps_numerator=25,
                          has_audio=True, has_video=video)

    result = synchronize([media("large.mp4"), media("serre.mp4"), media("micro.wav", False)],
                         ffmpeg="ffmpeg", reference_id="micro.wav")
    by = {a.media_id: a for a in result.angles}
    assert abs(by["large.mp4"].start_us) < 25_000             # une image près (AAC décale)
    assert abs(by["serre.mp4"].start_us - 2_500_000) < 25_000
    assert by["serre.mp4"].reliable


# -- séquence multicam et angles ------------------------------------------------------------


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def window(app):
    os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="cd0190-")
    os.environ["CUVIO_NO_TOUR"] = "1"
    from cuvio.ui.main_window import MainWindow

    MainWindow._offer_recovery = lambda self: None
    from PySide6.QtWidgets import QMessageBox

    QMessageBox.critical = staticmethod(lambda *args, **kwargs: None)   # pas de fenêtre modale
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


def _import(app, window, shoot):
    window.controller.new_project()
    window.controller.import_media([str(shoot / n) for n in ("large.mp4", "serre.mp4",
                                                             "micro.wav")])
    assert _wait(app, lambda: len(window.controller.project.media) == 3)
    return {m.filename: m for m in window.controller.project.media.values()}


def _angles(media):
    from cuvio.services.multicam import AngleSync

    return [AngleSync(media["large.mp4"].id, "large.mp4", start_us=0, confidence=5,
                      method="son"),
            AngleSync(media["serre.mp4"].id, "serre.mp4", start_us=2_500_000, confidence=4,
                      method="son"),
            AngleSync(media["micro.wav"].id, "micro.wav", start_us=0, method="reference",
                      confidence=99, has_video=False)]


def test_create_switch_cut_undo(app, window, shoot):
    controller = window.controller
    media = _import(app, window, shoot)
    sequences = len(controller.project.sequences)
    slot = controller.create_multicam_sequence(_angles(media), audio_ids=[media["micro.wav"].id],
                                               main_audio_id=media["micro.wav"].id)
    assert slot and len(controller.project.sequences) == sequences + 1
    timeline = controller.project.timeline
    info = timeline.multicam["angles"]
    assert [a["name"] for a in info] == ["large.mp4", "serre.mp4"]
    v1 = sorted((c for c in timeline.clips if c.track == 0), key=lambda c: c.timeline_start_us)
    # angle 1 tant qu'il filme (0-14 s), puis l'angle 2 jusqu'à la fin (16 s)
    assert [(c.multicam_angle, c.timeline_start_us, c.timeline_end_us) for c in v1][0][:2] == (0, 0)
    assert v1[-1].multicam_angle == 1 and abs(v1[-1].timeline_end_us - 16_000_000) < 50_000
    assert all(c.muted for c in v1)
    audio = [c for c in timeline.clips if not timeline.is_video_track(c.track)]
    assert len(audio) == 1 and audio[0].media_id == media["micro.wav"].id
    assert controller.history.undo_label == "Séquence multicam"

    # changer d'angle à 5 s : coupe + angle 2 (source = 5 − 2,5 = 2,5 s)
    assert controller.multicam_cut(5_000_000, 1)
    v1 = sorted((c for c in timeline.clips if c.track == 0), key=lambda c: c.timeline_start_us)
    right = next(c for c in v1 if c.timeline_start_us == 5_000_000)
    assert right.multicam_angle == 1 and right.media_id == media["serre.mp4"].id
    assert right.source_in_us == 2_500_000
    # l'angle 2 ne filme pas avant 2,5 s : refus expliqué
    errors = []
    controller.errorOccurred.connect(errors.append)
    first = next(c for c in v1 if c.timeline_start_us == 0)
    assert controller.multicam_switch([first.id], 1) == 0
    assert errors and "ne filme pas tout ce plan" in errors[-1]
    controller.errorOccurred.disconnect(errors.append)
    # retour sur l'angle 1 à 5 s : les deux plans se ressoudent
    # (l'angle 1 s'arrête à 14 s : la fin reste sur l'angle 2)
    assert controller.multicam_apply_cuts([(5_000_000, 0)]) == 1
    v1 = sorted((c for c in controller.project.timeline.clips if c.track == 0),
                key=lambda c: c.timeline_start_us)
    assert [(c.multicam_angle, round(c.timeline_start_us / 1e6, 1)) for c in v1] == \
        [(0, 0.0), (1, 14.0)]
    controller.undo()
    assert any(c.timeline_start_us == 5_000_000 for c in controller.project.timeline.clips
               if c.track == 0)
    # enregistré et relu
    from cuvio.core.models import Project

    again = Project.from_dict(controller.project.to_dict())
    assert again.timeline.multicam["angles"][1]["start_us"] == 2_500_000
    assert sorted(c.multicam_angle for c in again.timeline.clips if c.track == 0) == \
        sorted(c.multicam_angle for c in controller.project.timeline.clips if c.track == 0)


def test_keys_record_while_playing_and_apply_on_stop(app, window, shoot):
    controller = window.controller
    media = _import(app, window, shoot)
    controller.create_multicam_sequence(_angles(media), audio_ids=[media["micro.wav"].id],
                                        main_audio_id=media["micro.wav"].id)
    registry = window.commands.registry
    assert registry.get("multicam.angle_2").reason() is None
    assert "serre.mp4" in registry.get("multicam.angle_2").current_label()
    assert registry.get("multicam.angle_3").reason()            # pas d'angle 3
    assert registry.get("multicam.angle_1").shortcuts == ("1",)

    class Playing:
        is_playing = True
        timeline_position_us = 6_000_000

    real = window.playback
    window.playback = Playing()
    try:
        window._multicam_key(1)
        Playing.timeline_position_us = 9_000_000
        window._multicam_key(0)
    finally:
        window.playback = real
    assert len(window._multicam_pending) == 2
    clips_before = len(controller.project.timeline.clips)
    window._multicam_flush(False)                           # arrêt de la lecture
    assert not window._multicam_pending
    v1 = sorted((c for c in controller.project.timeline.clips if c.track == 0),
                key=lambda c: c.timeline_start_us)
    angles = [(round(c.timeline_start_us / 1e6, 2), c.multicam_angle) for c in v1]
    assert (6.0, 1) in angles and (9.0, 0) in angles
    assert len(controller.project.timeline.clips) == clips_before + 2
    assert controller.history.undo_label == "Changer d'angle"
    # vue des angles : une vignette par caméra, celle de la tête de lecture cochée
    window._show_angles_view()
    view = window.angles_view
    assert len(view.buttons) == 2
    controller.playback.seek_timeline(7_000_000)
    view.refresh()
    assert _wait(app, lambda: not view.busy and not view.buttons[1].icon().isNull(), 20)
    assert view.buttons[1].isChecked()
    view.close()


def test_dialog_syncs_and_creates(app, window, shoot):
    from cuvio.ui.multicam_dialog import MulticamDialog

    controller = window.controller
    media = _import(app, window, shoot)
    dialog = MulticamDialog(controller, [m.id for m in media.values()], window, ffmpeg="ffmpeg")
    assert dialog.main_audio_id() == media["micro.wav"].id          # micro à part d'abord
    dialog.start_sync()
    assert _wait(app, lambda: dialog.result is not None, 60)
    assert dialog.create_button.isEnabled()
    assert abs(dialog.offsets[media["serre.mp4"].id].value() - 2.5) < 0.03
    dialog.offsets[media["serre.mp4"].id].setValue(2.52)              # retouche à la main
    assert next(a for a in dialog.result.angles
                if a.media_id == media["serre.mp4"].id).method == "manuel"
    dialog.create()
    assert dialog.created_id
    assert controller.project.timeline.multicam["angles"][1]["method"] == "manuel"


def test_claude_create_multicam_and_switch(app, window, shoot):
    from cuvio.claude_connector.mcp_server import TOOLS

    names = {t["name"] for t in TOOLS}
    assert {"create_multicam", "switch_angle"} <= names
    media = _import(app, window, shoot)

    def call(method, params, timeout=90):
        answers = []
        window.claude_link.tools(method, params, answers.append)
        assert _wait(app, lambda: answers, timeout), method
        return answers[0]

    answer = call("create_multicam", {"media_ids": [m.id for m in media.values()],
                                      "audio_media_id": media["micro.wav"].id})
    assert answer["ok"], answer
    data = answer["data"]
    end = time.time() + 90
    while data.get("etat") == "en_cours" and time.time() < end:
        data = call("get_job", {"job_id": data["job_id"], "wait": 5})["data"]
    assert data["etat"] == "fini", data
    angles = data["resultat"]["angles"]
    assert len(angles) == 2 and all(a["fiable"] for a in angles)
    answer = call("switch_angle", {"cuts": [{"time": 4, "angle": 2}, {"time": 8, "angle": 1}]})
    assert answer["ok"], answer
    assert [p["angle"] for p in answer["data"]["plans"]][:3] == [1, 2, 1]
    bad = call("switch_angle", {"cuts": [{"time": 4, "angle": 5}]})
    assert not bad["ok"] and "2 angle" in bad["error"]
