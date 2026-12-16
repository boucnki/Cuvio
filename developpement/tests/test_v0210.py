"""Non-régression de la navigation, du montage long et de l’inspecteur."""
from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from cuvio.core.models import MediaAsset, Project, TimelineClip, TimelineTransition
from cuvio.services.live_preview_service import LivePreviewService
from cuvio.services.waveform_service import _pcm_peaks
from cuvio.ui.timeline_navigator import parse_position
from cuvio.ui.timeline_view import TimelineView


def project_at_cut(cut=907_833_333, path="proxy.mp4", kind="crossfade"):
    project = Project()
    project.settings.fps_numerator = 30
    end = cut + 8_000_000
    project.media["m"] = MediaAsset("m", str(path), Path(path).name, end, 160, 90, 30)
    project.timeline.clips = [TimelineClip("a", "m", 0, 0, cut),
                              TimelineClip("b", "m", cut, cut, end)]
    project.timeline.transitions = [TimelineTransition("t", kind, "a", "b", 800_000, "center")]
    return project


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.mark.parametrize("value,expected", [
    ("1:30", 90_000_000), ("90,4", 90_400_000), ("02:15:04.051", 8_104_051_000),
    (" 0 ", 0), ("1:62", None), ("00:60:00", None), ("12.4.3", None),
    ("-2", None), ("inf", None), ("", None), ("0:01,001", 1_001_000),
])
def test_timecode(value, expected):
    assert parse_position(value) == expected


@pytest.mark.parametrize("offset,span,normal", [
    (0, 3_000_000, ["b"]), (100_000, 1_000_000, ["b"]),
    (-200_000, 33_333, ["a"]), (-200_000, 800_000, ["a", "b"]),
])
def test_long_transition_keeps_handles_without_decoding_from_zero(offset, span, normal):
    from cuvio.core.transitions import transition_input_specs

    service = LivePreviewService()
    project = project_at_cut()
    snapshot = project.to_dict()
    start = 907_833_333 + offset
    sliced = service.slice_project(project, start, start + span)
    assert len(sliced.timeline.clips) == 2  # métadonnées des deux poignées
    assert len(list(transition_input_specs(sliced))) == 2
    plans = service._video_input_plans(sliced, span)
    assert sorted(key for plan in plans for key in plan.clip_ids) == normal
    assert min(plan.source_start_us for plan in plans) >= start - 1
    assert project.to_dict() == snapshot


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg nécessaire")
@pytest.mark.parametrize("kind", ["crossfade", "mv_zoom_punch", "mv_spin_blur"])
def test_real_preview_from_middle_of_transition(tmp_path, kind):
    path = tmp_path / "source.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                    "testsrc2=s=160x90:r=30:d=10", "-c:v", "libx264", "-preset", "ultrafast",
                    "-threads", "2", str(path)], check=True)
    service = LivePreviewService()
    project = project_at_cut(2_000_000, path, kind)
    cmd = service.build_video_command(project, 2_000_000, end_us=2_500_000,
                                      hardware_decode=False, pixel_format="rgba")
    try:
        args = cmd.command
        assert min(float(args[i + 1]) for i, t in enumerate(args) if t == "-ss") >= 1.59
        assert "nullsink" not in cmd.filter_script_path.read_text()
        result = subprocess.run(args[:-1] + ["-frames:v", "4", args[-1]],
                                capture_output=True, timeout=30)
        assert result.returncode == 0, result.stderr
        assert len(result.stdout) == cmd.frame_size * 4
        assert np.frombuffer(result.stdout, dtype=np.uint8).reshape(-1, 4)[:, :3].mean() > 5
    finally:
        cmd.filter_script_path.unlink(missing_ok=True)


def test_waveform_bounds_and_sign():
    pcm = np.array([-32768, 0, -8192, 16384, 0, 0], dtype="<i2")
    assert _pcm_peaks(pcm.tobytes(), 2) == [1, 0.5, 0]


def test_wheel_zoom_and_pan_do_not_seek_or_change_selection(app):
    view = TimelineView()
    view.resize(910, 260)
    view.show()
    project = project_at_cut()
    view.set_project(project)
    view.select_clip_ids(["a"])
    view.set_position(10_000_000)
    view.pan_to_time(120_000_000)
    app.processEvents()
    bar = view.horizontalScrollBar()
    old = (bar.value() + 215) / view.pixels_per_second
    for _ in range(3):
        event = QWheelEvent(QPointF(215, 54), QPointF(215, 54), QPoint(), QPoint(0, 120),
                            Qt.MouseButton.NoButton, Qt.KeyboardModifier.ControlModifier,
                            Qt.ScrollPhase.ScrollUpdate, False)
        view.wheelEvent(event)
    # Une machine occupée peut livrer le timer de regroupement après 70 ms.
    wait_until(lambda: not view._wheel_zoom.isActive())
    assert view.pixels_per_second == pytest.approx(90 * 1.2 ** 3)
    assert abs((bar.value() + 215) / view.pixels_per_second - old) < 0.01
    x = bar.value()
    QTest.mousePress(view.viewport(), Qt.MouseButton.MiddleButton, pos=QPoint(160, 60))
    QTest.mouseMove(view.viewport(), QPoint(100, 60))
    QTest.mouseRelease(view.viewport(), Qt.MouseButton.MiddleButton, pos=QPoint(100, 60))
    assert bar.value() == x + 60
    assert view.selected_clip_ids == ["a"] and view.position_us == 10_000_000
    view.close()
    view.deleteLater()


def test_no_scene_rebuild_on_audio_or_visual_change(app):
    view = TimelineView()
    p = project_at_cut()
    view.set_project(p)
    clip = view._clip_item("a")
    view.set_waveform("m", [0.1, 0.2])
    assert view._clip_item("a") is clip
    p.timeline.clips[0].volume_db = 6
    view.set_project(p)
    assert view._clip_item("a") is clip
    p.timeline.clips[0].speed_percent = 200
    view.set_project(p)
    assert view._clip_item("a") is not clip
    view.deleteLater()


def wait_until(predicate):
    until = time.monotonic() + 10
    while not predicate() and time.monotonic() < until:
        QTest.qWait(12)
    assert predicate()


@pytest.fixture
def window(app, tmp_path, monkeypatch):
    from cuvio.ui.main_window import MainWindow
    monkeypatch.setenv("CUVIO_NO_TOUR", "1")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(MainWindow, "_offer_recovery", lambda self: None)
    win = MainWindow()
    win.resize(1280, 720)
    win.show()
    QTest.qWait(30)
    yield win
    win.controller._set_dirty(False)
    win.close()
    win.deleteLater()
    QTest.qWait(20)


def test_unique_title_editor_draft_edit_restore_and_ai(window):
    win = window
    assert win.text_widget is win.inspector_widget.title_page
    assert win.sidebar_tabs.indexOf(win.text_widget) < 0
    win._activate_text_tool()
    page = win.text_widget
    assert win.inspector_tabs.currentWidget() is page
    page.text_input.setPlainText("Essai")
    page.add_button.click()
    assert len(win.controller.project.timeline.title_clips) == 1
    title = win.controller.project.timeline.title_clips[0]
    assert title.text == "Essai"
    page.text_input.setPlainText("Nouveau texte")
    page.new_button.click()
    assert title.text == "Nouveau texte"
    assert not page.title_id
    page.text_input.setPlainText("Brouillon")
    win.timeline_panel.view.select_title(title.id)
    assert page.text_input.toPlainText() == "Nouveau texte"
    assert win.inspector_tabs.currentWidget() is page
    win.timeline_panel.view.select_title(None)
    assert page.text_input.toPlainText() == "Brouillon"
    win.sidebar_tabs.setCurrentWidget(win.ai_tab)
    ai = win.ai_panel
    ai.categories.button(1).click()
    assert ai.voice_section.header.isVisible()
    assert ai.scene_section.header.isHidden()
    ai.silence_section.header.click()
    assert ai.current_tool() is ai.silence_section and not ai.filters.isVisible()
    ai.silence_section.back_button.click()
    assert ai.current_tool() is None and ai.filters.isVisible()


def test_async_import_undo_cancel_and_project_change(window, tmp_path, monkeypatch):
    from cuvio.infrastructure.ffprobe_service import FFprobeService
    import threading

    thread_ids = []
    def probe(self, path):
        thread_ids.append(threading.get_ident())
        return MediaAsset("id", str(path), Path(path).name, 12_000_000, 0, 0, 25,
                          has_video=False, has_audio=True)

    monkeypatch.setattr(FFprobeService, "probe", probe)
    p = str(tmp_path / "test.wav")
    window._start_media_import([p, p])
    wait_until(lambda: window._import_job is None)
    assert list(window.controller.project.media) == ["id"]
    assert len(thread_ids) == 1 and thread_ids[0] != threading.get_ident()
    window.controller.undo()
    assert not window.controller.project.media
    window._start_media_import([p])
    window._import_job.cancelled.set()
    wait_until(lambda: window._import_job is None)
    assert not window.controller.project.media
    window._start_media_import([p])
    window.controller.new_project()
    wait_until(lambda: window._import_job is None)
    assert not window.controller.project.media


def test_ai_guards_against_trimmed_shot(window):
    ai = window.ai_panel
    p = project_at_cut()
    ai.set_selection(p, ["a"])
    result = SimpleNamespace(clip_id="a", media_id="m", source_in_us=0,
                             timeline_start_us=0, clip_duration_us=907_833_333)
    assert ai._result_matches(result)
    p.timeline.clips[0].source_in_us = 100_000
    assert not ai._result_matches(result)
    ai.set_analysis_result(result)
    assert ai._result is None


def test_navigator_band_is_hidden_time_entry_stays(window):
    p = project_at_cut()
    panel = window.timeline_panel
    panel.set_project(p)
    nav = panel.navigator
    assert nav.overview.isHidden()
    received = []
    panel.seekRequested.disconnect()
    panel.seekRequested.connect(received.append)
    nav.time.setFocus()
    nav.time.setText("1:30")
    QTest.keyClick(nav.time, Qt.Key.Key_Return)
    assert received[-1] == 90_000_000


def _old_navigator_click_drag_and_time_entry(window):
    p = project_at_cut()
    panel = window.timeline_panel
    panel.set_project(p)
    panel.view.set_pixels_per_second(90)
    nav = panel.navigator
    overview = nav.overview
    received = []
    panel.seekRequested.disconnect()
    panel.seekRequested.connect(received.append)
    QTest.qWait(20)
    middle = QPoint(overview.width() // 2, 12)
    QTest.mouseClick(overview, Qt.MouseButton.LeftButton, pos=middle)
    assert len(received) == 1
    assert received[0] == pytest.approx(p.timeline.duration_us / 2, abs=2_000_000)
    x = panel.view.horizontalScrollBar().value()
    QTest.mousePress(overview, Qt.MouseButton.LeftButton, pos=middle)
    QTest.mouseMove(overview, middle + QPoint(40, 0))
    QTest.mouseRelease(overview, Qt.MouseButton.LeftButton, pos=middle + QPoint(40, 0))
    assert panel.view.horizontalScrollBar().value() > x
    assert len(received) == 1
    nav.time.setFocus()
    nav.time.setText("1:30")
    QTest.keyClick(nav.time, Qt.Key.Key_Return)
    assert received[-1] == 90_000_000


def test_cutout_settings_stay_with_the_original_clip(window):
    ai = window.ai_panel
    project = project_at_cut()
    for c in project.timeline.clips:
        c.subject_mode = "flou"
        c.subject_key = "source_" + c.id
    ai.set_selection(project, ["a"])
    changes = []
    ai.cutoutChangeRequested.disconnect()
    ai.cutoutChangeRequested.connect(lambda key, data: changes.append((key, data)))
    ai.cutout_blur.setValue(73)
    ai.set_selection(project, ["b"])
    assert not ai._cutout_timer.isActive()
    assert len(changes) == 1
    assert changes[0][0] == "a" and changes[0][1]["subject_blur"] == 73
    ai.cutout_blur.setValue(22)
    ai.set_selection(project_at_cut(), ["b"])
    assert not ai._cutout_timer.isActive() and len(changes) == 1


def test_hidden_media_is_never_added(window):
    panel = window.media_widget
    panel.set_media({key: MediaAsset(key, name, name, 5_000_000, 160, 90, 30)
                     for key, name in (("x", "Paris.mp4"), ("y", "Dijon.mp4"))})
    panel.list_widget.setCurrentRow(0)
    key = panel.selected_media_id
    assert key
    panel.search.setText("autre")
    assert panel.selected_media_id is None and not panel.add_button.isEnabled()
    panel.search.setText("dIjOn")
    assert panel._items_by_id["x"].isHidden() and not panel._items_by_id["y"].isHidden()


def test_paused_ruler_does_not_jump_when_clicked_at_right_edge(app):
    view = TimelineView()
    view.resize(910, 260)
    view.show()
    view.set_project(project_at_cut())
    view.pan_to_time(120_000_000)
    app.processEvents()
    bar = view.horizontalScrollBar()
    x = bar.value()
    time_us = round((x + view.viewport().width() * 0.94) * 1_000_000 / view.pixels_per_second)
    view.set_position(time_us)
    assert bar.value() == x
    view.set_playing(True)
    view.set_position(time_us + 50_000)
    assert bar.value() > x
    view.close()
    view.deleteLater()


def test_segment_invalidation_limited_to_overlapping_subtitles():
    from cuvio.core.models import SubtitleCue
    from cuvio.services.render_cache import segment_signature, segment_at
    p = project_at_cut()
    p.subtitles = [SubtitleCue(0, 2_000_000, "Avant"), SubtitleCue(2_000_000, 3_900_000, "Ici"),
                   SubtitleCue(4_000_000, 5_000_000, "Après")]
    service = LivePreviewService()
    seg = segment_at(1, p.timeline.duration_us, 30, 1)
    sliced = service.slice_project(p, seg.start_us, seg.end_us)
    assert [cue.text for cue in sliced.subtitles] == ["Ici"]
    assert sliced.subtitles[0] is not p.subtitles[1]
    key = segment_signature(service, p, seg, {})
    p.subtitles[2].text = "Plus tard"
    assert key == segment_signature(service, p, seg, {})
    p.subtitles[1].text = "Maintenant"
    assert key != segment_signature(service, p, seg, {})


def test_double_click_edits_title_in_the_viewer(app):
    """V0.21.2 : double-clic sur un titre dans le lecteur = saisie sur place."""

    from cuvio.core.models import Project, TitleStyle
    from cuvio.engines.timeline_engine import TimelineEngine
    from cuvio.ui.video_monitor import FrameCanvas

    project = Project()
    title = TimelineEngine(project.timeline).insert_title(
        "Votre texte", 0, 2_000_000, style=TitleStyle(font_family="DejaVu Sans", font_size_px=96))
    canvas = FrameCanvas()
    canvas.resize(960, 540)
    canvas.show()
    canvas.set_frame(bytes(480 * 270 * 3), 480, 270)
    canvas.set_context(project, None, 500_000, title_id=None)
    geometry = canvas._title_geometry(title)
    assert geometry is not None
    edits = []
    canvas.titleTextEdited.connect(lambda tid, text: edits.append((tid, text)))
    point = geometry["center"].toPoint()
    QTest.mouseDClick(canvas, Qt.MouseButton.LeftButton, pos=point)
    state = canvas._title_text_editor
    assert state is not None
    editor = state[2]
    assert editor.toPlainText() == "Votre texte"
    editor.setPlainText("Bonjour")
    QTest.keyClick(editor, Qt.Key.Key_Return)
    assert edits == [(title.id, "Bonjour")]
    assert canvas._title_text_editor is None
    # Échap annule
    canvas.start_title_text_edit(title)
    canvas._title_text_editor[2].setPlainText("Perdu")
    QTest.keyClick(canvas._title_text_editor[2], Qt.Key.Key_Escape)
    assert edits == [(title.id, "Bonjour")]
    canvas.close()


def test_monitor_text_edit_reaches_the_project(window):
    c = window.controller
    c.new_project()
    tid = c.add_title_at("Votre texte", 0)
    window.monitor.titleTextEdited.emit(tid, "Salut")
    title = next(t for t in c.project.timeline.title_clips if t.id == tid)
    assert title.text == "Salut"
