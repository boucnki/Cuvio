from __future__ import annotations

import tempfile
import unittest

from cuvio.core.models import Project
from cuvio.core.text_segmentation import split_graphemes, word_grapheme_spans
from cuvio.core.title_animation_catalog import TITLE_ANIMATION_CATALOG
from cuvio.engines.render_plan import TitleLayerInput, append_title_track_layers
from cuvio.engines.timeline_engine import TimelineEngine
from cuvio.engines.title_animation_runtime import (
    effective_title_values,
    maximum_animation_scale_factor,
    title_animation_texture_frame,
)
from cuvio.services.title_texture_cache import (
    RenderedTitleTexture,
    TitleTextureCache,
)


ADVANCED_PACK = [
    ("entry", "typewriter"),
    ("entry", "swing"),
    ("entry", "flip_in"),
    ("entry", "spiral_in"),
    ("entry", "word_bounce"),
    ("exit", "flip_out"),
    ("exit", "spiral_out"),
    ("accent", "shake"),
    ("accent", "wobble"),
    ("accent", "rubber_band"),
]


class _TextAwareRenderer:
    identity = "test-text-aware-v1"

    def __init__(self) -> None:
        self.calls = 0

    def render(self, title, settings) -> RenderedTitleTexture:
        del settings
        self.calls += 1
        width, height = 16, 8
        pixels = bytearray(width * height * 4)
        used = min(width, max(1, len(split_graphemes(title.text)) * 3))
        for y in range(2, 7):
            for x in range(used):
                offset = (y * width + x) * 4
                pixels[offset:offset + 4] = bytes((255, 255, 255, 255))
        return RenderedTitleTexture(width, height, bytes(pixels), "test")


class TitleAnimationPackV0473Tests(unittest.TestCase):
    def _title(self, text: str = "Titre avancé", duration_us: int = 4_000_000):
        project = Project()
        project.settings.width = 1920
        project.settings.height = 1080
        project.settings.fps_numerator = 25
        project.settings.fps_denominator = 1
        engine = TimelineEngine(project.timeline)
        title = engine.insert_title(text, 1_000_000, duration_us)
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

    def test_catalog_contains_the_ten_advanced_animations(self) -> None:
        self.assertEqual(
            [(item.category, item.effect_id) for item in TITLE_ANIMATION_CATALOG[24:34]],
            ADVANCED_PACK,
        )

    def test_grapheme_segmentation_keeps_accents_emoji_and_flags_together(self) -> None:
        clusters = split_graphemes("A\u0301👨‍👩‍👧‍👦🇫🇷")
        self.assertEqual(clusters, ["A\u0301", "👨‍👩‍👧‍👦", "🇫🇷"])
        self.assertEqual(word_grapheme_spans("Un  joli titre"), [(0, 2), (4, 8), (9, 14)])

    def test_typewriter_builds_real_prefix_frames_and_selects_them(self) -> None:
        project, engine, title = self._title("A\u0301👨‍👩‍👧‍👦🇫🇷")
        engine.set_title_animation(title.id, "entry", "typewriter", 18, {})
        renderer = _TextAwareRenderer()
        with tempfile.TemporaryDirectory() as directory:
            descriptor = TitleTextureCache(directory, renderer).descriptor(
                title, project.settings
            )
            self.assertEqual(descriptor.frame_count, 4)
            self.assertGreater(descriptor.atlas_columns, 1)
            self.assertEqual(renderer.calls, 3)
            effect_range = title.animation_plan(25, 1).range_for("entry")
            self.assertEqual(
                title_animation_texture_frame(
                    title, title.timeline_start_us, 25, 1, descriptor.frame_count
                ),
                0,
            )
            self.assertEqual(
                title_animation_texture_frame(
                    title,
                    title.timeline_start_us + effect_range.end_frame * 40_000,
                    25,
                    1,
                    descriptor.frame_count,
                ),
                descriptor.frame_count - 1,
            )

    def test_word_bounce_uses_a_staggered_atlas_and_shared_dynamic_crop(self) -> None:
        project, engine, title = self._title("Trois mots propres")
        engine.set_title_animation(title.id, "entry", "word_bounce", 20, {})
        with tempfile.TemporaryDirectory() as directory:
            descriptor = TitleTextureCache(
                directory, _TextAwareRenderer()
            ).descriptor(title, project.settings)
            self.assertEqual(descriptor.frame_count, 20)
            graph: list[str] = []
            append_title_track_layers(
                graph,
                "base",
                project,
                track=None,
                output_width=1920,
                output_height=1080,
                fps="25/1",
                title_inputs={
                    title.id: TitleLayerInput(
                        0,
                        descriptor.width,
                        descriptor.height,
                        descriptor.raster_scale,
                        descriptor.frame_count,
                        descriptor.atlas_columns,
                    )
                },
                namespace="advanced_",
            )
            joined = ";".join(graph)
            self.assertIn("crop=w=16:h=8", joined)
            self.assertIn("floor(", joined)

    def test_block_effects_are_visible_deterministic_and_restore_baseline(self) -> None:
        changed_property = {
            "swing": "rotation_degrees",
            "flip_in": "scale_x_percent",
            "spiral_in": "rotation_degrees",
            "flip_out": "scale_x_percent",
            "spiral_out": "rotation_degrees",
            "shake": "position_x",
            "wobble": "rotation_degrees",
            "rubber_band": "scale_x_percent",
        }
        baseline = {
            "rotation_degrees": 0.0,
            "scale_x_percent": 100.0,
            "position_x": 0.0,
        }
        for definition in TITLE_ANIMATION_CATALOG[24:]:
            if definition.effect_id in {"typewriter", "word_bounce", "letter_fade"}:
                continue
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
                effect_range = title.animation_plan(25, 1).range_for(
                    definition.category
                )
                sample = (
                    effect_range.start_frame
                    if definition.category == "entry"
                    else effect_range.end_frame - 1
                    if definition.category == "exit"
                    else effect_range.start_frame + max(1, effect_range.duration_frames // 3)
                )
                name = changed_property[definition.effect_id]
                first = self._values(project, title, sample)[name]
                second = self._values(project, title, sample)[name]
                self.assertAlmostEqual(first, second)
                self.assertNotAlmostEqual(first, baseline[name], places=4)
                stable = (
                    min(99, effect_range.end_frame + 2)
                    if definition.category == "entry"
                    else max(0, effect_range.start_frame - 2)
                    if definition.category == "exit"
                    else max(0, effect_range.start_frame - 2)
                )
                self.assertAlmostEqual(
                    self._values(project, title, stable)[name], baseline[name], places=4
                )

    def test_swing_anchor_changes_the_hinge_compensation(self) -> None:
        offsets = []
        for anchor in ("top_left", "top_center", "top_right"):
            project, engine, title = self._title("Point d'ancrage")
            engine.set_title_animation(
                title.id, "entry", "swing", 22, {"direction": anchor}
            )
            offsets.append(self._values(project, title, 0)["position_x"])
        self.assertEqual(len({round(value, 4) for value in offsets}), 3)

    def test_advanced_slots_do_not_mutate_manual_keyframes(self) -> None:
        project, engine, title = self._title()
        engine.set_title_property_keyframe(title.id, "scale_x_percent", 0, 92.0)
        engine.set_title_property_keyframe(
            title.id, "scale_x_percent", title.duration_us, 108.0
        )
        before = title.to_dict()["property_keyframes"]
        engine.set_title_animation(
            title.id, "entry", "flip_in", 18, {"direction": "right"}
        )
        self.assertEqual(title.to_dict()["property_keyframes"], before)
        engine.remove_title_animation(title.id, "entry")
        self.assertEqual(title.to_dict()["property_keyframes"], before)

    def test_rubber_band_reserves_its_horizontal_overshoot(self) -> None:
        _project, engine, title = self._title()
        engine.set_title_animation(
            title.id, "accent", "rubber_band", 24, {"strength": 0.23}
        )
        self.assertAlmostEqual(maximum_animation_scale_factor(title), 1.16)


if __name__ == "__main__":
    unittest.main()
