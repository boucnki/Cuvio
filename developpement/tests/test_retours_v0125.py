"""V0.12.5 : verrou DirectML, texte déplaçable entre pistes, panneau texte épuré."""
from __future__ import annotations

import os
import threading
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from cuvio.core.exceptions import TimelineError
from cuvio.core.models import Project
from cuvio.core.models.timeline import video_track_id
from cuvio.engines.timeline_engine import TimelineEngine


class DirectMlLockTests(unittest.TestCase):
    def test_gpu_runs_never_overlap(self) -> None:
        from cuvio.services.segmentation_models import GuardedSession

        active, worst = [0], [0]
        guard = threading.Lock()

        class Fake:
            def run(self, names, feeds):
                with guard:
                    active[0] += 1
                    worst[0] = max(worst[0], active[0])
                time.sleep(0.01)
                with guard:
                    active[0] -= 1
                return [1]

        a, b = GuardedSession(Fake(), "gpu"), GuardedSession(Fake(), "gpu")
        threads = [threading.Thread(target=lambda s=s: [s.run(None, {}) for _ in range(8)])
                   for s in (a, b)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(worst[0], 1)

    def test_cpu_sessions_stay_parallel_and_error_text_is_safe(self) -> None:
        from cuvio.services.segmentation_models import GuardedSession, describe_error

        self.assertEqual(GuardedSession(object(), "cpu").device, "cpu")
        self.assertIn("Erreur", describe_error(RuntimeError("Erreur é")))

    def test_encoder_failure_falls_back_to_cpu(self) -> None:
        import numpy as np
        import cv2
        from cuvio.services.segmentation_models import SamPrompter

        class Bad:
            def run(self, names, feeds):
                raise UnicodeDecodeError("utf-8", b"\xe9", 0, 1, "cp1252")

        class Good:
            def run(self, names, feeds):
                return [np.zeros((1, 256, 64, 64), np.float32)]

        prompter = SamPrompter.__new__(SamPrompter)
        prompter.encoder, prompter.device = Bad(), "gpu"
        prompter.fall_back_to_cpu = lambda: (setattr(prompter, "encoder", Good()),
                                             setattr(prompter, "device", "cpu"))
        embedding, _ = prompter.encode(cv2, np, np.zeros((40, 60, 3), np.uint8))
        self.assertEqual(prompter.device, "cpu")
        self.assertEqual(embedding.shape[1], 256)


class TitleTrackTests(unittest.TestCase):
    def test_title_moves_to_another_track(self) -> None:
        project = Project()
        engine = TimelineEngine(project.timeline)
        title = engine.insert_title("Salut", 0, 2_000_000)
        target = engine.add_video_track()
        engine.move_title(title.id, 500_000, target)
        self.assertEqual(title.track, target)
        self.assertTrue(project.timeline.track_state(target).graphic)

    def test_move_refused_on_overlap_keeps_track(self) -> None:
        project = Project()
        engine = TimelineEngine(project.timeline)
        a = engine.insert_title("A", 0, 2_000_000)
        target = engine.add_video_track()
        b = engine.insert_title("B", 0, 2_000_000, track=target)
        with self.assertRaises(TimelineError):
            engine.move_title(a.id, 0, target)
        self.assertNotEqual(a.track, b.track)

    def test_ui_has_vertical_drag_and_menu(self) -> None:
        from PySide6.QtWidgets import QApplication
        QApplication.instance() or QApplication([])
        from cuvio.ui.timeline_view import TitleGraphicsItem

        self.assertTrue(hasattr(TitleGraphicsItem, "_video_track_at"))
        import inspect
        from cuvio.ui import timeline_view
        self.assertIn("Déplacer vers la piste", inspect.getsource(timeline_view))

    def test_panel_has_no_framed_checkbox(self) -> None:
        from PySide6.QtWidgets import QApplication
        QApplication.instance() or QApplication([])
        from cuvio.ui.text_panel_widget import TitleInspectorPage

        self.assertFalse(hasattr(TitleInspectorPage(), "behind_subject_check"))


class ExportDirectTests(unittest.TestCase):
    def test_zoomed_bottom_clip_skips_the_rgba_canvas(self) -> None:
        from test_retours_v0124 import _script, _vertical_project

        script = _script(_vertical_project())
        first = script.split("\n")[2]
        self.assertTrue(first.startswith("[vsrc0_0]"))
        self.assertIn("tpad=stop_mode=clone:stop=-1,trim=end_frame=600,format=yuv420p", script)
        self.assertNotIn("[ecan0]", script)          # la toile RGBA n'existe plus
        self.assertIn("[ecan2]", script)             # la copie de la personne garde l'alpha

    def test_other_cases_keep_the_canvas(self) -> None:
        from test_retours_v0124 import _script, _vertical_project

        # V0.15.1 : un clip réduit et centré passe en YUV direct (pad noir).
        small = _script(_vertical_project(scale=80.0, position_x=0.0))
        self.assertNotIn("[ecan0]", small)
        self.assertIn("pad=w=2160:h=3840", small)
        moved = _script(_vertical_project(scale=80.0, position_x=120.0))
        self.assertIn("[ecan0]", moved)
        project = _vertical_project()
        project.timeline.clips[0].opacity_percent = 50.0
        self.assertIn("[ecan0]", _script(project))

    def test_person_copy_shares_the_decoder(self) -> None:
        from test_retours_v0124 import _vertical_project
        from test_texte_derriere_v0122 import _Masks

        from cuvio.engines.source_runs import plan_source_inputs
        from cuvio.engines.subject_layer import with_subject_layer

        with _Masks():
            plan = with_subject_layer(_vertical_project())
        inputs = plan_source_inputs(plan.project, plan.project.timeline.sorted_clips())
        self.assertEqual(len([i for i in inputs if i.shared]), 1)
        self.assertEqual(len(inputs[0].clip_ids), 2)


if __name__ == "__main__":
    unittest.main()
