"""V0.7.0 — track headers stay in front of their lanes when zooming vertically."""
from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from cuvio.core.models import Project

APP = QApplication.instance() or QApplication([])


class HeaderAlignmentTests(unittest.TestCase):
    def _aligned(self, panel):
        APP.processEvents()
        self.assertEqual(panel.track_controls_scroll.verticalScrollBar().value(),
                         panel.view.verticalScrollBar().value())

    def test_zoom_in_out_while_scrolled(self):
        from cuvio.ui.timeline_view import TimelinePanel

        p = Project()
        p.timeline.video_track_count, p.timeline.audio_track_count = 2, 1
        panel = TimelinePanel()
        panel.resize(900, 260)
        panel.set_project(p)
        panel.show()
        APP.processEvents()
        for start in (125, 100, 80):
            panel.track_zoom_vslider.setValue(start)
            APP.processEvents()
            bar = panel.view.verticalScrollBar()
            bar.setValue(bar.maximum())
            self._aligned(panel)
            for value in (30, 55, 125, 70, 30):
                panel.track_zoom_vslider.setValue(value)
                self._aligned(panel)
                bar.setValue(bar.maximum())
                self._aligned(panel)


if __name__ == "__main__":
    unittest.main()
