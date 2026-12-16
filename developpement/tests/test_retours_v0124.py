"""Retours de Clément sur la V0.12.3 (V0.12.4)."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent))

from cuvio.core.models import Project, TimelineClip  # noqa: E402
from cuvio.core.models.media import MediaAsset  # noqa: E402
from cuvio.core.models.title import TitleClip  # noqa: E402

S = 1_000_000
ENCODERS = {"libx264": "libx264", "aac": "aac", "h264_hw": None, "hevc_hw": None}


def _vertical_project(scale: float = 316.0, position_x: float = 452.2) -> Project:
    project = Project()
    project.settings.width, project.settings.height = 2160, 3840
    project.settings.fps_numerator, project.settings.fps_denominator = 30, 1
    project.media["m"] = MediaAsset.from_dict({
        "id": "m", "source_path": __file__, "filename": "v.mp4", "duration_us": 30 * S,
        "width": 3840, "height": 2160, "fps_numerator": 30, "fps_denominator": 1,
        "has_video": True, "has_audio": True})
    project.timeline.clips.append(TimelineClip(
        id="c", media_id="m", timeline_start_us=0, source_in_us=0, source_out_us=20 * S,
        scale_percent=scale, position_x=position_x, subject_key="ab" * 20,
        subject_mode="original"))
    project.timeline.title_clips.append(TitleClip(
        id="t", text="DERRIÈRE", timeline_start_us=5 * S, duration_us=4 * S,
        behind_subject=True))
    return project


def _script(project: Project, preset: str = "project") -> str:
    from test_texte_derriere_v0122 import _Masks, _descriptor

    from cuvio.engines import export_presets as ep
    from cuvio.engines.export_engine import ExportEngine
    from cuvio.engines.subject_layer import with_subject_layer

    with _Masks():
        plan = with_subject_layer(project)
        engine = ExportEngine()
        engine._subject_track = plan.track  # noqa: SLF001
        engine._behind_title_ids = plan.behind_title_ids  # noqa: SLF001
        settings = ep.build_export_settings(plan.project, ep.ExportChoice(preset=preset), ENCODERS)
        with mock.patch.object(engine, "_title_descriptors", return_value=[("t", _descriptor())]):
            return engine._build_filter_script(plan.project, settings)  # noqa: SLF001


class ExportSpeedTests(unittest.TestCase):
    def test_zoomed_clip_scales_only_the_visible_part(self) -> None:
        script = _script(_vertical_project())
        # Avant : agrandissement de toute l'image (6824 px de large) puis RGBA.
        self.assertNotIn("trunc(iw*3.160000/2)", script)
        self.assertIn("crop=w='round(2160/3.160000)'", script)
        self.assertIn("format=yuva420p,pad=", script)
        self.assertIn("scale=2160:3840:flags=bicubic", script)

    def test_small_clip_keeps_the_usual_scale(self) -> None:
        script = _script(_vertical_project(scale=80.0, position_x=0.0))
        self.assertIn("trunc(iw*0.800000/2)", script)
        self.assertNotIn("round(2160/", script)

    def test_lower_resolution_export_scales_positions(self) -> None:
        script = _script(_vertical_project(), preset="discord")
        # 452,2 px du projet 2160 → 150,7 px dans un export 720 px.
        self.assertIn("510.733/3.160000", script)
        self.assertNotIn("812.200", script)

    def test_person_copy_only_while_behind_titles(self) -> None:
        from test_texte_derriere_v0122 import _Masks

        from cuvio.engines.subject_layer import with_subject_layer

        with _Masks():
            plan = with_subject_layer(_vertical_project())
        copies = [c for c in plan.project.timeline.clips if c.track == plan.track]
        self.assertEqual(len(copies), 1)
        copy = copies[0]
        frame = int(2 * S / 30)
        self.assertEqual(copy.timeline_start_us, 5 * S - frame)
        self.assertEqual(copy.source_in_us, 5 * S - frame)
        self.assertEqual(copy.timeline_end_us, 9 * S + frame)

    def test_animated_clip_keeps_its_whole_person_copy(self) -> None:
        from test_texte_derriere_v0122 import _Masks

        from cuvio.core.keyframes import PropertyKeyframe
        from cuvio.engines.subject_layer import with_subject_layer

        project = _vertical_project()
        project.timeline.clips[0].property_keyframes = {
            "opacity_percent": [PropertyKeyframe(0, 100.0), PropertyKeyframe(S, 50.0)]}
        with _Masks():
            plan = with_subject_layer(project)
        copy = next(c for c in plan.project.timeline.clips if c.track == plan.track)
        self.assertEqual((copy.timeline_start_us, copy.source_out_us), (0, 20 * S))


class RemainingTimeTests(unittest.TestCase):
    def test_text(self) -> None:
        from cuvio.services.export_queue import remaining_text

        self.assertEqual(remaining_text(42), "~42 s")
        self.assertEqual(remaining_text(185), "~3 min 10 s")
        self.assertEqual(remaining_text(120), "~2 min")
        self.assertEqual(remaining_text(3_900), "~1 h 05")

    def test_estimate_from_real_progress(self) -> None:
        from PySide6.QtWidgets import QApplication

        QApplication.instance() or QApplication([])
        from cuvio.services import export_queue as eq

        queue = eq.ExportQueue(lambda: None)
        job = eq.ExportJob("x", Path("x.mp4"), None, None)
        clock = iter([100.0, 110.0])
        with mock.patch.object(eq.time, "monotonic", lambda: next(clock)):
            queue._progress(job, 0, "Encodage… 0 %")  # noqa: SLF001
            queue._progress(job, 25, "Encodage… 25 %")  # noqa: SLF001
        self.assertAlmostEqual(job.remaining_s, 30.0)
        self.assertIn("encore ~30 s", job.message)


class BehindSubjectUiTests(unittest.TestCase):
    def setUp(self) -> None:
        from PySide6.QtWidgets import QApplication

        QApplication.instance() or QApplication([])

    def test_no_intrusive_box_in_the_title_panel(self) -> None:
        from cuvio.ui.text_panel_widget import TitleInspectorPage

        page = TitleInspectorPage()
        self.assertFalse(hasattr(page, "behind_subject_check"))   # V0.12.5

    def test_timeline_signal_and_cutout_button(self) -> None:
        from cuvio.ui.ai_panel import AIPanelWidget
        from cuvio.ui.timeline_view import TimelinePanel, TimelineView

        self.assertTrue(hasattr(TimelineView, "titleBehindSubjectRequested"))
        self.assertTrue(hasattr(TimelinePanel, "titleBehindSubjectRequested"))
        panel = AIPanelWidget()
        self.assertTrue(panel.cutout_text_behind.isHidden())

    def test_export_choice_is_highlighted(self) -> None:
        from cuvio.ui.export_dialog import ExportDialog

        dialog = ExportDialog(mock.MagicMock(), Project())
        self.assertIn("QRadioButton:checked", dialog.styleSheet())
        self.assertIn("::indicator", dialog.styleSheet())


class TitleEffectTests(unittest.TestCase):
    def _title(self, effect: str, text: str = "Votre texte", **parameters):
        from cuvio.engines.timeline_engine import TimelineEngine

        project = Project()
        engine = TimelineEngine(project.timeline)
        title = engine.insert_title(text=text, timeline_start_us=0, duration_us=4 * S)
        engine.set_title_animation(title.id, "entry", effect, 28,
                                   {"speed_percent": 100, **parameters})
        return project, title

    def _renderer(self):
        from PySide6.QtWidgets import QApplication

        QApplication.instance() or QApplication([])
        from cuvio.engines.export_engine import ExportEngine

        return ExportEngine().title_texture_cache.renderer

    def test_word_bounce_cuts_words_where_the_ink_ends(self) -> None:
        import numpy as np

        from cuvio.services.title_texture_cache import (
            _array_alpha_bounds, _grapheme_cuts, _render_word_bounce_atlas, _texture_array)

        project, title = self._title("word_bounce", "Wm iiii")
        renderer = self._renderer()
        full = renderer.render(title, project.settings)
        cuts = _grapheme_cuts(renderer, title, project.settings, full, list("Wm iiii"), [2])
        left, right = _array_alpha_bounds(_texture_array(full))
        # « Wm » occupe bien plus que 2/7 de la largeur (lettres larges).
        self.assertGreater(cuts[0] - left, (right - left) * 2 / 7 * 1.3)
        atlas = _render_word_bounce_atlas(renderer, title, project.settings)
        self.assertGreater(atlas.frame_count, 4)
        cells = np.frombuffer(atlas.bgra_premultiplied, np.uint8).reshape(
            atlas.height, atlas.width, 4)
        first = cells[:atlas.frame_height, :atlas.frame_width, 3]
        self.assertEqual(int(first.max()), 0)

    def test_letter_fade_atlas_and_duration(self) -> None:
        import numpy as np

        from cuvio.core.title_animation_catalog import letter_fade_duration_frames
        from cuvio.services.title_texture_cache import _render_letter_fade_atlas

        self.assertEqual(letter_fade_duration_frames("abc d", 0.5, 30, 1), 51)
        project, title = self._title("letter_fade", "ABCDEF", letter_delay_s=0.1)
        atlas = _render_letter_fade_atlas(self._renderer(), title, project.settings)
        self.assertGreater(atlas.frame_count, 6)
        cells = np.frombuffer(atlas.bgra_premultiplied, np.uint8).reshape(
            atlas.height, atlas.width, 4)
        columns = atlas.atlas_columns

        def ink(index):
            row, col = divmod(index, columns)
            cell = cells[row * atlas.frame_height:(row + 1) * atlas.frame_height,
                         col * atlas.frame_width:(col + 1) * atlas.frame_width, 3]
            return int((cell > 0).sum())

        amounts = [ink(i) for i in range(atlas.frame_count)]
        self.assertEqual(amounts[0], 0)
        self.assertEqual(amounts, sorted(amounts))

    def test_controller_derives_duration_from_delay(self) -> None:
        from PySide6.QtWidgets import QApplication

        QApplication.instance() or QApplication([])
        from cuvio.controllers.app_controller import AppController

        playback = mock.MagicMock()
        playback.timeline_position_us = 0
        controller = AppController(playback)
        controller.project.settings.fps_numerator = 30
        controller.project.settings.fps_denominator = 1
        title_id = controller.add_title_at("ABCDE", 0, duration_us=4 * S)
        controller.set_title_animation(title_id, "entry", "letter_fade", 12,
                                       {"letter_delay_s": 0.25})
        title = controller._title(title_id)  # noqa: SLF001
        self.assertEqual(title.animation.slot("entry").duration_frames, 36)
        controller.update_title(title_id, {"text": "ABCDEFGHI"})
        self.assertEqual(title.animation.slot("entry").duration_frames, 66)


class ObjectChoiceTests(unittest.TestCase):
    def test_previous_mask_wins_over_bigger_score(self) -> None:
        import numpy as np

        from cuvio.engines.ai.segmentation import choose_candidate

        obj = np.zeros((40, 40), bool)
        obj[10:20, 10:20] = True
        arm = np.zeros((40, 40), bool)
        arm[5:40, 15:35] = True
        masks = np.stack([arm, obj])
        self.assertEqual(choose_candidate(np, masks, [0.95, 0.80], previous=obj), 1)
        self.assertEqual(choose_candidate(np, masks, [0.95, 0.80],
                                          previous=np.zeros_like(obj)), -1)

    def test_tracking_kind(self) -> None:
        from cuvio.services.subject_tracking_service import tracking_kind

        self.assertEqual(tracking_kind(True), "object")
        self.assertEqual(tracking_kind(False), "auto")
        self.assertEqual(tracking_kind("person"), "person")
        self.assertEqual(tracking_kind("object"), "object")

    def test_tracking_panel_choice(self) -> None:
        from PySide6.QtWidgets import QApplication

        QApplication.instance() or QApplication([])
        from cuvio.ui.ai_panel import AIPanelWidget

        panel = AIPanelWidget()
        self.assertEqual(
            [panel.subject_kind.itemData(i) for i in range(panel.subject_kind.count())],
            ["auto", "person", "object"])


if __name__ == "__main__":
    unittest.main()
