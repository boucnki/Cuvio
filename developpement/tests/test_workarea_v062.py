"""V0.6.2 — work area (A / Z / clear), export of it, vertical track zoom."""
from __future__ import annotations

import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from cuvio.core.models import Project, Timeline
from cuvio.core.timeline_layout import MIN_TRACK_ZOOM_PERCENT, track_zoom_for_height

APP = QApplication.instance() or QApplication([])


def timeline(seconds=10) -> Timeline:
    p = Project()
    from cuvio.core.models import MediaAsset, TimelineClip
    p.media = {"m": MediaAsset(id="m", source_path="/x.mp4", filename="x.mp4",
                               duration_us=seconds * 1_000_000, width=320, height=180,
                               fps_numerator=30, fps_denominator=1, video_codec="h264",
                               has_audio=True)}
    p.timeline.clips = [TimelineClip(id="c", media_id="m", timeline_start_us=0,
                                     source_in_us=0, source_out_us=seconds * 1_000_000,
                                     track=0)]
    return p


class ModelTests(unittest.TestCase):
    def test_area_defaults_and_bounds(self):
        p = timeline()
        t = p.timeline
        self.assertIsNone(t.work_area)
        t.work_start_us = 2_000_000
        self.assertEqual(t.work_area, (2_000_000, 10_000_000))
        t.work_end_us = 99_000_000  # past the end after edits: clamped
        self.assertEqual(t.work_area, (2_000_000, 10_000_000))
        t.work_start_us, t.work_end_us = None, 4_000_000
        self.assertEqual(t.work_area, (0, 4_000_000))

    def test_roundtrip_and_old_projects(self):
        p = timeline()
        p.timeline.work_start_us, p.timeline.work_end_us = 1_000_000, 3_000_000
        back = Project.from_dict(p.to_dict())
        self.assertEqual(back.timeline.work_area, (1_000_000, 3_000_000))
        data = timeline().to_dict()
        self.assertNotIn("work_start_us", data["timeline"] if "timeline" in data else data)
        self.assertIsNone(Project.from_dict(data).timeline.work_area)


class ControllerTests(unittest.TestCase):
    def setUp(self):
        from cuvio.controllers.app_controller import AppController
        self.c = AppController.__new__(AppController)
        # Minimal stand-in for the history/dirty machinery.
        self.c.project = timeline()
        self.c._snapshot = lambda: __import__("copy").deepcopy(self.c.project.to_dict())
        self.c._record_history = lambda *a: None
        self.c._mark_dirty = lambda: None
        self.c.timelineChanged = mock.MagicMock()
        self.c.projectChanged = mock.MagicMock()
        self.c.statusMessage = mock.MagicMock()

    def test_a_then_z_then_clear(self):
        c, t = self.c, self.c.project.timeline
        self.assertTrue(c.set_work_area(start_us=2_000_000))
        self.assertTrue(c.set_work_area(end_us=6_000_000))
        self.assertEqual(t.work_area, (2_000_000, 6_000_000))
        # A after the end drops the end; Z before the start drops the start.
        c.set_work_area(start_us=7_000_000)
        self.assertEqual((t.work_start_us, t.work_end_us), (7_000_000, None))
        c.set_work_area(end_us=1_000_000)
        self.assertEqual((t.work_start_us, t.work_end_us), (None, 1_000_000))
        self.assertFalse(c.set_work_area(end_us=1_000_000))  # unchanged
        self.assertTrue(c.set_work_area(clear=True))
        self.assertIsNone(t.work_area)


class UiTests(unittest.TestCase):
    def test_export_dialog_uses_the_area(self):
        from cuvio.ui.export_dialog import ExportDialog
        p = timeline()
        p.timeline.work_start_us, p.timeline.work_end_us = 2_000_000, 5_000_000
        d = ExportDialog(mock.MagicMock(), p, None, work_area=p.timeline.work_area)
        self.assertTrue(d.part_work.isChecked())
        self.assertEqual(d._range(), (2_000_000, 5_000_000))
        self.assertEqual(d.current_settings().duration_us(p), 3_000_000)
        d2 = ExportDialog(mock.MagicMock(), p, None)
        self.assertTrue(d2.part_all.isChecked())
        self.assertTrue(d2.part_work.isHidden())

    def test_vertical_zoom_reaches_small_tracks(self):
        from cuvio.ui.timeline_view import TimelinePanel
        self.assertLessEqual(MIN_TRACK_ZOOM_PERCENT, 30)
        self.assertEqual(track_zoom_for_height(100, 10), MIN_TRACK_ZOOM_PERCENT)
        panel = TimelinePanel()
        panel.set_project(timeline())
        panel.resize(900, 300)
        panel.track_zoom_vslider.setValue(30)
        self.assertEqual(panel.view.track_zoom_percent, 30)
        self.assertEqual(panel.track_zoom_slider.value(), 30)
        panel.view.set_position(1_000_000)
        panel.grab()  # paints ruler + (no area) without error
        panel.project.timeline.work_start_us = 1_000_000
        panel.view.rebuild()
        panel.grab()


if __name__ == "__main__":
    unittest.main()
