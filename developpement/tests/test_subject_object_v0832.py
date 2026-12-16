"""V0.8.3.2 : suivi d'objet/main, décalage des horodatages, point suivi."""
import unittest

from cuvio.engines.ai import subject_tracking as st
from cuvio.services.face_blur_service import analysis_time_skew_us
from cuvio.services.subject_tracking_service import FACE_MIN_RATIO


def track(person):
    s = tuple(st.SubjectSample(i * 100_000, 0.2 + 0.01 * i, 0.3, 0.2, 0.4) for i in range(5))
    return st.SubjectTrack(key="k", ref_time_us=0, samples=s, person=person,
                           focus_x=0.5, focus_y=0.25)


class V0832(unittest.TestCase):
    def test_skew(self):
        self.assertEqual(analysis_time_skew_us(10, 30), 33_333)
        self.assertEqual(analysis_time_skew_us(10, 10), 0)
        self.assertEqual(analysis_time_skew_us(0, 30), 0)

    def test_no_lead(self):
        self.assertEqual(st.TRACKER_LEAD_US, 0)

    def test_point_at_object_is_centre(self):
        t = track(False)
        px, py = t.point_at(0)
        self.assertAlmostEqual(px, 0.3)
        self.assertAlmostEqual(py, 0.5)

    def test_point_at_person_is_face(self):
        t = track(True)
        px, py = t.point_at(0)
        self.assertAlmostEqual(px, 0.3)
        self.assertAlmostEqual(py, 0.4)

    def test_face_ratio(self):
        self.assertAlmostEqual(FACE_MIN_RATIO, 0.2)


class RectVisibility(unittest.TestCase):
    def test_flag_and_panel_checkbox(self):
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        from cuvio.ui.video_monitor import FrameCanvas
        from cuvio.ui.ai_panel import AIPanelWidget as AIPanel
        canvas = FrameCanvas()
        self.assertTrue(canvas._subject_rect_visible)
        canvas.set_subject_rect_visible(False)
        self.assertFalse(canvas._subject_rect_visible)
        panel = AIPanel()
        self.assertTrue(panel.subject_show_rect.isChecked())
        seen = []
        panel.subjectRectVisibleChanged.connect(seen.append)
        panel.subject_show_rect.setChecked(False)
        self.assertEqual(seen, [False])
        del app


if __name__ == "__main__":
    unittest.main()
