"""V0.23.2 : import sans plans qui se chevauchent (et séquences abîmées réparées),
lecture des .prproj par les liens, recadrage « scène entière »."""

import gzip
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from prproj_fixture import write_prproj  # noqa: E402

from cuvio.services import interchange  # noqa: E402


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def window(app):
    os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="cd0232-")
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
    folder = tmp_path_factory.mktemp("rushs232")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc2=s=320x240:r=25:d=10", "-f", "lavfi", "-i", "sine=f=440:d=10",
                    "-shortest", "-pix_fmt", "yuv420p", "-c:a", "aac", str(folder / "A.mp4")],
                   check=True)
    # un plan vertical : deux carrés qui bougent, l'un en haut, l'autre en bas
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "color=c=black:s=180x320:r=25:d=4", "-f", "lavfi", "-i",
                    "color=c=white:s=30x30:r=25:d=4", "-filter_complex",
                    "[0][1]overlay=x='20+t*20':y=60[a];[a][1]overlay=x='130-t*20':y=230",
                    "-pix_fmt", "yuv420p", str(folder / "vertical.mp4")], check=True)
    return folder


# -- chevauchements ----------------------------------------------------------------------------


def _clip(cid, start, length, track=0, speed=100.0):
    from cuvio.core.models.clip import TimelineClip

    clip = TimelineClip(id=cid, media_id="m", timeline_start_us=start, source_in_us=0,
                        source_out_us=int(length * speed / 100), track=track)
    clip.speed_percent = speed
    return clip


def test_repair_overlaps():
    from cuvio.core.models.timeline import Timeline
    from cuvio.core.timeline_repair import repair_overlaps

    timeline = Timeline()
    a = _clip("a", 0, 2_000_001)                     # 1 µs de trop (arrondi)
    b = _clip("b", 2_000_000, 2_000_000)
    c = _clip("c", 3_000_000, 3_000_000)              # grand chevauchement avec b
    voice = _clip("v", 0, 5_000_000, track=2)
    voice2 = _clip("w", 2_000_000, 2_000_000, track=2)  # gros chevauchement en audio
    timeline.clips[:] = [a, b, c, voice, voice2]
    notes = repair_overlaps(timeline)
    assert notes
    assert a.timeline_end_us <= b.timeline_start_us and a.duration_us >= 1_999_000
    assert c.track != 0 and timeline.is_video_track(c.track)       # passé sur V2
    assert c.timeline_start_us == 3_000_000                         # sans décalage
    assert voice2.track != 2 and not timeline.is_video_track(voice2.track)
    for track in {x.track for x in timeline.clips}:
        on = sorted((x for x in timeline.clips if x.track == track),
                    key=lambda x: x.timeline_start_us)
        assert all(p.timeline_end_us <= n.timeline_start_us for p, n in zip(on, on[1:]))
    assert repair_overlaps(timeline) == []


def test_import_never_overlaps(app, window, media):
    controller = window.controller
    controller.new_project()
    path = str(media / "A.mp4")
    imported = interchange.ImportedTimeline(name="Rapide", width=1920, height=1080, fps=(30, 1))
    # 1500 % (Cuvio plafonne à 1000 %) : avant, le plan débordait sur le suivant
    imported.clips = [
        interchange.ImportedClip(path=path, kind="video", track=1, start_us=0,
                                 end_us=500_000, in_us=0, out_us=7_500_000, speed=1500.0),
        interchange.ImportedClip(path=path, kind="video", track=1, start_us=500_000,
                                 end_us=2_633_333, in_us=1_000_000, out_us=3_133_333),
        interchange.ImportedClip(path=path, kind="video", track=1, start_us=2_633_333,
                                 end_us=4_000_000, in_us=1_234_567, out_us=2_601_234,
                                 speed=100.07),
    ]
    original = interchange.read_timeline
    interchange.read_timeline = lambda *_a, **_k: imported
    errors = []
    controller.errorOccurred.connect(errors.append)
    try:
        result = controller.import_interchange("projet.xml")
    finally:
        interchange.read_timeline = original
        controller.errorOccurred.disconnect(errors.append)
    assert result, errors
    clips = sorted(controller.project.timeline.clips, key=lambda c: c.timeline_start_us)
    assert len(clips) == 3
    assert all(p.timeline_end_us <= n.timeline_start_us for p, n in zip(clips, clips[1:]))
    assert clips[1].timeline_start_us == 500_000 and clips[2].timeline_start_us == 2_633_333


def test_failed_import_leaves_the_project_as_it_was(app, window, media, monkeypatch):
    from cuvio.core.exceptions import TimelineError

    controller = window.controller
    controller.new_project()
    sequences = len(controller.project.sequences)
    path = write_prproj(Path(tempfile.mkdtemp()) / "p.prproj", str(media / "A.mp4"))

    def broken(*_args, **_kwargs):
        raise TimelineError("Deux clips se chevauchent sur la piste V1")

    monkeypatch.setattr(interchange, "build_timeline", broken)
    errors = []
    controller.errorOccurred.connect(errors.append)
    try:
        assert controller.import_interchange(str(path)) is None
    finally:
        controller.errorOccurred.disconnect(errors.append)
    assert errors and "Import impossible" in errors[-1]
    assert len(controller.project.sequences) == sequences
    assert not controller.project.media and not controller.project.timeline.clips


def test_a_damaged_sequence_is_repaired_when_opened(app, window, media):
    controller = window.controller
    controller.new_project()
    controller.import_media([str(media / "A.mp4")])
    assert _wait(app, lambda: len(controller.project.media) == 1)
    media_id = next(iter(controller.project.media))
    controller.add_media_to_timeline(media_id)
    assert _wait(app, lambda: controller.project.timeline.clips)
    first = controller.project.timeline.clips[0]
    second = _clip("deux", first.timeline_end_us - 1, 2_000_000)
    second.media_id = media_id
    controller.project.timeline.clips.append(second)     # comme le projet de Clément
    messages = []
    controller.statusMessage.connect(messages.append)
    try:
        controller._attach_project()
    finally:
        controller.statusMessage.disconnect(messages.append)
    assert first.timeline_end_us <= second.timeline_start_us
    assert any("Séquence réparée" in m for m in messages)


# -- .prproj -----------------------------------------------------------------------------------


def _rewrite(path: Path, *pairs) -> Path:
    text = gzip.decompress(path.read_bytes()).decode("utf-8")
    for old, new in pairs:
        assert old in text, old
        text = text.replace(old, new)
    path.write_bytes(gzip.compress(text.encode("utf-8")))
    return path


def test_prproj_read_by_following_links(media, tmp_path):
    """Une autre version de Premiere range les choses autrement : sans GUID de type de
    piste, média cité un cran plus loin, élément de piste emballé différemment."""

    path = write_prproj(tmp_path / "autre.prproj", str(media / "A.mp4"))
    _rewrite(path,
             ("<First>228cda18-3625-4d2d-951e-348879e4ed93</First>", "<First>x</First>"),
             ('<MediaSource Version="4">\n  <Media ObjectURef="m-1"/></MediaSource></VideoMediaSource>',
              '<MediaSource Version="4"><Content><Item><Media ObjectURef="m-1"/></Item>'
              '</Content></MediaSource></VideoMediaSource>'),
             ("<ClipTrackItem Version=\"8\">\n  <TrackItem Version=\"4\">",
              "<ClipTrackItem Version=\"8\"><ComponentOwner Version=\"1\"/>\n  <TrackItem Version=\"4\">"))
    found = interchange.read_prproj(path)
    montage = next(t for t in found if t.name == "Montage")
    video = [c for c in montage.clips if c.kind == "video"]
    assert len(video) == 2 and video[0].path == str(media / "A.mp4")
    assert (montage.width, montage.height) == (1080, 1920)


def test_prproj_without_media_says_why(tmp_path):
    path = write_prproj(tmp_path / "imbrique.prproj", "C:/x.mp4", second_sequence=False)
    _rewrite(path, ("<ActualMediaFilePath>C:/x.mp4</ActualMediaFilePath>", ""),
             ("<FilePath>C:/x.mp4</FilePath>", ""))
    with pytest.raises(interchange.InterchangeError) as info:
        interchange.read_prproj(path)
    assert "sans fichier" in str(info.value) and "Final Cut Pro XML" in str(info.value)


# -- recadrage « scène entière » -------------------------------------------------------------------


def test_scene_framing_zooms_only_as_needed():
    from cuvio.core.models.clip import TimelineClip
    from cuvio.engines.ai.subject_tracking import cover_scale_percent
    from cuvio.services import auto_reframe

    clip = TimelineClip(id="c", media_id="m", timeline_start_us=0, source_in_us=0,
                        source_out_us=4_000_000, track=0)
    vertical = SimpleNamespace(width=1080, height=1920)
    cover = cover_scale_percent(clip, vertical, 1920, 1080)
    # un visage au milieu de l'image verticale (9:16 → 16:9)
    scan = auto_reframe.Scan(
        faces=[(t, [(0.4, 0.3, 0.2, 0.11)]) for t in range(0, 4_000_000, 250_000)], motion=[])
    boxes, method = auto_reframe.scene_boxes(scan)
    framing = auto_reframe.frame_scene(clip, vertical, boxes, 1920, 1080, method)
    assert method == "visage"
    assert 100 < framing.scale_percent < cover * 0.75          # nettement moins zoomé
    assert framing.blur                                          # bords : fond flou
    subject_track, _m = auto_reframe.subject_from_scan(scan)
    subject = auto_reframe.frame_clip(clip, vertical, subject_track, 1920, 1080, "visage")
    assert subject.scale_percent >= cover * 0.99                # l'ancien mode remplissait
    # deux personnes aux deux bords : on voit les deux
    wide = auto_reframe.Scan(
        faces=[(t, [(0.05, 0.3, 0.15, 0.08), (0.8, 0.32, 0.15, 0.08)])
               for t in range(0, 4_000_000, 250_000)], motion=[])
    boxes, _m = auto_reframe.scene_boxes(wide)
    both = auto_reframe.frame_scene(clip, vertical, boxes, 1920, 1080, "visage")
    assert 1080 * 1080 / 1920 * both.scale_percent / 100 <= 1920   # toute la largeur
    # rien vu : le gros de l'image, centré
    empty = auto_reframe.frame_scene(clip, vertical, [], 1920, 1080, "centre")
    assert 100 <= empty.scale_percent < cover and all(abs(x) < 1 for _t, x, _y in empty.points)


def test_scene_reframe_of_a_vertical_edit(app, window, media):
    from cuvio.ui import pro_tools

    controller = window.controller
    controller.new_project()
    controller.import_media([str(media / "vertical.mp4")])
    assert _wait(app, lambda: len(controller.project.media) == 1)
    controller.add_media_to_timeline(next(iter(controller.project.media)))
    assert _wait(app, lambda: controller.project.timeline.clips)
    source_id = controller.project.active_sequence_id
    pro_tools.start_auto_reframe(window, format_key="16:9", copy=True)
    assert _wait(app, lambda: getattr(window, "_pro_worker", None) is None
                 and controller.project.active_sequence_id != source_id, 90)
    assert _wait(app, lambda: getattr(window, "_pro_worker", None) is None, 90)
    settings = controller.project.settings
    assert (settings.width, settings.height) == (1920, 1080)
    clip = controller.project.timeline.clips[0]
    from cuvio.engines.ai.subject_tracking import cover_scale_percent

    media_item = controller.project.media[clip.media_id]
    assert clip.scale_percent < cover_scale_percent(clip, media_item, 1920, 1080) * 0.8
    assert any(e.kind == "fond_flou" for e in clip.effects)


def test_reframe_dialog_offers_both_modes(app, window):
    from cuvio.ui.pro_tools import ReframeDialog

    dialog = ReframeDialog(window)
    assert dialog.mode == "scene"
    dialog.mode_combo.setCurrentIndex(1)
    assert dialog.mode == "sujet"
    dialog.deleteLater()
