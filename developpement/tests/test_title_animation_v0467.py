from __future__ import annotations

import unittest

from cuvio.core.models import Project
from cuvio.engines.render_plan import TitleLayerInput, append_title_track_layers
from cuvio.engines.timeline_engine import TimelineEngine


class TitleAnimationV0467Tests(unittest.TestCase):
    def _title(self):
        project = Project()
        engine = TimelineEngine(project.timeline)
        title = engine.insert_title("Titre animé", 1_000_000, 2_000_000)
        return project, engine, title

    def test_each_new_property_is_independently_interpolated(self) -> None:
        _project, engine, title = self._title()
        values = {
            "position_x": (0.0, 240.0),
            "position_y": (-100.0, 100.0),
            "scale_percent": (100.0, 850.0),
            "scale_x_percent": (100.0, 180.0),
            "scale_y_percent": (100.0, 60.0),
            "rotation_degrees": (-20.0, 20.0),
            "opacity_percent": (0.0, 100.0),
            "crop_left_percent": (0.0, 40.0),
            "crop_right_percent": (30.0, 0.0),
            "directional_blur_px": (0.0, 32.0),
            "directional_blur_angle_degrees": (-90.0, 90.0),
        }
        for name, (start, end) in values.items():
            engine.set_title_property_keyframe(title.id, name, 0, start, "linear")
            engine.set_title_property_keyframe(
                title.id, name, title.duration_us, end, "linear"
            )
            self.assertAlmostEqual(
                title.property_value_at(name, title.timeline_start_us + 1_000_000),
                (start + end) / 2.0,
            )
        self.assertEqual(title.keyframes_for("scale_percent")[-1].value, 850.0)

    def test_round_trip_and_feature_negotiation_keep_advanced_animation(self) -> None:
        project, engine, title = self._title()
        engine.set_title_properties(
            title.id,
            {
                "scale_x_percent": 125.0,
                "scale_y_percent": 80.0,
                "crop_left_percent": 12.0,
                "directional_blur_px": 6.0,
                "directional_blur_angle_degrees": 25.0,
            },
        )
        engine.set_title_property_keyframe(
            title.id, "crop_right_percent", 1_000_000, 35.0
        )
        payload = project.to_dict()
        self.assertIn("native_title_animation_v1", payload["required_features"])
        restored = Project.from_dict(payload)
        self.assertEqual(restored.timeline.title_clips[0].to_dict(), title.to_dict())

    def test_shared_graph_contains_anisotropic_scale_crop_and_directional_blur(self) -> None:
        project, engine, title = self._title()
        engine.set_title_properties(
            title.id,
            {
                "scale_x_percent": 140.0,
                "scale_y_percent": 75.0,
                "crop_left_percent": 10.0,
                "crop_right_percent": 15.0,
                "directional_blur_px": 8.0,
                "directional_blur_angle_degrees": 30.0,
            },
        )
        engine.set_title_property_keyframe(
            title.id, "position_x", 0, -200.0, "linear"
        )
        engine.set_title_property_keyframe(
            title.id, "position_x", 2_000_000, 200.0, "linear"
        )
        graph: list[str] = []
        output, count = append_title_track_layers(
            graph,
            "base",
            project,
            track=None,
            output_width=1920,
            output_height=1080,
            fps="25/1",
            title_inputs={title.id: TitleLayerInput(0, 640, 180, 1.0)},
            namespace="titles_",
        )
        joined = ";".join(graph)
        self.assertEqual((output, count), ("titles_title0mix", 1))
        self.assertIn("geq=r='r(X,Y)'", joined)
        self.assertIn("alpha(X,Y)", joined)
        self.assertIn("cos(", joined)
        self.assertIn("*(1.400000000)", joined)
        self.assertIn("*(0.750000000)", joined)
        self.assertIn("eval=frame", joined)

    def test_one_keyframe_is_the_effective_value_for_export(self) -> None:
        project, engine, title = self._title()
        title.position_x = 0.0
        engine.set_title_property_keyframe(title.id, "position_x", 0, 321.0)
        graph: list[str] = []
        append_title_track_layers(
            graph,
            "base",
            project,
            track=None,
            output_width=1920,
            output_height=1080,
            fps="25/1",
            title_inputs={title.id: TitleLayerInput(0, 640, 180, 1.0)},
            namespace="titles_",
        )
        self.assertIn("321", graph[-1])


if __name__ == "__main__":
    unittest.main()
