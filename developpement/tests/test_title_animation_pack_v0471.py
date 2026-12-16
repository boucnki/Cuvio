from __future__ import annotations

import unittest

from cuvio.core.models import Project
from cuvio.core.title_animation_catalog import TITLE_ANIMATION_CATALOG
from cuvio.engines.render_plan import TitleLayerInput, append_title_track_layers
from cuvio.engines.timeline_engine import TimelineEngine
from cuvio.engines.title_animation_runtime import effective_title_values


class TitleAnimationPackV0471Tests(unittest.TestCase):
    def _title(self, duration_us: int = 4_000_000):
        project = Project()
        project.settings.width = 1920
        project.settings.height = 1080
        project.settings.fps_numerator = 25
        project.settings.fps_denominator = 1
        engine = TimelineEngine(project.timeline)
        title = engine.insert_title("Animation", 1_000_000, duration_us)
        return project, engine, title

    def _values(self, project, title, frame: int) -> dict[str, float]:
        return effective_title_values(
            title,
            title.timeline_start_us + frame * 40_000,
            25,
            1,
            project.settings.width,
            project.settings.height,
        )

    def test_catalog_contains_exactly_the_twelve_expected_animations(self) -> None:
        self.assertEqual(
            [(item.category, item.effect_id) for item in TITLE_ANIMATION_CATALOG[:12]],
            [
                ("entry", "fade_in"),
                ("entry", "slide_in"),
                ("entry", "zoom_in"),
                ("entry", "pop"),
                ("entry", "rise_settle"),
                ("entry", "reveal"),
                ("exit", "fade_out"),
                ("exit", "slide_out"),
                ("exit", "zoom_out"),
                ("exit", "wipe_out"),
                ("accent", "pulse"),
                ("accent", "breathing"),
            ],
        )

    def test_all_recipes_are_visible_and_return_to_manual_baseline(self) -> None:
        changed_property = {
            "fade_in": "opacity_percent",
            "slide_in": "position_x",
            "zoom_in": "scale_percent",
            "pop": "scale_percent",
            "rise_settle": "position_y",
            "reveal": "crop_right_percent",
            "fade_out": "opacity_percent",
            "slide_out": "position_x",
            "zoom_out": "scale_percent",
            "wipe_out": "crop_left_percent",
            "pulse": "scale_percent",
            "breathing": "scale_percent",
        }
        baseline = {
            "opacity_percent": 100.0,
            "position_x": 0.0,
            "position_y": 0.0,
            "scale_percent": 100.0,
            "crop_left_percent": 0.0,
            "crop_right_percent": 0.0,
        }
        for definition in TITLE_ANIMATION_CATALOG[:12]:
            with self.subTest(effect=definition.effect_id):
                project, engine, title = self._title()
                parameters = (
                    {"direction": definition.default_direction}
                    if definition.default_direction else {}
                )
                engine.set_title_animation(
                    title.id,
                    definition.category,
                    definition.effect_id,
                    definition.default_duration_frames,
                    parameters,
                )
                animation_range = title.animation_plan(25, 1).range_for(
                    definition.category
                )
                self.assertIsNotNone(animation_range)
                if definition.effect_id == "breathing":
                    sample_frame = 6
                elif definition.category == "entry":
                    sample_frame = animation_range.start_frame
                elif definition.category == "exit":
                    sample_frame = animation_range.end_frame - 1
                else:
                    sample_frame = (
                        animation_range.start_frame
                        + animation_range.duration_frames // 2
                    )
                name = changed_property[definition.effect_id]
                self.assertNotAlmostEqual(
                    self._values(project, title, sample_frame)[name],
                    baseline[name],
                    places=4,
                )
                if definition.effect_id != "breathing":
                    stable_frame = (
                        min(99, animation_range.end_frame + 2)
                        if definition.category != "exit"
                        else max(0, animation_range.start_frame - 2)
                    )
                    self.assertAlmostEqual(
                        self._values(project, title, stable_frame)[name],
                        baseline[name],
                        places=4,
                    )

    def test_manual_keyframes_are_composed_not_replaced(self) -> None:
        project, engine, title = self._title()
        engine.set_title_property_keyframe(title.id, "position_x", 0, 300.0)
        engine.set_title_property_keyframe(title.id, "position_x", title.duration_us, 500.0)
        before = title.to_dict()["property_keyframes"]
        engine.set_title_animation(
            title.id, "entry", "slide_in", 14, {"direction": "left"}
        )
        start = self._values(project, title, 0)["position_x"]
        self.assertLess(start, 300.0)
        self.assertEqual(title.to_dict()["property_keyframes"], before)
        engine.remove_title_animation(title.id, "entry")
        self.assertEqual(title.to_dict()["property_keyframes"], before)
        self.assertAlmostEqual(self._values(project, title, 0)["position_x"], 300.0)

    def test_export_graph_uses_the_same_semantic_recipe_contract(self) -> None:
        for definition in TITLE_ANIMATION_CATALOG[:12]:
            with self.subTest(effect=definition.effect_id):
                project, engine, title = self._title()
                parameters = (
                    {"direction": definition.default_direction}
                    if definition.default_direction else {}
                )
                engine.set_title_animation(
                    title.id,
                    definition.category,
                    definition.effect_id,
                    definition.default_duration_frames,
                    parameters,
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
                    namespace="anim_",
                )
                joined = ";".join(graph)
                self.assertEqual((output, count), ("anim_title0mix", 1))
                if definition.effect_id not in {"fade_in", "fade_out"}:
                    self.assertIn("between(", joined)
                if definition.effect_id in {"reveal", "wipe_out"}:
                    self.assertIn("geq=", joined)
                if definition.effect_id in {
                    "fade_in", "fade_out", "slide_in", "slide_out",
                    "zoom_in", "zoom_out", "pop", "rise_settle",
                }:
                    self.assertIn("sendcmd=", joined)
                if definition.effect_id in {"pulse", "breathing"}:
                    self.assertIn("sin(", joined)

    def test_short_title_keeps_graph_ranges_non_overlapping(self) -> None:
        _project, engine, title = self._title(duration_us=120_000)
        engine.set_title_animation(title.id, "entry", "fade_in", 12)
        engine.set_title_animation(title.id, "accent", "pulse", 16)
        engine.set_title_animation(title.id, "exit", "fade_out", 12)
        plan = title.animation_plan(25, 1)
        ordered = sorted(plan.ranges, key=lambda item: item.start_frame)
        self.assertEqual(plan.total_frames, 3)
        self.assertTrue(
            all(
                left.end_frame <= right.start_frame
                for left, right in zip(ordered, ordered[1:])
            )
        )


if __name__ == "__main__":
    unittest.main()
