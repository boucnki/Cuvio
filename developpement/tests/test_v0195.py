"""V0.19.5 : optimisation et clôture du multicam — plus de gel au premier ▶
après un changement de sortie audio de Windows, montage instantané, forme
d'onde et vue des angles légères pendant la lecture."""

import math
import os
import tempfile
import time

import numpy as np
import pytest

from cuvio.services import multicam_auto as auto
from cuvio.services.multicam_auto import VIEW_RATE, AutoAnalysis


def _old_look(curves, a, b):
    i0 = max(0, int(a * VIEW_RATE))
    i1 = min(len(curves["act"]), max(i0 + 1, int(math.ceil(b * VIEW_RATE))))
    if i1 <= i0:
        return 0.0, 0.0, 0.0
    act, face, good = curves["act"][i0:i1], curves["face"][i0:i1], curves["good"][i0:i1]
    known = ~np.isnan(act)
    if not known.any():
        return 0.0, 0.0, 0.0
    act_mean = float(np.nanmean(act))
    face_mean = float(np.nanmean(face)) if np.any(~np.isnan(face)) else 0.0
    return (min(1.0, 0.6 * act_mean + 0.4 * min(1.0, face_mean * 2.0)), face_mean,
            float(np.mean(good)))


def _analysis(cams=8, seconds=227.0, seed=2):
    rng = np.random.default_rng(seed)
    angles = [{"media_id": f"m{i}", "name": f"c{i}", "start_us": int(i * 300_000),
               "duration_us": 215_000_000, "video": True, "label": ""} for i in range(cams)]
    result = AutoAnalysis(end_s=seconds, angles=angles)
    result.beats = list(np.arange(0, seconds, 60 / 148))
    result.downbeats = [k % 4 == 0 for k in range(len(result.beats))]
    result.energy = list(rng.random(len(result.beats)))
    result.bpm = 148.0
    n = int(seconds * VIEW_RATE) + 1
    for i in range(cams):
        act = rng.random(n).astype(np.float32)
        act[: int(i * 0.3 * VIEW_RATE) + 2] = np.nan            # avant le début de la caméra
        face = (rng.random(n) * 0.3).astype(np.float32)
        face[rng.random(n) < 0.2] = np.nan
        result.curves[i] = {"act": act, "face": face, "good": rng.random(n) > 0.05}
        result.faces[i] = float(rng.random() * 0.3)
        result.motion[i] = float(rng.random())
    return result


def test_look_with_sums_matches_the_old_computation():
    analysis = _analysis()
    rng = np.random.default_rng(4)
    for _ in range(400):
        index = int(rng.integers(0, 8))
        a = float(rng.uniform(0, 225))
        b = a + float(rng.uniform(0.1, 8))
        new = auto._look(analysis, index, a, b)
        old = _old_look({k: v for k, v in analysis.curves[index].items() if k != "_sums"}, a, b)
        assert np.allclose(new, old, atol=1e-5), (index, a, b, new, old)


def test_eight_camera_plan_is_instant():
    analysis = _analysis()
    started = time.perf_counter()
    planned = auto.plan(analysis, rhythm="dynamique", mode="musique")
    assert time.perf_counter() - started < 0.25
    assert len({s[2] for s in planned.segments}) == 8


# -- lecture : sortie audio relue dans un fil ----------------------------------------------


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_device_change_is_read_in_background_not_at_play(app, monkeypatch):
    from cuvio.infrastructure import live_playback_backend as backend

    class _Output:
        def __init__(self, ident, name):
            self.ident, self.name = ident, name

        def id(self):
            return self.ident

        def description(self):
            return self.name

    calls = []

    class _Devices:
        @staticmethod
        def defaultAudioOutput():
            calls.append(time.monotonic())
            time.sleep(0.2)                               # Windows qui traîne
            return _Output(b"casque", "Casque")

    monkeypatch.setattr(backend, "QMediaDevices", _Devices)
    monkeypatch.setattr(backend, "_select_audio_output_format", lambda output, rate: "choix")
    engine = backend.LivePlaybackEngine.__new__(backend.LivePlaybackEngine)
    backend.LivePlaybackEngine.__init__(engine)
    try:
        engine._warm_audio_output = lambda **_k: None
        engine._start_audio_keepalive = lambda: None
        engine._cached_audio_output = _Output(b"enceintes", "Enceintes")
        engine._cached_audio_choices[48_000] = "ancien"
        started = time.monotonic()
        engine._audio_outputs_changed()
        engine._audio_outputs_changed()                  # rafale : une seule lecture en cours
        assert time.monotonic() - started < 0.1           # l'interface ne bloque pas
        assert not getattr(engine, "_audio_output_stale", False)
        end = time.time() + 5
        while time.time() < end and engine._cached_audio_output.description() != "Casque":
            app.processEvents()
            time.sleep(0.01)
        assert engine._cached_audio_output.description() == "Casque"
        assert engine._cached_audio_choices[48_000] == "choix"
        end = time.time() + 5                             # la 2e demande relit une fois
        while time.time() < end and (len(calls) < 2 or engine._audio_refresh_thread):
            app.processEvents()
            time.sleep(0.01)
        assert len(calls) == 2
    finally:
        engine.shutdown()


def test_waveform_peaks_are_computed_once(app):
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QImage, QPainter

    from cuvio.core.models.clip import TimelineClip
    from cuvio.core.models.media import MediaAsset
    from cuvio.ui.timeline_view import ClipGraphicsItem

    media = MediaAsset(id="a", source_path="a.wav", filename="a.wav", duration_us=200_000_000,
                       width=0, height=0, fps_numerator=0, has_audio=True, has_video=False)
    clip = TimelineClip(id="c", media_id="a", timeline_start_us=0, source_in_us=0,
                        source_out_us=200_000_000, track=2)
    waveform = list(np.abs(np.sin(np.arange(40_000) / 50.0)).astype(float))
    item = ClipGraphicsItem(clip, media, 10.0, lambda *a: None, lambda *a: None,
                            lambda *a: None, 3, 2, waveform=waveform)
    image = QImage(2200, 80, QImage.Format.Format_ARGB32)
    painter = QPainter(image)
    try:
        item._paint_waveform(painter, QRectF(0, 0, 400, 80))
        first = item._peaks_cache
        item._paint_waveform(painter, QRectF(400, 0, 400, 80))
        assert item._peaks_cache is first                 # pas recalculé
        peaks = first[1]
        assert len(peaks) <= 2000 and max(peaks) == pytest.approx(max(waveform), abs=1e-6)
    finally:
        painter.end()


def test_angles_view_does_not_grab_frames_while_hidden(app, monkeypatch):
    from cuvio.ui.multicam_dialog import AnglesView

    class _Playback:
        timeline_position_us = 0
        is_playing = True

    class _Project:
        class timeline:  # noqa: N801
            multicam = {"angles": [{"media_id": "x", "name": "c1", "start_us": 0,
                                    "duration_us": 10, "video": True}]}
            clips = []
        media = {}

    class _Controller:
        playback = _Playback()
        project = _Project()

    view = AnglesView(_Controller(), None, ffmpeg="ffmpeg")
    try:
        view._timer.stop()
        view.schedule()
        assert not view._timer.isActive()                 # fermée : rien
        view.show()
        app.processEvents()
        assert view._timer.isActive() and view._timer.interval() == view.PLAYING_INTERVAL_MS
    finally:
        view.hide()
        view.deleteLater()


def test_multicam_cameras_get_a_full_proxy():
    from types import SimpleNamespace

    from cuvio.infrastructure.live_playback_backend import LivePlaybackEngine

    clip = SimpleNamespace(media_id="cam", source_in_us=0, source_out_us=2_000_000)
    other = SimpleNamespace(media_id="rush", source_in_us=0, source_out_us=2_000_000)
    timeline = SimpleNamespace(clips=[clip, other], transitions=[],
                               multicam={"angles": [{"media_id": "cam"}]})
    planned = []
    service = SimpleNamespace(plan_ranges=lambda media, used, margin_us: planned.append(used)
                              or [(0, 5)])
    fake = SimpleNamespace(_proxy_service=service, project=SimpleNamespace(
        timeline=timeline, media={"cam": object(), "rush": object()}))
    assert LivePlaybackEngine._needed_proxy_ranges(fake, "cam") is None
    assert LivePlaybackEngine._needed_proxy_ranges(fake, "rush") == [(0, 5)]
