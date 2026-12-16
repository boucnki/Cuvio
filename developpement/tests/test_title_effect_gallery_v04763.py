from __future__ import annotations

import json
import unittest
from pathlib import Path

from cuvio.core.models import Project
from cuvio.core.title_animation_catalog import (
    TITLE_ANIMATION_CATALOG,
    inferred_title_animation_speed,
    title_animation_definition,
    title_animation_duration_frames,
)
from cuvio.engines.render_plan import TitleLayerInput, append_title_track_layers
from cuvio.engines.timeline_engine import TimelineEngine
from cuvio.engines.title_animation_runtime import (
    effective_title_values,
    title_animation_property_expression,
)


class TitleEffectGalleryV04763Tests(unittest.TestCase):
    def _project(self):
        project = Project()
        project.settings.width = 1920
        project.settings.height = 1080
        project.settings.fps_numerator = 30
        project.settings.fps_denominator = 1
        engine = TimelineEngine(project.timeline)
        title = engine.insert_title("Galerie", 0, 4_000_000)
        return project, engine, title

    def test_catalogue_keeps_all_34_existing_animations(self) -> None:
        self.assertEqual(len(TITLE_ANIMATION_CATALOG), 35)  # V0.12.4 : + Lettre par lettre
        self.assertEqual(
            {
                category: sum(
                    definition.category == category
                    for definition in TITLE_ANIMATION_CATALOG
                )
                for category in ("entry", "accent", "exit")
            },
            {"entry": 18, "accent": 6, "exit": 11},
        )

    def test_speed_and_repetitions_translate_to_the_legacy_frame_contract(self) -> None:
        shake = title_animation_definition("shake")
        slide = title_animation_definition("slide_in")
        self.assertIsNotNone(shake)
        self.assertIsNotNone(slide)
        self.assertEqual(title_animation_duration_frames(shake, 100, 3), 42)
        self.assertEqual(title_animation_duration_frames(shake, 200, 3), 21)
        self.assertEqual(title_animation_duration_frames(shake, 50, 1), 28)
        # Entry/Exit effects always execute once, even if corrupt project data
        # contains a repetition count.
        self.assertEqual(title_animation_duration_frames(slide, 100, 8), 14)
        self.assertEqual(inferred_title_animation_speed(shake, 42, 3), 100)

    def test_repeated_shake_is_preserved_in_project_and_export_graph(self) -> None:
        project, engine, title = self._project()
        engine.set_title_animation(
            title.id,
            "accent",
            "shake",
            42,
            {"speed_percent": 100, "repetitions": 3},
        )
        restored = Project.from_dict(json.loads(json.dumps(project.to_dict())))
        restored_slot = restored.timeline.title_clips[0].animation.accent
        self.assertEqual(restored_slot.parameters["speed_percent"], 100)
        self.assertEqual(restored_slot.parameters["repetitions"], 3)

        graph: list[str] = []
        append_title_track_layers(
            graph,
            "base",
            restored,
            track=None,
            output_width=1920,
            output_height=1080,
            fps="30/1",
            title_inputs={title.id: TitleLayerInput(0, 640, 180, 1.0)},
            namespace="gallery_",
        )
        joined = ";".join(graph)
        self.assertIn("mod(", joined)
        self.assertIn("*3,1)", joined)
        self.assertIn("sin(10*PI", joined)
        self.assertIn(":eval=frame:", joined)

    def test_three_shake_cycles_are_visible_in_the_reader_runtime(self) -> None:
        project, engine, title = self._project()
        engine.set_title_animation(
            title.id,
            "accent",
            "shake",
            42,
            {"speed_percent": 100, "repetitions": 3},
        )
        values = []
        for frame in range(120):
            time_us = round(frame * 1_000_000 / 30)
            values.append(
                effective_title_values(
                    title, time_us, 30, 1, 1920, 1080
                )["position_x"]
            )
        sign_changes = sum(
            (left < 0 < right) or (left > 0 > right)
            for left, right in zip(values, values[1:])
        )
        self.assertGreaterEqual(sign_changes, 12)
        self.assertGreater(max(values), 12.0)
        self.assertLess(min(values), -12.0)

    def test_four_pulses_are_distributed_across_a_four_second_title(self) -> None:
        project, engine, title = self._project()
        engine.set_title_animation(
            title.id,
            "accent",
            "pulse",
            64,
            {"speed_percent": 100, "repetitions": 4},
        )
        values = [
            effective_title_values(
                title,
                round(frame * 1_000_000 / 30),
                30,
                1,
                1920,
                1080,
            )["scale_percent"]
            for frame in range(120)
        ]
        # Every one-second quarter contains one complete visible pulse. The
        # fourth cycle therefore reaches the end instead of stopping early.
        for start in (0, 30, 60, 90):
            quarter = values[start:start + 30]
            self.assertGreater(max(quarter), 103.5)
            self.assertLess(quarter[0], 100.8)
        self.assertLess(values[-1], 100.8)

        expression = title_animation_property_expression(
            title,
            "scale_percent",
            "100",
            time_expression="t",
            fps_numerator=30,
            fps_denominator=1,
            frame_width=1920,
            frame_height=1080,
        )
        self.assertIn("between(", expression)
        self.assertIn(",0,119)", expression)
        self.assertIn("*4,1)", expression)

    def test_repeated_speed_reshapes_cycles_without_changing_their_cadence(self) -> None:
        _project, engine, title = self._project()
        engine.set_title_animation(
            title.id,
            "accent",
            "pulse",
            32,
            {"speed_percent": 200, "repetitions": 4},
        )
        starts = []
        ends = []
        for frame in (0, 30, 60, 90):
            starts.append(effective_title_values(
                title, round(frame * 1_000_000 / 30), 30, 1, 1920, 1080
            )["scale_percent"])
        for frame in (29, 59, 89, 119):
            ends.append(effective_title_values(
                title, round(frame * 1_000_000 / 30), 30, 1, 1920, 1080
            )["scale_percent"])
        self.assertTrue(all(value < 101.0 for value in starts + ends))
        expression = title_animation_property_expression(
            title,
            "scale_percent",
            "100",
            time_expression="t",
            fps_numerator=30,
            fps_denominator=1,
            frame_width=1920,
            frame_height=1080,
        )
        self.assertIn("pow(", expression)
        self.assertIn("*4,1)", expression)

    def test_packaged_editor_uses_two_column_cards_and_visible_controls(self) -> None:
        source = (
            Path(__file__).parents[2]
            / "src"
            / "cuvio"
            / "ui"
            / "text_panel_widget.py"
        ).read_text(encoding="utf-8")
        self.assertIn('QGroupBox("Composition actuelle")', source)
        self.assertIn("QTabWidget()", source)
        self.assertIn("self._category_tabs.addTab(section, label)", source)
        self.assertIn("background:#5424a8", source)
        self.assertIn("gallery.addWidget(card, index // 2, index % 2)", source)
        self.assertIn('QLabel("Vitesse")', source)
        self.assertIn('QLabel("Répétitions")', source)
        self.assertIn('button.setText(_DIRECTION_GLYPHS[direction])', source)
        self.assertIn('QLabel("ACTIF")', source)
        self.assertIn('QPushButton("Retirer")', source)


if __name__ == "__main__":
    unittest.main()
