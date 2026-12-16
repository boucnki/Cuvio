"""V0.19.6 : faux multicam (une seule caméra), qui parle reconnu à la voix,
rires (YAMNet)."""

import json
import os
import subprocess
import tempfile
import time
from itertools import permutations
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from cuvio.services import multicam_auto as auto
from cuvio.services import virtual_multicam as vm
from cuvio.services import voice_turns as vt
from cuvio.services.multicam_auto import LEVEL_RATE, AutoAnalysis

DATA = Path(__file__).parent / "donnees"
ROOT = Path(__file__).resolve().parents[2]


def _truth(name, length):
    words = json.loads((DATA / f"{name}.json").read_text(encoding="utf-8"))
    truth = np.full(length, -1)
    for item in words:
        a, b = int(item["words"][0][1] * 10), int(item["words"][-1][2] * 10)
        truth[a:b] = item["speaker"]
    return truth


# -- voix -----------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["voix_3_personnes", "voix_3_personnes_vlog"])
def test_voices_are_recognised_without_transcription(name):
    from cuvio.services.speaker_service import load_wav_mono16k

    samples = load_wav_mono16k(DATA / f"{name}.wav")
    length = int(samples.size / 16_000 * 10) + 1
    voices, count = vt.voice_turns(samples, length=length)
    truth = _truth(name, length)
    assert count == 3
    known = (voices >= 0) & (truth >= 0)
    assert known.sum() >= 0.9 * (truth >= 0).sum()
    best = max(np.mean(np.asarray([p[v] for v in voices[known]]) == truth[known])
               for p in permutations(range(3)))
    assert best >= 0.8


# -- rires ----------------------------------------------------------------------------------


def _decode(path, rate=16_000):
    out = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1", "-ar", str(rate),
                          "-f", "f32le", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(out, np.float32).copy()


def test_laughs_are_found_and_speech_is_not_a_laugh():
    from cuvio.services.speaker_service import load_wav_mono16k

    speech = load_wav_mono16k(DATA / "voix_3_personnes.wav")
    assert vt.detect_laughs(speech) == []
    laugh = _decode(ROOT / "resources" / "sounds" / "pack" / "meme-rires.ogg")
    mixed = speech.copy()
    start = 12 * 16_000
    part = laugh[: min(laugh.size, mixed.size - start)]
    mixed[start:start + part.size] = mixed[start:start + part.size] * 0.4 + part
    found = vt.detect_laughs(mixed)
    assert found and found[0][0] == pytest.approx(12.0, abs=0.8)
    assert found[0][1] - found[0][0] >= 2.0
    # modèle absent : pas de rires, pas d'erreur
    assert vt.detect_laughs(mixed, model=lambda w: (_ for _ in ()).throw(OSError())) == []


def test_yamnet_model_and_licence_are_shipped():
    assert (ROOT / "resources" / "models" / "yamnet_audioset.onnx").stat().st_size > 4_000_000
    assert "Apache" in (ROOT / "resources" / "models" / "LICENSE_YAMNET.txt").read_text(
        encoding="utf-8")


# -- personnes et cadrages ------------------------------------------------------------------


def test_people_are_grouped_by_place_and_mouths_follow_them():
    detections, mouths = [], []
    for k in range(100):
        faces = [(0.25, 0.3, 0.08, 0.14), (0.68, 0.32, 0.07, 0.13)]
        if k % 10 == 0:
            faces = faces[:1]                        # la 2e personne tourne la tête
        detections.append(faces)
        mouths.append([1.0 if k < 50 else 0.1, 0.1 if k < 50 else 1.0][: len(faces)])
    people = vm.people_from_detections(detections, mouths, fps=6.0)
    assert len(people.people) == 2
    left, right = people.people
    assert left.cx == pytest.approx(0.29, abs=0.01) and right.cx == pytest.approx(0.715, abs=0.01)
    assert right.presence == pytest.approx(0.9)
    curves = people.mouth_at(10, 160)
    assert np.nanmean(curves[0][:70]) > np.nanmean(curves[0][100:])
    assert np.nanmean(curves[1][100:]) > np.nanmean(curves[1][:70])
    # voix → personne : la voix 0 parle pendant que la personne de droite bouge les lèvres
    voices = np.full(160, -1)
    voices[:80] = 1
    voices[85:160] = 0
    assert vm.match_voices(curves, voices) == {1: 0, 0: 1}


def test_framings_put_each_face_in_the_middle():
    from cuvio.ui.multicam_dialog import _visible_part

    media = SimpleNamespace(id="m", filename="itw.mp4", duration_us=60_000_000,
                            width=3840, height=2160)
    people = [vm.Person(0.3, 0.4, 0.08, 0.15, 1.0), vm.Person(0.72, 0.42, 0.08, 0.16, 1.0)]
    angles = vm.virtual_angles(media, people, 1920, 1080)
    assert [a["shot"] for a in angles] == ["large", "serre", "serre"]
    settings = SimpleNamespace(width=1920, height=1080)
    for angle, person in zip(angles[1:], people):
        cx, cy, w, h = _visible_part(angle, media, settings)
        assert cx == pytest.approx(person.cx, abs=0.01)      # visage au centre
        assert person.cy - (cy - h / 2) == pytest.approx(0.40 * h, abs=0.02)  # tiers haut
        assert person.h / h == pytest.approx(0.30, abs=0.03)
    # une seule personne déjà filmée de près : un « punch-in » de 30 % au moins
    close = vm.virtual_angles(media, [vm.Person(0.47, 0.25, 0.16, 0.29, 1.0)], 1920, 1080)
    assert [a["shot"] for a in close] == ["large", "serre"]
    assert close[1]["scale_percent"] >= 130.0
    # source HD : on n'agrandit pas jusqu'au flou
    hd = SimpleNamespace(**{**vars(media), "width": 1920, "height": 1080})
    far = vm.virtual_angles(hd, [vm.Person(0.5, 0.4, 0.03, 0.05, 1.0)], 1920, 1080)
    assert max(a["scale_percent"] for a in far) <= 180.0


# -- montage --------------------------------------------------------------------------------


def _virtual_analysis(seconds=60.0, laughs=()):
    angles = [{"media_id": "m", "name": n, "start_us": 0, "duration_us": int(seconds * 1e6),
               "video": True, "virtual": True, "scale_percent": s, "person": p, "shot": shot,
               "label": f"Angle {k + 1}"}
              for k, (n, s, p, shot) in enumerate([("Large", 100.0, -1, "large"),
                                                   ("Serré 1", 240.0, 0, "serre"),
                                                   ("Serré 2", 240.0, 1, "serre")])]
    result = AutoAnalysis(end_s=seconds, angles=angles)
    length = int(seconds * LEVEL_RATE)
    voices = np.full(length, -1, np.int32)
    speech = np.zeros(length, bool)
    for k, t in enumerate(range(0, length, 80)):      # tours de parole de 6 s
        voices[t:t + 60] = k % 2
        speech[t:t + 60] = True
    result.voices, result.voice_count, result.speech = voices, 2, speech
    result.pause_ratio = 0.25
    mouth0 = np.where(voices == 1, 1.0, 0.1).astype(np.float32)   # la voix 1 = personne 0
    mouth1 = np.where(voices == 0, 1.0, 0.1).astype(np.float32)
    result.mouths = [mouth0, mouth1]
    result.laughs = list(laughs)
    for i, angle in enumerate(angles):
        result.faces[i] = 0.05 * angle["scale_percent"] / 100
    return result


def test_virtual_montage_shows_who_speaks_and_the_wide_shot_on_laughs():
    analysis = _virtual_analysis(laughs=[(33.0, 36.0)])
    planned = auto.plan(analysis, rhythm="normal", mode="parole")
    assert any("voix" in n for n in planned.notes) and any("rire" in n for n in planned.notes)

    def angle_at(time_s):
        return next(i for a, b, i in planned.segments if a <= time_s * 1e6 < b)

    # voix 0 (t 0–6 s) → personne 1 → angle 3 ; voix 1 (8–14 s) → personne 0 → angle 2
    assert angle_at(3.0) == 2
    assert angle_at(9.0) == 1
    assert angle_at(34.5) == 0                          # on rit : plan large
    hits = sum(1 for t in np.arange(0.5, 55, 0.5)
               if analysis.voices[int(t * 10)] >= 0 and angle_at(t) ==
               {0: 2, 1: 1}[int(analysis.voices[int(t * 10)])])
    spoken = sum(1 for t in np.arange(0.5, 55, 0.5) if analysis.voices[int(t * 10)] >= 0)
    assert hits >= 0.6 * spoken


def test_real_cameras_map_voices_with_their_mics():
    length = 600
    analysis = _virtual_analysis()
    for angle in analysis.angles:
        angle["virtual"] = False
    analysis.mouths = []
    voices = analysis.voices
    for i in range(3):
        analysis.levels[i] = np.full(length, -30.0, np.float32)
    analysis.levels[1][voices == 0] = -18.0               # la caméra 2 entend la voix 0
    analysis.levels[2][voices == 1] = -18.0
    assert auto._voice_map(analysis, [0, 1, 2]) == {0: 1, 1: 2}


# -- fenêtre et Claude ----------------------------------------------------------------------


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def window(app):
    os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="cd0196-")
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


def _wait(app, predicate, timeout=90.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture(scope="module")
def interview(tmp_path_factory):
    folder = tmp_path_factory.mktemp("itw")
    path = folder / "podcast.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "color=c=gray:s=640x360:d=30:r=25", "-i", str(DATA / "voix_3_personnes.wav"),
                    "-shortest", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "256k", str(path)], check=True)
    return path


def _people(seconds=31.0):
    truth = _truth("voix_3_personnes", int(seconds * 10))
    fps = 6.0
    frames = int(seconds * fps)
    detections, mouths = [], []
    places = [0.2, 0.5, 0.8]
    for k in range(frames):
        speaker = truth[min(truth.size - 1, int(k / fps * 10))]
        detections.append([(x - 0.03, 0.35, 0.06, 0.11) for x in places])
        mouths.append([1.0 if speaker == j else 0.1 for j in range(3)])
    return vm.people_from_detections(detections, mouths, fps)


def test_virtual_multicam_from_the_window(app, window, interview):
    from cuvio.services import multicam_edit

    controller = window.controller
    controller.new_project()
    controller.import_media([str(interview)])
    assert _wait(app, lambda: len(controller.project.media) == 1)
    media = next(iter(controller.project.media.values()))
    assert window._virtual_multicam_media() is media
    assert window._virtual_multicam_reason() is None
    window._virtual_people_analyzer = lambda item: _people()
    window._multicam_auto_rushes = lambda item: type("R", (), {
        "fps": 4.0, "interest": [0.5] * 130, "segments": [(0.0, 31.0)], "faces": [0.05] * 130,
        "motion": [0.2] * 130})()
    window._multicam_auto_hooks = {"people_analyzer": lambda item: _people()}
    try:
        window._create_virtual_multicam("normal")
        assert _wait(app, lambda: controller.history.undo_label == "Montage multicam automatique"
                     and getattr(window, "_multicam_auto_worker", None) is None)
    finally:
        window._virtual_people_analyzer = None
        window._multicam_auto_rushes = None
        window._multicam_auto_hooks = None
    timeline = controller.project.timeline
    assert multicam_edit.is_virtual(timeline)
    angles = multicam_edit.angles(timeline)
    assert [a["shot"] for a in angles] == ["large", "serre", "serre", "serre"]
    plans = sorted((c for c in timeline.clips if c.track == 0), key=lambda c: c.timeline_start_us)
    assert len(plans) >= 4 and len({c.multicam_angle for c in plans}) >= 3
    for clip in plans:                                    # chaque plan porte son cadrage
        angle = angles[clip.multicam_angle]
        assert clip.scale_percent == pytest.approx(angle["scale_percent"])
        assert clip.position_x == pytest.approx(angle["position_x"])
    # changer d'angle à la main garde le cadrage de l'angle choisi
    clip = plans[0]
    target = 0 if clip.multicam_angle != 0 else 1
    multicam_edit.switch_clip(timeline, clip, target)
    assert clip.scale_percent == pytest.approx(angles[target]["scale_percent"])
    assert clip.position_x == pytest.approx(angles[target]["position_x"])
    controller.undo()
    controller.undo()
    assert not multicam_edit.is_multicam(controller.project.timeline)


def test_claude_makes_a_virtual_multicam(app, window, interview):
    controller = window.controller
    controller.new_project()
    controller.import_media([str(interview)])
    assert _wait(app, lambda: len(controller.project.media) == 1)
    media = next(iter(controller.project.media.values()))
    tools = window.claude_link.tools.multicam

    def call(method, params, timeout=120):
        answers = []
        window.claude_link.tools(method, params, answers.append)
        assert _wait(app, lambda: answers, timeout), method
        return answers[0]

    tools.people_analyzer = lambda item: _people()
    tools.rush_analyzer = lambda item: type("R", (), {
        "fps": 4.0, "interest": [0.5] * 130, "segments": [(0.0, 31.0)], "faces": [0.05] * 130,
        "motion": [0.2] * 130})()
    try:
        answer = call("create_multicam", {"media_ids": [media.id], "rhythm": "normal"})
        assert answer["ok"], answer
        data = answer["data"]
        end = time.time() + 120
        while data.get("etat") == "en_cours" and time.time() < end:
            data = call("get_job", {"job_id": data["job_id"], "wait": 5})["data"]
        assert data["etat"] == "fini", data
        result = data["resultat"]
        assert result["faux_multicam"] and result["personnes"] == 3
        assert result["montage_automatique"]["voix_reconnues"] == 3
    finally:
        tools.people_analyzer = None
        tools.rush_analyzer = None
