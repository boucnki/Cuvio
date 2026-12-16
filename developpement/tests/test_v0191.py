"""V0.19.1 : montage multicam automatique (rythme posé / normal / dynamique, sur
les temps de la musique ou selon qui parle), touches 1-9 quand la caméra
démarre plus tard, confiance du calage pour la musique, outils de Claude."""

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


def _angles(spans):
    return [{"media_id": f"m{i}", "name": f"cam{i + 1}.mp4", "start_us": int(a * 1e6),
             "duration_us": int((b - a) * 1e6), "video": True, "label": f"Angle {i + 1}"}
            for i, (a, b) in enumerate(spans)]


def _music(end=120.0, bpm=120.0, loud_from=60.0):
    period = 60.0 / bpm
    beats = list(np.arange(0.25, end - 0.1, period))
    analysis = AutoAnalysis(end_s=end, angles=_angles([(0, end), (0, end), (0, end)]))
    analysis.beats = [float(b) for b in beats]
    analysis.downbeats = [i % 4 == 0 for i in range(len(beats))]
    analysis.energy = [0.9 if b >= loud_from else 0.15 for b in beats]
    analysis.bpm = bpm
    analysis.sections = [beats[min(range(len(beats)), key=lambda i: abs(beats[i] - loud_from))]]
    analysis.speech = np.ones(int(end * LEVEL_RATE), bool)
    analysis.faces = {0: 0.05, 1: 0.4, 2: 0.2}
    return analysis


def _check_cover(plan, end):
    segs = plan.segments
    assert segs[0][0] == 0 and abs(segs[-1][1] - end * 1e6) < 2
    for (a0, b0, i0), (a1, b1, i1) in zip(segs, segs[1:]):
        assert b0 == a1 and i0 != i1          # pas de trou, jamais deux fois le même angle


def test_music_rhythms_cut_on_beats_and_follow_energy():
    analysis = _music()
    counts = {}
    for rhythm, (lo, hi) in (("pose", (6, 12)), ("normal", (3, 7)), ("dynamique", (1.5, 4))):
        plan = auto.plan(analysis, rhythm=rhythm, mode="musique")
        assert plan.mode == "musique" and plan.rhythm == rhythm
        _check_cover(plan, 120.0)
        counts[rhythm] = len(plan.segments)
        beats = np.asarray(analysis.beats)
        lengths = []
        for a, b, _i in plan.segments[:-1]:
            # chaque coupe tombe sur un temps
            assert np.min(np.abs(beats - b / 1e6)) < 0.01
            lengths.append((b - a) / 1e6)
        assert lo * 0.7 <= np.median(lengths) <= hi * 1.2
        # plus de coupes quand la musique est forte (2e minute)
        calm = sum(1 for a, _b, _i in plan.segments if a < 60e6)
        loud = sum(1 for a, _b, _i in plan.segments if a >= 60e6)
        assert loud >= calm
    assert counts["pose"] < counts["normal"] < counts["dynamique"]
    # la plupart des coupes sur un premier temps de mesure
    plan = auto.plan(analysis, rhythm="normal", mode="musique")
    downs = [b for b, d in zip(analysis.beats, analysis.downbeats) if d]
    on_down = sum(1 for _a, b, _i in plan.segments[:-1]
                  if min(abs(b / 1e6 - d) for d in downs) < 0.01)
    assert on_down >= 0.6 * (len(plan.segments) - 1)
    # tous les angles servent ; « autre version » change les choix
    assert {i for *_ab, i in plan.segments} == {0, 1, 2}
    other = auto.plan(analysis, rhythm="normal", mode="musique", variant=1)
    assert other.segments != plan.segments
    assert auto.plan(analysis, rhythm="normal", mode="musique").segments == plan.segments


def test_one_angle_rhythm_keeps_v0190_behaviour():
    analysis = _music()
    plan = auto.plan(analysis, rhythm="un", preferred=1)
    assert plan.segments == [(0, 120_000_000, 1)]


def test_cameras_starting_late_never_make_tiny_plans():
    analysis = _music(end=60.0)
    analysis.angles = _angles([(0.66, 60.0), (1.08, 58.0), (0.0, 59.0)])
    plan = auto.plan(analysis, rhythm="dynamique", mode="musique")
    for a, b, i in plan.segments:
        lo, hi = analysis.angles[i]["start_us"], analysis.angles[i]["start_us"] + \
            analysis.angles[i]["duration_us"]
        assert lo <= a + 1 and b <= hi + 1               # la caméra filme tout le plan
    assert all((b - a) >= 0.9e6 for a, b, _i in plan.segments[:-1])


def test_speech_follows_who_is_speaking():
    end = 60.0
    n = int(end * LEVEL_RATE)
    analysis = AutoAnalysis(end_s=end, angles=_angles([(0, end), (0, end), (0, end)]))
    t = np.arange(n) / LEVEL_RATE
    # A parle 0-20 s et 40-60 s (micro de la caméra 1 plus fort), B 20-40 s (caméra 2)
    a_talks = (t < 20) | (t >= 40)
    speech = np.ones(n, bool)
    speech[(t % 2.5) > 2.2] = False                      # petites pauses
    analysis.speech = speech
    analysis.pause_ratio = 0.15
    base = np.where(speech, -20.0, -45.0).astype(np.float32)
    analysis.levels = {0: base + np.where(a_talks, 0.0, -8.0),
                       1: base + np.where(a_talks, -8.0, 0.0),
                       2: base - 4.0}
    analysis.faces = {0: 0.4, 1: 0.4, 2: 0.08}           # caméra 3 = plan large
    assert analysis.detected_mode == "parole"
    plan = auto.plan(analysis, rhythm="normal", mode="auto")
    assert plan.mode == "parole"
    _check_cover(plan, end)

    def share(angle, lo, hi):
        total = sum(max(0, min(b, hi * 1e6) - max(a, lo * 1e6))
                    for a, b, i in plan.segments if i == angle)
        return total / ((hi - lo) * 1e6)

    assert share(0, 0, 20) >= 0.5 and share(1, 20, 40) >= 0.5 and share(0, 40, 60) >= 0.5
    # on coupe vers celui qui parle à peu près quand il commence (± 1,5 s)
    cuts = [a / 1e6 for a, _b, i in plan.segments if i == 1]
    assert any(abs(c - 20.0) < 1.5 for c in cuts)


def test_speech_without_distinct_mics_cuts_in_pauses():
    end = 40.0
    n = int(end * LEVEL_RATE)
    analysis = AutoAnalysis(end_s=end, angles=_angles([(0, end), (0, end)]))
    speech = np.ones(n, bool)
    pauses = []
    for start in np.arange(3.0, end, 3.7):
        speech[int(start * LEVEL_RATE): int(start * LEVEL_RATE) + 5] = False
        pauses.append(start + 0.25)
    analysis.speech = speech
    analysis.pause_ratio = 0.13
    level = np.where(speech, -20.0, -50.0).astype(np.float32)
    analysis.levels = {0: level.copy(), 1: level.copy()}
    plan = auto.plan(analysis, rhythm="normal", mode="parole")
    assert any("pauses" in note for note in plan.notes)
    for _a, b, _i in plan.segments[:-1]:
        assert min(abs(b / 1e6 - p) for p in pauses) < 0.3      # pas au milieu d'un mot


def test_speech_activity_tells_music_from_speech():
    t = np.arange(0, 120, 0.1)
    music = (-12 + 3 * np.sin(t)).astype(np.float32)
    music[:150] = -70                                    # caméra qui tourne avant le morceau
    _active, ratio = auto.speech_activity(music)
    assert ratio < 0.05
    speech = np.where((t % 2.5) < 2.0, -25.0, -50.0).astype(np.float32)
    _active, ratio = auto.speech_activity(speech)
    assert ratio > 0.12


def test_agreement_makes_repetitive_music_reliable():
    from cuvio.services.multicam import (
        ENVELOPE_RATE, MIN_CONFIDENCE, agreement_confidence, coarse_offset,
    )

    rng = np.random.default_rng(4)
    bar = rng.random(ENVELOPE_RATE * 2)                 # une mesure de 2 s qui se répète
    song = np.tile(bar, 90) + 0.35 * rng.random(ENVELOPE_RATE * 180)
    song = song - song.mean()
    other = song[ENVELOPE_RATE * 7:ENVELOPE_RATE * 150]
    offset, confidence = coarse_offset(song, other - other.mean())
    assert abs(offset - 7.0) < 0.02
    assert agreement_confidence(song, other - other.mean(), offset, confidence) >= 3.0
    # un mauvais décalage n'est pas confirmé
    unrelated = rng.random(ENVELOPE_RATE * 100)
    unrelated -= unrelated.mean()
    assert agreement_confidence(song, unrelated, 33.0, 1.9) < MIN_CONFIDENCE


# -- interface et contrôleur --------------------------------------------------------------


def _scene(seconds=40, seed=3):
    rng = np.random.default_rng(seed)
    n = seconds * RATE
    blocks = n // 800
    env = np.repeat((rng.random(blocks) > 0.5) * rng.uniform(0.2, 1.0, blocks), 800)
    return (rng.standard_normal(n) * env * 0.3).astype(np.float32)


@pytest.fixture(scope="module")
def shoot(tmp_path_factory):
    folder = tmp_path_factory.mktemp("multicam191")
    scene = _scene(seconds=26, seed=7)

    def wav(path, samples):
        data = (np.clip(samples, -1, 1) * 32767).astype("<i2")
        with wave.open(str(path), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(RATE)
            handle.writeframes(data.tobytes())

    wav(folder / "large.wav", scene[: 24 * RATE])
    wav(folder / "serre.wav", scene[int(0.7 * RATE): 25 * RATE] * 0.5)
    for name, color, seconds in (("large", "blue", 24), ("serre", "red", 24.3)):
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                        f"color=c={color}:s=320x180:d={seconds}:r=25", "-i",
                        str(folder / f"{name}.wav"), "-shortest", "-pix_fmt", "yuv420p",
                        "-c:a", "aac", str(folder / f"{name}.mp4")], check=True)
    return folder


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def window(app):
    os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="cd0191-")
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


def _sequence(app, window, shoot):
    from cuvio.services.multicam import AngleSync

    controller = window.controller
    controller.new_project()
    controller.import_media([str(shoot / "large.mp4"), str(shoot / "serre.mp4")])
    assert _wait(app, lambda: len(controller.project.media) == 2)
    media = {m.filename: m for m in controller.project.media.values()}
    # la caméra 2 démarre 0,7 s après la première
    angles = [AngleSync(media["serre.mp4"].id, "serre.mp4", start_us=700_000, confidence=4),
              AngleSync(media["large.mp4"].id, "large.mp4", start_us=0, confidence=99,
                        method="reference")]
    assert controller.create_multicam_sequence(angles, audio_ids=[media["large.mp4"].id],
                                               main_audio_id=media["large.mp4"].id)
    return media


def _v1(controller):
    return sorted(((c.timeline_start_us, c.timeline_end_us, c.multicam_angle)
                   for c in controller.project.timeline.clips if c.track == 0),
                  key=lambda item: item[0])


def test_key_at_start_waits_for_the_camera(app, window, shoot):
    """Bug de la V0.19.0 : touche 1 au tout début alors que la caméra 1 démarre à
    0,7 s → « ne filme pas tout ce plan ». Le changement se fait à 0,7 s."""

    controller = window.controller
    _sequence(app, window, shoot)
    plans = _v1(controller)
    assert plans[0][2] == 0 and plans[0][0] == 700_000 or plans[0][2] == 1
    errors = []
    controller.errorOccurred.connect(errors.append)
    try:
        window.playback.seek_timeline(0)
        app.processEvents()
        window._multicam_key(0)                           # angle 1 (serre, dès 0,7 s)
        window._multicam_key(1)
    finally:
        controller.errorOccurred.disconnect(errors.append)
    assert not errors
    controller.multicam_apply_cuts([(0, 0)])
    plans = _v1(controller)
    serre = [p for p in plans if p[2] == 0]
    assert serre and abs(serre[0][0] - 700_000) <= 41_000


def test_apply_plan_one_undo_and_auto_from_window(app, window, shoot):
    controller = window.controller
    media = _sequence(app, window, shoot)
    before = _v1(controller)
    segments = [(0, 700_000, 1), (700_000, 6_000_000, 0), (6_000_000, 11_000_000, 1),
                (11_000_000, 24_000_000, 0)]
    assert controller.multicam_apply_plan(segments) == 4
    assert [p[2] for p in _v1(controller)] == [1, 0, 1, 0]
    assert controller.history.undo_label == "Montage multicam automatique"
    controller.undo()
    assert _v1(controller) == before
    # la fenêtre : analyse dans un fil (son simulé, images simulées), puis montage
    scene = _scene(seconds=26, seed=7)

    def decode(item, rate):
        start = 0.0 if item.id == media["large.mp4"].id else 0.7
        step = max(1, RATE // rate) if rate <= RATE else 1
        data = scene[int(start * RATE):][::step]
        return np.repeat(data, max(1, rate // RATE)) if rate > RATE else data

    class _Rush:
        fps = 4.0
        interest = [0.6] * 100
        segments = [(0.0, 25.0)]
        faces = []

    window._multicam_auto_decode = decode
    window._multicam_auto_rushes = lambda item: _Rush()
    try:
        window._run_multicam_auto("dynamique", "parole", 0)
        assert _wait(app, lambda: controller.history.undo_label == "Montage multicam automatique"
                     and getattr(window, "_multicam_auto_worker", None) is None, 60)
    finally:
        window._multicam_auto_decode = None
        window._multicam_auto_rushes = None
    plans = _v1(controller)
    assert len(plans) >= 4 and len({p[2] for p in plans}) == 2
    for (a0, b0, i0), (a1, _b1, i1) in zip(plans, plans[1:]):
        assert b0 == a1 and i0 != i1


def test_dialogs_and_command(app, window):
    from cuvio.ui.multicam_dialog import MulticamAutoDialog, MulticamDialog

    command = window.commands.get("multicam.auto") if hasattr(window.commands, "get") else None
    assert command is not None or "multicam.auto" in str(window.commands.__dict__)
    dialog = MulticamAutoDialog(window, rhythm="dynamique", mode="musique")
    seen = []
    dialog.monter.connect(lambda r, m, v, main: seen.append((r, m, v, main)))
    dialog.set_angles(["JBR_07.mov", "JBR_04.mov"])
    dialog.go.click()
    dialog.other.click()
    dialog.main.setCurrentIndex(dialog.main.findData(1))
    dialog.other.click()
    assert seen == [("dynamique", "musique", 0, -1), ("dynamique", "musique", 1, -1),
                    ("dynamique", "musique", 2, 1)]
    dialog.set_angles(["JBR_07.mov", "JBR_04.mov", "JBR_01.mov"])
    assert dialog.main.currentData() == 1 and dialog.main.count() == 4
    dialog.deleteLater()
    creation = MulticamDialog(window.controller, [], window)
    assert creation.auto_rhythm == "normal" and creation.auto_mode == "auto"
    creation.rhythm.setCurrentIndex(creation.rhythm.findData("un"))
    assert creation.auto_rhythm == "un"
    creation.deleteLater()


def test_claude_tool_listed_and_documented():
    from cuvio.claude_connector import guide, mcp_server

    names = {tool["name"]: tool for tool in mcp_server.TOOLS}
    tool = names["auto_multicam"]
    props = tool["inputSchema"]["properties"]
    assert set(props["rhythm"]["enum"]) == {"pose", "normal", "dynamique"}
    assert "main_angle" in props
    assert "rhythm" in names["create_multicam"]["inputSchema"]["properties"]
    assert "auto_multicam" in mcp_server.INSTRUCTIONS
    assert "auto_multicam" in str(guide.__dict__)
    assert auto.normalize_rhythm("rapide") == "dynamique"
    assert auto.normalize_rhythm("calme") == "pose"
    assert auto.normalize_mode("interview") == "parole"
    assert auto.normalize_mode("concert") == "musique"


def test_claude_creates_and_edits_automatically(app, window, shoot):
    controller = window.controller
    controller.new_project()
    controller.import_media([str(shoot / "large.mp4"), str(shoot / "serre.mp4")])
    assert _wait(app, lambda: len(controller.project.media) == 2)
    media = {m.filename: m for m in controller.project.media.values()}

    def call(method, params, timeout=120):
        answers = []
        window.claude_link.tools(method, params, answers.append)
        assert _wait(app, lambda: answers, timeout), method
        return answers[0]

    def finish(answer):
        assert answer["ok"], answer
        data = answer["data"]
        end = time.time() + 120
        while data.get("etat") == "en_cours" and time.time() < end:
            data = call("get_job", {"job_id": data["job_id"], "wait": 5})["data"]
        assert data["etat"] == "fini", data
        return data["resultat"]

    result = finish(call("create_multicam", {
        "media_ids": [media["large.mp4"].id, media["serre.mp4"].id],
        "audio_media_id": media["large.mp4"].id, "rhythm": "dynamique", "mode": "parole"}))
    auto_data = result["montage_automatique"]
    assert auto_data and len(auto_data["plans"]) >= 4
    assert controller.history.undo_label == "Montage multicam automatique"
    result = finish(call("auto_multicam", {"rhythm": "pose", "mode": "parole"}))
    assert result["rythme"].startswith("Posé") and len(result["plans"]) < len(auto_data["plans"])
    angles = [p["angle"] for p in result["plans"]]
    assert all(a != b for a, b in zip(angles, angles[1:]))
    bad = call("auto_multicam", {"rhythm": "normal", "main_angle": 7})
    assert not bad["ok"] and "main_angle" in bad["error"]
    result = finish(call("auto_multicam", {"rhythm": "normal", "main_angle": 2}))
    assert result["plans"]
    controller.new_project()
    bad = call("auto_multicam", {"rhythm": "normal"})
    assert not bad["ok"] and "multicam" in bad["error"]


# -- V0.19.2 : une vraie logique de montage --------------------------------------------------


def _concert(end=180.0):
    """Comme le concert de test : caméra 1 fixe sur le batteur (peu de mouvement,
    visage), caméra 2 tenue à la main sur la chanteuse (bouge, visages), caméra 3
    plan large fixe (petits visages)."""

    analysis = _music(end=end, bpm=148.0, loud_from=60.0)
    analysis.angles = _angles([(0.66, end), (1.08, end), (0.0, end)])
    analysis.motion = {0: 0.27, 1: 0.95, 2: 0.23}
    analysis.faces = {0: 0.35, 1: 0.44, 2: 0.15}
    return analysis


def _seconds(plan, angle):
    return sum(b - a for a, b, i in plan.segments if i == angle) / 1e6


def test_profiles_find_main_wide_and_cutaway_cameras():
    analysis = _concert()
    profiles = auto.angle_profiles(analysis, [0, 1, 2])
    assert profiles[1]["role"] == "principale"
    assert profiles[2]["role"] == "large"
    assert profiles[0]["role"] == "coupe"
    assert profiles[1]["share"] > 0.6 and profiles[0]["share"] < 0.2


def test_static_camera_is_shown_but_not_in_rotation():
    analysis = _concert()
    for rhythm in ("normal", "dynamique"):
        plan = auto.plan(analysis, rhythm=rhythm, mode="musique")
        total = analysis.end_s - 0.0
        assert _seconds(plan, 1) / total > 0.55            # la caméra qui vit
        assert 0.03 < _seconds(plan, 0) / total < 0.22      # le batteur : de temps en temps
        assert _seconds(plan, 2) > 0                        # le plan large aussi
        # pas deux plans de coupe d'affilée : on revient à la principale entre deux
        order = [i for _a, _b, i in plan.segments]
        for a, b in zip(order, order[1:]):
            assert 1 in (a, b) or 2 in (a, b)
        assert any("Caméra principale" in n for n in plan.notes)
        assert plan.roles["principale"] == ["cam2.mp4"]
        assert plan.roles["coupe"] == ["cam1.mp4"]
    # plan large au tout début et au début d'une partie
    plan = auto.plan(analysis, rhythm="normal", mode="musique")
    first = [i for a, _b, i in plan.segments if a / 1e6 < 0.7][0]
    assert first == 2


def test_main_camera_can_be_chosen():
    analysis = _concert()
    plan = auto.plan(analysis, rhythm="normal", mode="musique", main=0)
    assert _seconds(plan, 0) > _seconds(plan, 1)
    assert plan.roles["principale"][0] == "cam1.mp4"


def test_cameras_alike_share_the_screen():
    analysis = _music()
    analysis.motion = {0: 0.5, 1: 0.52, 2: 0.48}
    analysis.faces = {0: 0.3, 1: 0.32, 2: 0.31}
    plan = auto.plan(analysis, rhythm="normal", mode="musique")
    shares = [_seconds(plan, i) / analysis.end_s for i in range(3)]
    assert min(shares) > 0.2
