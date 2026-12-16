from __future__ import annotations

import unittest

from cuvio.core.models import Project
from cuvio.core.title_animation_catalog import TITLE_ANIMATION_CATALOG
from cuvio.engines.render_plan import TitleLayerInput, append_title_track_layers
from cuvio.engines.timeline_engine import TimelineEngine
from cuvio.engines.title_animation_runtime import effective_title_values


DYNAMIC_PACK = [
    ("entry", "drop_in"),
    ("entry", "bounce_in"),
    ("entry", "whip_in"),
    ("entry", "spin_in"),
    ("entry", "blur_in"),
    ("entry", "elastic_in"),
    ("exit", "drop_out"),
    ("exit", "bounce_out"),
    ("exit", "whip_out"),
    ("exit", "spin_out"),
    ("exit", "blur_out"),
    ("accent", "impact"),
]


class TitleAnimationPackV0472Tests(unittest.TestCase):
    def _title(self, duration_us: int = 4_000_000):
        project = Project()
        project.settings.width = 1920
        project.settings.height = 1080
        project.settings.fps_numerator = 25
        project.settings.fps_denominator = 1
        engine = TimelineEngine(project.timeline)
        title = engine.insert_title("Dynamique", 1_000_000, duration_us)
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

    def test_catalog_contains_the_complete_dynamic_pack(self) -> None:
        self.assertEqual(
            [(item.category, item.effect_id) for item in TITLE_ANIMATION_CATALOG[12:24]],
            DYNAMIC_PACK,
        )

    def test_every_dynamic_recipe_is_visible_and_restores_manual_values(self) -> None:
        changed_property = {
            "drop_in": "position_y",
            "drop_out": "position_y",
            "bounce_in": "scale_percent",
            "bounce_out": "scale_percent",
            "whip_in": "position_x",
            "whip_out": "position_x",
            "spin_in": "rotation_degrees",
            "spin_out": "rotation_degrees",
            "blur_in": "directional_blur_px",
            "blur_out": "directional_blur_px",
            "elastic_in": "scale_percent",
            "impact": "scale_percent",
        }
        baseline = {
            "position_x": 0.0,
            "position_y": 0.0,
            "scale_percent": 100.0,
            "rotation_degrees": 0.0,
            "directional_blur_px": 0.0,
        }
        for definition in TITLE_ANIMATION_CATALOG[12:24]:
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
                effect_range = title.animation_plan(25, 1).range_for(definition.category)
                self.assertIsNotNone(effect_range)
                if definition.category == "entry":
                    sample = effect_range.start_frame
                    stable = min(99, effect_range.end_frame + 2)
                elif definition.category == "exit":
                    sample = effect_range.end_frame - 1
                    stable = max(0, effect_range.start_frame - 2)
                else:
                    sample = effect_range.start_frame + effect_range.duration_frames // 2
                    stable = max(0, effect_range.start_frame - 2)
                name = changed_property[definition.effect_id]
                self.assertNotAlmostEqual(
                    self._values(project, title, sample)[name], baseline[name], places=4
                )
                self.assertAlmostEqual(
                    self._values(project, title, stable)[name], baseline[name], places=4
                )

    def test_directional_variants_have_the_expected_axis_and_sign(self) -> None:
        for effect_id, category in (("whip_in", "entry"), ("whip_out", "exit")):
            for direction in ("left", "right", "up", "down"):
                with self.subTest(effect=effect_id, direction=direction):
                    project, engine, title = self._title()
                    engine.set_title_animation(
                        title.id, category, effect_id, 12, {"direction": direction}
                    )
                    effect_range = title.animation_plan(25, 1).range_for(category)
                    sample = (
                        effect_range.start_frame
                        if category == "entry"
                        else effect_range.end_frame - 1
                    )
                    values = self._values(project, title, sample)
                    axis = "position_x" if direction in {"left", "right"} else "position_y"
                    other = "position_y" if axis == "position_x" else "position_x"
                    expected_sign = -1.0 if direction in {"left", "up"} else 1.0
                    self.assertGreater(values[axis] * expected_sign, 0.0)
                    self.assertAlmostEqual(values[other], 0.0)

    def test_dynamic_export_graph_covers_rotation_blur_and_motion(self) -> None:
        for definition in TITLE_ANIMATION_CATALOG[12:24]:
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
                    namespace="dynamic_",
                )
                joined = ";".join(graph)
                self.assertEqual((output, count), ("dynamic_title0mix", 1))
                self.assertIn("between(", joined)
                if definition.effect_id.startswith("spin_"):
                    self.assertIn("rotate=", joined)
                if definition.effect_id.startswith(("whip_", "blur_")):
                    self.assertIn("geq=", joined)

    def test_dynamic_slots_leave_manual_keyframes_untouched(self) -> None:
        project, engine, title = self._title()
        engine.set_title_property_keyframe(title.id, "rotation_degrees", 0, -5.0)
        engine.set_title_property_keyframe(title.id, "rotation_degrees", title.duration_us, 8.0)
        before = title.to_dict()["property_keyframes"]
        engine.set_title_animation(
            title.id, "entry", "spin_in", 16, {"direction": "right"}
        )
        self.assertGreater(self._values(project, title, 0)["rotation_degrees"], -5.0)
        self.assertEqual(title.to_dict()["property_keyframes"], before)
        engine.remove_title_animation(title.id, "entry")
        self.assertEqual(title.to_dict()["property_keyframes"], before)


if __name__ == "__main__":
    unittest.main()
