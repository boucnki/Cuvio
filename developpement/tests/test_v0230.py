"""V0.23 : démarrage immédiat de la lecture, échange Premiere / DaVinci (XML),
best of automatique, recadrage automatique."""

import os
import subprocess
import tempfile
import time
from pathlib import Path

import numpy as np
import pytest

from cuvio.services import interchange


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def window(app):
    os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="cd0230-")
    os.environ["CUVIO_NO_TOUR"] = "1"
    from PySide6.QtWidgets import QMessageBox

    from cuvio.ui.main_window import MainWindow

    MainWindow._offer_recovery = lambda self: None
    QMessageBox.critical = staticmethod(lambda *args, **kwargs: None)
    win = MainWindow()
    win._quiet_dialogs = True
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
def media(tmp_path_factory):
    folder = tmp_path_factory.mktemp("rushs")
    # A : son calme puis très fort au milieu (le « moment fort »)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc2=s=320x180:r=25:d=12", "-f", "lavfi", "-i",
                    "aevalsrc='0.02*sin(440*2*PI*t)*(1+20*between(t,6,8))':s=48000:d=12",
                    "-shortest", "-pix_fmt", "yuv420p", "-c:a", "aac", str(folder / "A.mp4")],
                   check=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "color=c=blue:s=320x180:r=25:d=4", "-f", "lavfi", "-i",
                    "sine=f=220:d=4", "-shortest", "-pix_fmt", "yuv420p", str(folder / "B.mp4")],
                   check=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=f=330:d=10",
                    str(folder / "musique.wav")], check=True)
    # une vidéo paysage avec un carré blanc qui part sur la droite (mouvement)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "color=c=black:s=640x360:r=25:d=3", "-f", "lavfi", "-i",
                    "color=c=white:s=60x60:r=25:d=3", "-filter_complex",
                    "[0][1]overlay=x='40+t*150':y=140", "-pix_fmt", "yuv420p",
                    str(folder / "mouvement.mp4")], check=True)
    return folder


def _project(app, window, media, names=("A.mp4", "B.mp4")):
    controller = window.controller
    controller.new_project()
    controller.auto_transition_sound = False
    controller.import_media([str(media / n) for n in names])
    assert _wait(app, lambda: len(controller.project.media) == len(names))
    ids = {m.filename: m.id for m in controller.project.media.values()}
    for name in names:
        before = len(controller.project.timeline.clips)
        controller.add_media_to_timeline(ids[name])
        assert _wait(app, lambda: len(controller.project.timeline.clips) > before)
    return controller, ids


# -- échange XML ------------------------------------------------------------------------------


def test_xml_roundtrip_keeps_the_edit(app, window, media, tmp_path):
    from cuvio.core.models.marker import Marker

    controller, ids = _project(app, window, media)
    clips = sorted(controller.project.timeline.clips, key=lambda c: c.timeline_start_us)
    a, b = clips
    controller.set_clip_volume(b.id, -6.0)
    assert controller.add_transition("crossfade", 800_000, a.timeline_end_us)
    controller.project.markers.append(Marker(time_us=3_000_000, name="Rire"))
    path = tmp_path / "montage.xml"
    report = controller.export_interchange(str(path), "premiere")
    assert report.clips == 2 and report.audio == 2 and report.transitions == 1
    text = path.read_text(encoding="utf-8")
    assert "<xmeml" in text and "Cross Dissolve" in text and "audiolevels" in text
    assert "file://localhost" in text
    read = interchange.read_timeline(path)
    assert read.fps == (25, 1) and (read.width, read.height) == (320, 180)
    assert len(read.clips) == 4 and len(read.transitions) == 1
    assert read.markers[0][1] == "Rire"
    result = controller.import_interchange(str(path))
    assert result and result["clips"] == 2 and result["transitions"] == 1
    assert not result["missing"]
    imported = sorted(controller.project.timeline.clips, key=lambda c: c.timeline_start_us)
    assert [(c.timeline_start_us, c.source_in_us, c.source_out_us) for c in imported] == \
        [(a.timeline_start_us, a.source_in_us, a.source_out_us),
         (b.timeline_start_us, b.source_in_us, b.source_out_us)]
    assert not any(c.muted for c in imported)
    assert imported[1].volume_db == pytest.approx(-6.0, abs=0.05)
    assert controller.project.timeline.transitions[0].kind == "crossfade"
    assert any(m.name == "Rire" for m in controller.project.markers)
    controller.undo()          # une seule étape
    assert controller.project.sequence(result["sequence_id"]) is None


PREMIERE_XML = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE xmeml>
<xmeml version="4">
<sequence id="sequence-1"><name>Vlog Premiere</name><duration>300</duration>
<rate><timebase>30</timebase><ntsc>TRUE</ntsc></rate>
<media><video><format><samplecharacteristics><width>1920</width><height>1080</height>
</samplecharacteristics></format>
<track>
 <clipitem id="clipitem-1"><name>A.mp4</name><enabled>TRUE</enabled>
  <rate><timebase>30</timebase><ntsc>TRUE</ntsc></rate>
  <start>0</start><end>-1</end><in>30</in><out>120</out>
  <file id="file-1"><name>A.mp4</name><pathurl>file://localhost/{a}</pathurl>
   <duration>360</duration><media><video><samplecharacteristics><width>3840</width>
   <height>2160</height></samplecharacteristics></video><audio><channelcount>2</channelcount>
   </audio></media></file>
  <filter><effect><name>Basic Motion</name><effectid>basic</effectid>
   <parameter authoringApp="PremierePro"><parameterid>scale</parameterid><value>50</value></parameter>
   <parameter><parameterid>center</parameterid><value><horiz>0.1</horiz><vert>0</vert></value></parameter>
  </effect></filter>
 </clipitem>
 <transitionitem><rate><timebase>30</timebase><ntsc>TRUE</ntsc></rate>
  <start>75</start><end>105</end><alignment>center</alignment>
  <effect><name>Cross Dissolve</name><effectid>Cross Dissolve</effectid></effect>
 </transitionitem>
 <clipitem id="clipitem-2"><name>perdu.mp4</name>
  <rate><timebase>30</timebase><ntsc>TRUE</ntsc></rate>
  <start>-1</start><end>150</end><in>0</in><out>60</out>
  <file id="file-2"><name>perdu.mp4</name><pathurl>file://localhost/D:/rushs/perdu.mp4</pathurl>
   <duration>600</duration><media><video><samplecharacteristics><width>1920</width>
   <height>1080</height></samplecharacteristics></video></media></file>
 </clipitem>
</track></video>
<audio>
 <track><clipitem id="clipitem-3"><name>A.mp4</name><start>0</start><end>90</end>
   <in>30</in><out>120</out><file id="file-1"/><sourcetrack><mediatype>audio</mediatype>
   <trackindex>1</trackindex></sourcetrack></clipitem></track>
 <track><clipitem id="clipitem-4"><name>A.mp4</name><start>0</start><end>90</end>
   <in>30</in><out>120</out><file id="file-1"/><sourcetrack><mediatype>audio</mediatype>
   <trackindex>2</trackindex></sourcetrack></clipitem></track>
 <track><clipitem id="clipitem-5"><name>musique.wav</name><start>0</start><end>150</end>
   <in>0</in><out>150</out>
   <file id="file-3"><name>musique.wav</name><pathurl>file://localhost/{music}</pathurl>
    <duration>300</duration><media><audio><channelcount>2</channelcount></audio></media></file>
   <filter><effect><name>Audio Levels</name><effectid>audiolevels</effectid>
    <parameter><parameterid>level</parameterid><value>0.5</value></parameter></effect></filter>
 </clipitem></track>
</audio></media>
<marker><name>Début</name><in>15</in><out>-1</out></marker>
</sequence></xmeml>"""


def test_premiere_xml_import(app, window, media, tmp_path):
    big = tmp_path / "A.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc2=s=3840x2160:r=30000/1001:d=12", "-f", "lavfi", "-i",
                    "sine=d=12", "-shortest", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
                    str(big)], check=True)
    xml = tmp_path / "premiere.xml"
    xml.write_text(PREMIERE_XML.format(a=str(big).replace("\\", "/"),
                                       music=str(media / "musique.wav").replace("\\", "/")),
                   encoding="utf-8")
    controller = window.controller
    controller.new_project()
    result = controller.import_interchange(str(xml))
    assert result and result["source_app"] == "premiere"
    assert result["missing"] == ["perdu.mp4"]          # gardé hors ligne
    assert result["transitions"] == 1
    settings = controller.project.settings
    assert (settings.width, settings.height) == (1920, 1080)
    assert (settings.fps_numerator, settings.fps_denominator) == (30000, 1001)
    timeline = controller.project.timeline
    videos = sorted((c for c in timeline.clips if timeline.is_video_track(c.track)),
                    key=lambda c: c.timeline_start_us)
    audios = [c for c in timeline.clips if not timeline.is_video_track(c.track)]
    assert len(videos) == 2 and len(audios) == 1          # stéréo L/R → son du plan
    first = videos[0]
    assert first.scale_percent == pytest.approx(100.0, abs=0.5)   # 50 % d'une 4K = tient
    assert first.position_x == pytest.approx(192.0, abs=1)
    assert not first.muted
    assert first.source_in_us == pytest.approx(1_001_000, abs=2_000)
    assert first.timeline_end_us == pytest.approx(videos[1].timeline_start_us, abs=40_000)
    assert audios[0].volume_db == pytest.approx(-6.02, abs=0.1)
    lost = controller.project.media[videos[1].media_id]
    assert lost.filename == "perdu.mp4" and not lost.is_online
    assert controller.missing_media_ids()
    assert controller.project.markers and controller.project.markers[0].name == "Début"


FCPXML = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE fcpxml>
<fcpxml version="1.9">
 <resources>
  <format id="r1" frameDuration="1/25s" width="1080" height="1920"/>
  <asset id="r2" name="A" start="0s" duration="12s" hasVideo="1" hasAudio="1" format="r1">
   <media-rep kind="original-media" src="file://{a}"/></asset>
  <asset id="r3" name="B" start="0s" duration="4s" hasVideo="1" hasAudio="1" format="r1">
   <media-rep kind="original-media" src="file://{b}"/></asset>
  <asset id="r4" name="musique" start="0s" duration="10s" hasVideo="0" hasAudio="1">
   <media-rep kind="original-media" src="file://{music}"/></asset>
 </resources>
 <library><event name="E"><project name="Short Resolve">
  <sequence format="r1" duration="8s">
   <spine>
    <asset-clip ref="r2" offset="0s" start="2s" duration="5s" name="A">
     <adjust-transform scale="1.5 1.5" position="0 0"/>
     <asset-clip ref="r4" lane="-1" offset="2s" start="0s" duration="6s" name="musique">
      <adjust-volume amount="-10dB"/></asset-clip>
     <asset-clip ref="r3" lane="1" offset="4s" start="1s" duration="1s" name="B"/>
    </asset-clip>
    <transition name="Cross Dissolve" offset="4.5s" duration="1s"/>
    <asset-clip ref="r3" offset="5s" start="0s" duration="3s" name="B"/>
   </spine>
   <marker start="1s" duration="1/25s" value="Hook"/>
  </sequence>
 </project></event></library>
</fcpxml>"""


def test_resolve_fcpxml_import(app, window, media, tmp_path):
    xml = tmp_path / "resolve.fcpxml"
    xml.write_text(FCPXML.format(a=str(media / "A.mp4").replace("\\", "/"),
                                 b=str(media / "B.mp4").replace("\\", "/"),
                                 music=str(media / "musique.wav").replace("\\", "/")),
                   encoding="utf-8")
    controller = window.controller
    controller.new_project()
    result = controller.import_interchange(str(xml))
    assert result and result["source_app"] == "resolve" and not result["missing"]
    settings = controller.project.settings
    assert (settings.width, settings.height) == (1080, 1920)
    timeline = controller.project.timeline
    v1 = sorted((c for c in timeline.clips if c.track == 0), key=lambda c: c.timeline_start_us)
    v2 = [c for c in timeline.clips if c.track == 1]
    audio = [c for c in timeline.clips if not timeline.is_video_track(c.track)]
    assert [(c.timeline_start_us, c.source_in_us) for c in v1] == [(0, 2_000_000),
                                                                    (5_000_000, 0)]
    assert v1[0].scale_percent == pytest.approx(150.0)
    assert len(v2) == 1 and v2[0].timeline_start_us == 2_000_000
    assert len(audio) == 1 and audio[0].timeline_start_us == 0
    assert audio[0].volume_db == pytest.approx(-10.0)
    assert result["transitions"] == 1
    assert controller.project.markers[0].name == "Hook"


def test_paths_and_rates():
    assert interchange.xml_rate(30000, 1001) == (30, True)
    assert interchange.rate_fraction(24, True) == (24000, 1001)
    url = interchange.path_to_url("C:/Mes vidéos/été.mp4")
    assert url.startswith("file://localhost/C:/") and "%20" in url
    assert interchange.url_to_path(url).replace("\\", "/") == "C:/Mes vidéos/été.mp4"
    assert interchange.url_to_path("file:///Users/moi/a%20b.mov") == "/Users/moi/a b.mov"


# -- best of ----------------------------------------------------------------------------------


def test_highlights_scoring_prefers_energy_laughs_and_markers():
    from cuvio.services import highlights

    levels = np.full(300, -35.0, np.float32)          # 30 s
    for start in range(0, 300, 40):                    # silences entre les phrases
        levels[start:start + 5] = -80.0
    levels[120:160] = -12.0                            # passage énergique (12-16 s)
    signals = highlights.Signals(duration_us=30_000_000, levels=levels,
                                 laughs=[(25.0, 27.0)], markers_us=[5_000_000])
    moments = highlights.score_moments(highlights.windows_from_audio(signals), signals)
    assert all(m.length_us <= highlights.MAX_WINDOW_US for m in moments)
    best = sorted(moments, key=lambda m: -m.score)[:3]
    covered = lambda t: any(m.start_us <= t < m.end_us for m in best)  # noqa: E731
    assert covered(14_000_000) and covered(26_000_000) and covered(5_000_000)
    chosen, remove = highlights.plan_highlights(signals, 12_000_000)
    kept = sum(m.length_us for m in chosen)
    assert 6_000_000 <= kept <= 14_000_000
    assert chosen == sorted(chosen, key=lambda m: m.start_us)
    removed = sum(b - a for a, b in remove)
    assert abs((30_000_000 - removed) - kept) < 200_000


def test_best_of_makes_a_new_sequence(app, window, media):
    from cuvio.ui import pro_tools

    controller, _ids = _project(app, window, media)
    source_id = controller.project.active_sequence_id
    total = controller.project.timeline.duration_us
    pro_tools.start_highlights(window, target_s=5, format_key="9:16", reframe=False,
                               use_laughs=False)
    assert _wait(app, lambda: getattr(window, "_pro_worker", None) is None
                 and controller.project.active_sequence_id != source_id, 90)
    settings = controller.project.settings
    assert (settings.width, settings.height) == (1080, 1920)
    duration = controller.project.timeline.duration_us
    assert 2_000_000 <= duration <= 8_000_000 < total
    chosen = window._last_highlights
    assert any(m.start_us <= 7_000_000 < m.end_us for m in chosen), [(m.start_us, m.end_us, m.score, m.reasons) for m in chosen]   # le passage fort
    slot = controller.project.sequence(source_id)
    assert slot is not None                                         # l'original reste


# -- recadrage automatique ----------------------------------------------------------------------


def test_reframe_follows_motion_and_faces(media):
    from types import SimpleNamespace

    from cuvio.core.models.clip import TimelineClip
    from cuvio.services import auto_reframe

    clip = TimelineClip(id="c", media_id="m", timeline_start_us=0, source_in_us=0,
                        source_out_us=3_000_000, track=0)
    path = media / "mouvement.mp4"
    item = SimpleNamespace(width=640, height=360, source_path=str(path), has_video=True,
                           is_image=False)

    class NoFaces:
        def detect(self, frame):
            return True, None

    track, method = auto_reframe.analyze_clip(clip, item, "ffmpeg",
                                              detector_factory=lambda w, h: NoFaces())
    assert method == "mouvement"
    start_x = track.point_at(200_000)[0]
    end_x = track.point_at(2_800_000)[0]
    assert end_x > start_x + 0.2                    # le cadre suit le carré vers la droite
    framing = auto_reframe.frame_clip(clip, item, track, 1080, 1920, method)
    assert framing.points[-1][1] < framing.points[0][1]   # image poussée vers la gauche

    class Faces:
        def detect(self, frame):
            return True, np.array([[400, 80, 60, 60, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0.9]],
                                  np.float32)

    track, method = auto_reframe.analyze_clip(clip, item, "ffmpeg",
                                              detector_factory=lambda w, h: Faces())
    assert method == "visage" and track.person
    x, _y = track.point_at(1_000_000)
    assert x == pytest.approx((400 + 30) / 320, abs=0.02)
    assert auto_reframe.needs_reframe(item, 1080, 1920)
    assert not auto_reframe.needs_reframe(item, 1920, 1080)


def test_auto_reframe_whole_edit_in_a_copy(app, window, media):
    from cuvio.engines.ai.subject_tracking import SubjectSample, SubjectTrack
    from cuvio.ui import pro_tools

    controller, _ids = _project(app, window, media, names=("mouvement.mp4",))
    source_id = controller.project.active_sequence_id

    def analyzer(clip, item):
        samples = (SubjectSample(clip.source_in_us, 0.1, 0.3, 0.1, 0.1),
                   SubjectSample(clip.source_out_us, 0.8, 0.3, 0.1, 0.1))
        return SubjectTrack("t", samples[0].time_us, samples, person=False), "mouvement"

    pro_tools.start_auto_reframe(window, format_key="9:16", copy=True, analyzer=analyzer)
    assert _wait(app, lambda: getattr(window, "_pro_worker", None) is None, 60)
    assert controller.project.active_sequence_id != source_id
    settings = controller.project.settings
    assert (settings.width, settings.height) == (1080, 1920)
    clip = controller.project.timeline.clips[0]
    keys = clip.property_keyframes.get("position_x") or []
    assert len(keys) >= 2 and keys[0].value > keys[-1].value
    controller.undo()
    assert not (controller.project.timeline.clips[0].property_keyframes.get("position_x") or [])


# -- démarrage immédiat de la lecture ---------------------------------------------------------


def test_playback_is_prepared_while_paused(app, window, media, monkeypatch):
    import cuvio.infrastructure.live_playback_backend as backend
    from PySide6.QtMultimedia import QAudioFormat

    audio_format = backend._new_audio_format(48000, 2, QAudioFormat.SampleFormat.Float)
    monkeypatch.setattr(backend, "_select_audio_output_format",
                        lambda output, rate: backend.AudioOutputChoice(
                            audio_format, 48000, 2, "f32", 4, True))
    controller, _ids = _project(app, window, media, names=("A.mp4",))
    window.show()                                   # l'image se peint pour démarrer
    engine = window.playback
    engine._cached_audio_choices.clear()
    engine.seek_timeline(2_000_000)
    assert _wait(app, lambda: engine._session is not None and engine._session.armed
                 and engine._session.audio_primed and engine._session.video_primed, 30)
    armed = engine._session
    engine.play()
    assert engine._session is armed                     # pas de nouveau FFmpeg
    assert _wait(app, lambda: armed.started, 5)
    engine.pause()
    assert engine._session is None
    assert _wait(app, lambda: engine._session is not None and engine._session.armed, 10)
    engine.seek_timeline(4_000_000)                     # saut : préparée à nouveau
    assert engine._session is None or engine._session.start_us == 4_000_000
    engine.pause()


def test_menu_commands(window):
    for command in ("file.export_xml", "file.import_xml", "sequence.highlights",
                    "sequence.auto_reframe"):
        assert window.commands.action(command) is not None


def test_claude_exchange_xml(app, window, media, tmp_path):
    _project(app, window, media)
    answers = []
    path = tmp_path / "claude.xml"
    window.claude_link.tools("exchange_xml", {"action": "export", "path": str(path),
                                              "target": "resolve"}, answers.append)
    assert _wait(app, lambda: answers)
    assert answers[0]["ok"], answers[0]
    assert "export pour resolve" in path.read_text(encoding="utf-8")
    answers.clear()
    window.claude_link.tools("exchange_xml", {"action": "import", "path": str(path)},
                             answers.append)
    assert _wait(app, lambda: answers)
    assert answers[0]["ok"], answers[0]
