from __future__ import annotations

import json
import unittest

from cuvio.core.exceptions import TimelineError
from cuvio.core.models import (
    Project,
    TitleAnimationComposition,
    TitleAnimationContribution,
    TitleAnimationSlot,
    duration_us_to_frames,
    effective_title_property,
    plan_title_animations,
)
from cuvio.engines.timeline_engine import TimelineEngine
from cuvio.services.live_preview_service import LivePreviewService


class TitleAnimationCompositionV0470Tests(unittest.TestCase):
    def _title(self, duration_us: int = 2_000_000):
        project = Project()
        engine = TimelineEngine(project.timeline)
        title = engine.insert_title("Titre", 1_000_000, duration_us)
        engine.set_title_property_keyframe(title.id, "position_x", 0, -120.0)
        engine.set_title_property_keyframe(
            title.id, "position_x", duration_us, 240.0
        )
        engine.set_title_property_keyframe(title.id, "opacity_percent", 0, 70.0)
        return project, engine, title

    def test_replace_and_remove_slots_never_touch_manual_keyframes(self) -> None:
        _project, engine, title = self._title()
        original = json.dumps(title.to_dict()["property_keyframes"], sort_keys=True)

        engine.set_title_animation(
            title.id,
            "entry",
            "fade_in",
            12,
            {"strength": 0.75, "direction": "left"},
        )
        engine.set_title_animation(title.id, "entry", "slide_in", 15)
        engine.set_title_animation(title.id, "accent", "pulse", 18)
        engine.remove_title_animation(title.id, "entry")

        self.assertEqual(
            json.dumps(title.to_dict()["property_keyframes"], sort_keys=True), original
        )
        self.assertIsNone(title.animation.entry)
        self.assertEqual(title.animation.accent.effect_id, "pulse")

    def test_short_title_plan_compresses_without_overlap_or_mutation(self) -> None:
        composition = TitleAnimationComposition(
            entry=TitleAnimationSlot("slide_in", 12),
            accent=TitleAnimationSlot("pulse", 16),
            exit=TitleAnimationSlot("fade_out", 12),
        )
        plan = plan_title_animations(composition, 5)
        ordered = sorted(plan.ranges, key=lambda item: item.start_frame)
        self.assertEqual(sum(item.duration_frames for item in ordered), 5)
        self.assertTrue(
            all(
                left.end_frame <= right.start_frame
                for left, right in zip(ordered, ordered[1:])
            )
        )
        self.assertEqual(composition.entry.duration_frames, 12)
        self.assertEqual(composition.accent.duration_frames, 16)
        self.assertEqual(composition.exit.duration_frames, 12)

    def test_single_frame_title_suppresses_excess_slots_deterministically(self) -> None:
        composition = TitleAnimationComposition(
            entry=TitleAnimationSlot("in", 12),
            accent=TitleAnimationSlot("accent", 12),
            exit=TitleAnimationSlot("out", 12),
        )
        plan = plan_title_animations(composition, 1)
        self.assertEqual(tuple(item.category for item in plan.ranges), ("entry",))
        self.assertEqual(plan.suppressed_categories, ("accent", "exit"))

    def test_frame_duration_is_exact_at_supported_sequence_rates(self) -> None:
        for fps in (24, 25, 30, 50, 60):
            with self.subTest(fps=fps):
                self.assertEqual(duration_us_to_frames(1_000_000, fps, 1), fps)
        self.assertEqual(duration_us_to_frames(1_000_000, 30_000, 1_001), 30)

    def test_project_round_trip_and_feature_negotiation(self) -> None:
        project, engine, title = self._title()
        engine.set_title_animation(title.id, "exit", "fade_out", 10)
        payload = project.to_dict()
        self.assertIn(
            "native_title_animation_composition_v1", payload["required_features"]
        )
        restored = Project.from_dict(payload)
        self.assertEqual(
            restored.timeline.title_clips[0].animation.to_dict(),
            title.animation.to_dict(),
        )

    def test_invalid_saved_duration_falls_back_without_breaking_the_project(self) -> None:
        project, _engine, title = self._title()
        payload = project.to_dict()
        raw_title = payload["timeline"]["title_clips"][0]
        raw_title["animation"] = {
            "entry": {
                "effect_id": "fade_in",
                "duration_frames": "durée invalide",
                "enabled": True,
                "parameters": {},
            }
        }
        restored = Project.from_dict(payload)
        self.assertEqual(restored.timeline.title_clips[0].id, title.id)
        self.assertEqual(
            restored.timeline.title_clips[0].animation.entry.duration_frames,
            12,
        )

    def test_recipe_contributions_are_relative_to_manual_values(self) -> None:
        neutral = TitleAnimationContribution()
        self.assertEqual(effective_title_property("position_x", 180.0, neutral), 180.0)
        self.assertEqual(effective_title_property("scale_percent", 125.0, neutral), 125.0)
        self.assertEqual(effective_title_property("opacity_percent", 72.0, neutral), 72.0)
        contribution = TitleAnimationContribution(
            position_x_offset=-50.0,
            scale_factor=1.2,
            opacity_factor=0.5,
        )
        self.assertEqual(
            effective_title_property("position_x", 180.0, contribution), 130.0
        )
        self.assertEqual(
            effective_title_property("scale_percent", 125.0, contribution), 150.0
        )
        self.assertEqual(
            effective_title_property("opacity_percent", 72.0, contribution), 36.0
        )

    def test_invalid_parameters_do_not_replace_existing_slot(self) -> None:
        _project, engine, title = self._title()
        engine.set_title_animation(title.id, "entry", "fade_in", 12)
        with self.assertRaises(TimelineError):
            engine.set_title_animation(
                title.id, "entry", "slide_in", 12, {"bad": object()}
            )
        self.assertEqual(title.animation.entry.effect_id, "fade_in")

    def test_live_preview_slice_keeps_original_animation_clock(self) -> None:
        project, engine, title = self._title(duration_us=4_000_000)
        engine.set_title_animation(title.id, "entry", "fade_in", 20)
        service = LivePreviewService()
        sliced = service.slice_project(project, 2_000_000, 3_000_000)
        sliced_title = sliced.timeline.title_clips[0]
        self.assertEqual(sliced_title._animation_preview_source_frames, 100)
        self.assertEqual(sliced_title._animation_preview_offset_frames, 25)
        self.assertEqual(sliced_title.animation_frame_at(0, 25, 1), 25)


if __name__ == "__main__":
    unittest.main()
