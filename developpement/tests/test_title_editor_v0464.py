from __future__ import annotations

import unittest

from cuvio.core.models import Project, TitleStyle
from cuvio.engines.timeline_engine import TimelineEngine
from cuvio.core.exceptions import TimelineError


class TitleEditorV0464Tests(unittest.TestCase):
    def test_create_edit_move_resize_delete_title(self) -> None:
        project = Project()
        engine = TimelineEngine(project.timeline)
        title = engine.insert_title(
            "Bonjour", 1_000_000, 3_000_000,
            style=TitleStyle(font_family="Segoe UI", font_size_px=88),
        )
        self.assertEqual(title.text, "Bonjour")
        self.assertTrue(project.timeline.track_state(title.track).graphic)
        engine.set_title_properties(title.id, {
            "text": "Cuvio",
            "position_x": 120,
            "position_y": -80,
            "opacity_percent": 75,
            "style": {
                "font_size_px": 104,
                "font_weight": 700,
                "italic": True,
                "alignment": "right",
                "fill_rgba": [0.1, 0.2, 0.9, 1.0],
            },
        })
        self.assertEqual(title.text, "Cuvio")
        self.assertEqual(title.position_x, 120)
        self.assertEqual(title.position_y, -80)
        self.assertEqual(title.opacity_percent, 75)
        self.assertEqual(title.style.font_weight, 700)
        self.assertTrue(title.style.italic)
        engine.set_title_duration(title.id, 2_000_000)
        engine.move_title(title.id, 2_000_000, title.track)
        self.assertEqual(title.duration_us, 2_000_000)
        self.assertEqual(title.timeline_start_us, 2_000_000)
        removed = engine.remove_title(title.id)
        self.assertEqual(removed.id, title.id)
        self.assertEqual(project.timeline.title_clips, [])

    def test_overlapping_titles_get_separate_graphic_tracks(self) -> None:
        project = Project()
        engine = TimelineEngine(project.timeline)
        first = engine.insert_title("A", 0, 5_000_000)
        second = engine.insert_title("B", 1_000_000, 2_000_000)
        self.assertNotEqual(first.track, second.track)

    def test_invalid_edit_rolls_back_without_corrupting_title(self) -> None:
        project = Project()
        engine = TimelineEngine(project.timeline)
        first = engine.insert_title("A", 0, 1_000_000)
        second = engine.insert_title("B", 2_000_000, 1_000_000, track=first.track)
        with self.assertRaises(TimelineError):
            engine.set_title_properties(first.id, {
                "text": "Modification à conserver",
                "duration_us": 2_500_000,
            })
        restored = project.timeline.title_clips[project.timeline.title_clip_index(first.id)]
        self.assertEqual(restored.text, "A")
        self.assertEqual(restored.duration_us, 1_000_000)
        self.assertEqual(second.timeline_start_us, 2_000_000)

    def test_project_round_trip_preserves_title_exactly(self) -> None:
        project = Project()
        title = TimelineEngine(project.timeline).insert_title(
            "Titre test", 750_000, 2_250_000,
            style=TitleStyle(
                font_family="Segoe UI",
                font_size_px=91.0,
                font_weight=700,
                italic=True,
                alignment="center",
                fill_rgba=(0.2, 0.4, 0.8, 0.75),
                outline_rgba=(0.0, 0.0, 0.0, 0.9),
                outline_width_px=6.0,
                shadow_rgba=(0.0, 0.0, 0.0, 0.55),
                shadow_offset_x_px=8.0,
                shadow_offset_y_px=12.0,
                shadow_blur_px=16.0,
                background_rgba=(0.1, 0.15, 0.2, 0.7),
                background_padding_x_px=24.0,
                background_padding_y_px=12.0,
                background_radius_px=18.0,
                line_spacing_multiplier=1.25,
                maximum_width_percent=65.0,
            ),
        )
        title.position_x = 132.5
        title.position_y = -77.25
        title.scale_percent = 117.0
        title.rotation_degrees = 8.5
        title.opacity_percent = 83.0
        restored = Project.from_dict(project.to_dict())
        self.assertEqual(restored.timeline.title_clips[0].to_dict(), title.to_dict())

    def test_title_scale_can_reach_full_frame_without_media_limit(self) -> None:
        project = Project()
        engine = TimelineEngine(project.timeline)
        title = engine.insert_title("67", 0, 2_000_000)
        engine.set_title_properties(title.id, {"scale_percent": 850.0})
        engine.validate()
        restored = Project.from_dict(project.to_dict())
        self.assertEqual(restored.timeline.title_clips[0].scale_percent, 850.0)


if __name__ == "__main__":
    unittest.main()
