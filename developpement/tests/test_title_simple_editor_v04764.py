"""V0.4.7.6.4 — éditeur de titre simplifié, points d’animation, sous-titres."""
from __future__ import annotations

import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtWidgets import QApplication
except ImportError:  # pragma: no cover
    PYSIDE_AVAILABLE = False
else:
    PYSIDE_AVAILABLE = True

from cuvio.core.models import Project, TitleStyle
from cuvio.core.title_presets import builtin_title_presets
from cuvio.engines.timeline_engine import TimelineEngine

_PX_FIELDS = (
    "outline_width_px", "shadow_offset_x_px", "shadow_offset_y_px", "shadow_blur_px",
    "background_padding_x_px", "background_padding_y_px", "background_radius_px",
    "letter_spacing_px", "secondary_outline_width_px", "extrusion_depth_px",
    "glow_radius_px", "decoration_line_width_px", "decoration_line_offset_px",
    "font_size_px", "line_spacing_multiplier", "maximum_width_percent",
    "fill_gradient_angle_degrees", "extrusion_angle_degrees",
)


def _visible(style: dict) -> dict:
    """Values that change the picture (an invisible effect may be zeroed)."""

    result = {}
    pairs = (
        ("outline_rgba", ("outline_width_px",)),
        ("shadow_rgba", ("shadow_offset_x_px", "shadow_offset_y_px", "shadow_blur_px")),
        ("background_rgba", ("background_padding_x_px", "background_padding_y_px",
                             "background_radius_px")),
        ("secondary_outline_rgba", ("secondary_outline_width_px",)),
        ("extrusion_rgba", ("extrusion_depth_px", "extrusion_angle_degrees")),
        ("glow_rgba", ("glow_radius_px",)),
    )
    hidden = set()
    for color, fields in pairs:
        if float(style[color][3]) <= 0.001 or all(float(style[f]) == 0 for f in fields if f.endswith("_px")):
            hidden.update(fields)
            hidden.add(color)
    for name in _PX_FIELDS:
        if name not in hidden:
            result[name] = round(float(style[name]), 2)
    return result


@unittest.skipUnless(PYSIDE_AVAILABLE, "PySide6 requis")
class SimpleStyleEditorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_every_builtin_preset_round_trips_without_drift(self) -> None:
        from cuvio.ui.title_style_editor import TitleStyleEditor

        editor = TitleStyleEditor()
        for preset in builtin_title_presets():
            original = TitleStyle.from_dict(preset.normalized_style())
            editor.load_style(original)
            restored = TitleStyle.from_dict(editor.style_values())
            with self.subTest(preset=preset.id):
                self.assertEqual(
                    _visible(restored.to_dict()), _visible(original.to_dict())
                )

    def test_controls_are_relative_and_grouped(self) -> None:
        from cuvio.ui.title_style_editor import TitleStyleEditor

        editor = TitleStyleEditor()
        self.assertTrue(editor.basic_section.is_expanded())
        self.assertTrue(editor.simple_section.is_expanded())
        self.assertFalse(editor.advanced_section.is_expanded())
        editor.load_style(TitleStyle(font_size_px=100))
        editor.outline_enabled.setChecked(True)
        values = editor.style_values()
        self.assertGreater(values["outline_width_px"], 0)
        self.assertGreater(values["outline_rgba"][3], 0.9)
        # 100 % outline = 15 % of the text size; doubling the text doubles it.
        editor.outline_level.setValue(100)
        editor._level_changed("outline", 100)
        self.assertAlmostEqual(editor.style_values()["outline_width_px"], 15.0)
        editor.size_input.setValue(200)
        self.assertAlmostEqual(editor.style_values()["outline_width_px"], 30.0)
        editor.outline_enabled.setChecked(False)
        self.assertEqual(editor.style_values()["outline_width_px"], 0.0)

    def test_shadow_uses_direction_and_distance(self) -> None:
        from cuvio.ui.title_style_editor import TitleStyleEditor

        editor = TitleStyleEditor()
        editor.load_style(TitleStyle(font_size_px=100))
        editor.shadow_enabled.setChecked(True)
        values = editor.style_values()
        self.assertGreater(values["shadow_offset_x_px"], 0)
        self.assertAlmostEqual(values["shadow_offset_x_px"], values["shadow_offset_y_px"])
        editor.shadow_direction.setCurrentIndex(
            editor.shadow_direction.findData(90.0)
        )
        values = editor.style_values()
        self.assertAlmostEqual(values["shadow_offset_x_px"], 0.0, places=2)
        self.assertGreater(values["shadow_offset_y_px"], 0)


@unittest.skipUnless(PYSIDE_AVAILABLE, "PySide6 requis")
class InspectorUnitsAndPointsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def _page(self):
        from cuvio.ui.text_panel_widget import TitleInspectorPage

        project = Project()
        title = TimelineEngine(project.timeline).insert_title("Titre", 0, 2_000_000)
        title.position_x = 192.0  # 10 % of 1920
        title.position_y = -108.0  # −10 % of 1080
        page = TitleInspectorPage()
        page.set_playhead_position(500_000)
        page.set_title(project, title.id)
        return project, title, page

    def test_positions_are_shown_in_percent_and_saved_in_pixels(self) -> None:
        _project, title, page = self._page()
        self.assertAlmostEqual(page.position_x.value(), 10.0)
        self.assertAlmostEqual(page.position_y.value(), -10.0)
        changes = []
        page.changeRequested.connect(lambda _id, values: changes.append(values))
        page.position_x.setValue(25.0)
        page.flush_pending()
        self.assertAlmostEqual(changes[-1]["position_x"], 480.0)
        self.assertNotIn("px", page.position_x.suffix())

    def test_add_point_sends_the_main_properties(self) -> None:
        _project, title, page = self._page()
        points = []
        page.keyframePointRequested.connect(
            lambda title_id, position, values: points.append((title_id, position, values))
        )
        self.assertTrue(page.keyframe_add_button.isEnabled())
        page.keyframe_add_button.click()
        self.assertEqual(points[0][0], title.id)
        self.assertEqual(points[0][1], 500_000)
        self.assertEqual(
            set(points[0][2]),
            {"position_x", "position_y", "scale_percent", "rotation_degrees", "opacity_percent"},
        )
        self.assertAlmostEqual(points[0][2]["position_x"], 192.0)

    def test_point_buttons_disabled_outside_the_title(self) -> None:
        _project, _title, page = self._page()
        page.set_playhead_position(5_000_000)
        self.assertFalse(page.keyframe_add_button.isEnabled())
        self.assertIn("tête de lecture", page.keyframe_status.text())


@unittest.skipUnless(PYSIDE_AVAILABLE, "PySide6 requis")
class ControllerPointTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def _controller(self):
        from cuvio.controllers.app_controller import AppController

        playback = mock.MagicMock()
        playback.timeline_position_us = 0
        controller = AppController(playback)
        title = controller.timeline_engine.insert_title("Titre", 0, 2_000_000)
        return controller, playback, title

    def test_two_points_animate_and_undo_is_one_step(self) -> None:
        controller, playback, title = self._controller()
        controller.set_title_keyframe_point(
            title.id, 0, {"position_x": 0.0, "opacity_percent": 100.0}
        )
        controller.set_title_keyframe_point(
            title.id, 1_000_000, {"position_x": 400.0, "opacity_percent": 50.0}
        )
        title = controller.project.timeline.title_clips[0]
        self.assertEqual(title.keyframe_times, [0, 1_000_000])
        middle = title.property_value_at("position_x", 500_000)
        self.assertGreater(middle, 0.0)
        self.assertLess(middle, 400.0)
        # Auto-key: an edit once animated creates a point at the play head.
        playback.timeline_position_us = 1_600_000
        controller.update_title(title.id, {"position_x": 800.0})
        title = controller.project.timeline.title_clips[0]
        self.assertIn(1_600_000, title.keyframe_times)
        controller.set_title_keyframe_point_interpolation(title.id, 0, "linear")
        title = controller.project.timeline.title_clips[0]
        self.assertAlmostEqual(title.property_value_at("position_x", 500_000), 200.0, places=1)
        controller.remove_title_keyframe_point(title.id, 1_600_000)
        title = controller.project.timeline.title_clips[0]
        self.assertEqual(title.keyframe_times, [0, 1_000_000])
        playback.timeline_position_us = 1_000_000
        controller.clear_title_keyframes(title.id)
        title = controller.project.timeline.title_clips[0]
        self.assertEqual(title.keyframe_times, [])
        self.assertAlmostEqual(title.position_x, 400.0)
        self.assertAlmostEqual(title.opacity_percent, 50.0)


class SubtitleAudioTests(unittest.TestCase):
    def test_transcription_audio_graph_exists(self) -> None:
        from cuvio.engines.export_engine import ExportEngine, export_profiles
        from cuvio.core.models.media import MediaAsset

        project = Project()
        media = MediaAsset(
            id="m", source_path="/m.mp4", filename="m.mp4", duration_us=4_000_000,
            width=1920, height=1080, fps_numerator=30, has_audio=True, has_video=True,
        )
        project.media["m"] = media
        TimelineEngine(project.timeline).insert_media(media, 0, clip_duration_us=4_000_000)
        script = ExportEngine()._build_audio_filter_script(
            project, export_profiles(project)[0]
        )
        self.assertIn("[aout]", script)
        self.assertIn("[0:a:0]", script)
        self.assertNotIn("[vout]", script)


if __name__ == "__main__":
    unittest.main()
