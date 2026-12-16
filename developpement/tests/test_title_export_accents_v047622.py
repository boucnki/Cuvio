from __future__ import annotations

import re
import unittest

from cuvio.core.models import Project
from cuvio.engines.render_plan import (
    MAX_STILL_RENDER_DIMENSION,
    TitleLayerInput,
    append_title_track_layers,
    title_scale_safety_factor,
)
from cuvio.engines.timeline_engine import TimelineEngine
from cuvio.engines.title_animation_runtime import effective_title_values


class TitleExportAccentsV047622Tests(unittest.TestCase):
    def _diagnostic_title(self, effect_id: str):
        project = Project()
        project.settings.width = 3840
        project.settings.height = 2160
        project.settings.fps_numerator = 30
        project.settings.fps_denominator = 1
        engine = TimelineEngine(project.timeline)
        title = engine.insert_title("Ciel", 1_733_333, 5_000_000)
        title.position_x = 721.983
        title.position_y = 456.992
        title.scale_percent = 861.3936
        engine.set_title_animation(title.id, "accent", effect_id, 50, {})
        return project, title

    def _graph(self, project: Project, title) -> str:
        graph: list[str] = []
        output, count = append_title_track_layers(
            graph,
            "base",
            project,
            track=None,
            output_width=1920,
            output_height=1080,
            fps="30/1",
            title_inputs={title.id: TitleLayerInput(0, 3226, 200, 1.0)},
            namespace="accent_",
        )
        self.assertEqual((output, count), ("accent_title0mix", 1))
        return ";".join(graph)

    def test_breathing_survives_the_large_title_texture_limiter(self) -> None:
        project, title = self._diagnostic_title("breathing")
        graph = self._graph(project, title)

        self.assertIn("sin(2*PI*3", graph)
        self.assertIn("eval=frame:flags=bicubic", graph)
        # Regression: the former per-frame limiter was the exact inverse of
        # the Breathing scale and therefore flattened the exported animation.
        self.assertNotIn("8192/(iw*max", graph)
        self.assertNotIn("sqrt(16000000/", graph)

        match = re.search(r"\*([0-9]+\.[0-9]{9})/2\)\*2\)'", graph)
        self.assertIsNotNone(match)
        safety = float(match.group(1))
        self.assertLess(safety, 1.0)

        base_width = 3226 * 0.5 * 8.613936 * safety
        peak_width = base_width * 1.025
        self.assertGreater(peak_width, base_width)
        self.assertLessEqual(peak_width, MAX_STILL_RENDER_DIMENSION + 0.01)
        self.assertLessEqual(peak_width * (200 * 0.5 * 8.613936 * 1.025 * safety), 16_000_000.01)

    def test_shake_is_evaluated_per_frame_and_visible_after_4k_downscale(self) -> None:
        project, title = self._diagnostic_title("shake")
        graph = self._graph(project, title)

        self.assertIn("sin(10*PI", graph)
        self.assertIn("sin(14*PI", graph)
        self.assertIn(":eval=frame:", graph)

        effect_range = title.animation_plan(30, 1).range_for("accent")
        self.assertIsNotNone(effect_range)
        displacements = []
        for frame in range(effect_range.start_frame, effect_range.end_frame):
            timestamp_us = title.timeline_start_us + round(frame * 1_000_000 / 30)
            values = effective_title_values(
                title,
                timestamp_us,
                30,
                1,
                project.settings.width,
                project.settings.height,
            )
            displacements.append(abs(values["position_x"] - title.position_x))
        # 24 project pixels become 12 output pixels at 1080p. The sampled
        # waveform must retain enough motion to survive video compression.
        self.assertGreater(max(displacements) * 0.5, 9.0)

    def test_static_safety_factor_never_exceeds_dimension_or_pixel_limits(self) -> None:
        factor = title_scale_safety_factor(5000, 1200, 3.0, 4.0)
        width = 5000 * 3.0 * factor
        height = 1200 * 4.0 * factor
        self.assertLessEqual(width, MAX_STILL_RENDER_DIMENSION + 0.01)
        self.assertLessEqual(height, MAX_STILL_RENDER_DIMENSION + 0.01)
        self.assertLessEqual(width * height, 16_000_000.01)


if __name__ == "__main__":
    unittest.main()
