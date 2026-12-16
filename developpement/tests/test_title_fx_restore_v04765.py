"""V0.4.7.6.5 — lueur/ombre gaussiennes, flou de mouvement, annulation, diagnostic."""
from __future__ import annotations

import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from cuvio.core.models import ProjectSettings, TitleClip
from cuvio.engines.render_plan import directional_blur_geq


def _title() -> TitleClip:
    title = TitleClip(id="fx", text="98")
    title.style.font_family = "DejaVu Sans"
    title.style.font_size_px = 96
    return title


class SoftEffectsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def _render(self, title):
        from cuvio.services.title_texture_cache import (
            QtTitleTextureRenderer, SoftEffectsTitleRenderer,
        )
        return SoftEffectsTitleRenderer(QtTitleTextureRenderer()).render(
            title, ProjectSettings(width=1920, height=1080)
        )

    def test_glow_is_a_smooth_halo_with_same_canvas(self) -> None:
        import numpy as np

        plain = self._render(_title())
        glowing = _title()
        glowing.style.glow_rgba = (0.3, 1.0, 1.0, 0.8)
        glowing.style.glow_radius_px = 24
        texture = self._render(glowing)
        self.assertIn("softfx", texture.backend)
        alpha = np.frombuffer(texture.bgra_premultiplied, np.uint8).reshape(
            texture.height, texture.width, 4
        )[:, :, 3].astype(float)
        row = alpha[texture.height // 2]
        # A real Gaussian halo decreases monotonically away from the text:
        # no ring of stacked copies (the bug) on the outer side.
        left_edge = int(np.argmax(row > 200))
        outside = row[max(0, left_edge - 40):left_edge]
        self.assertTrue(np.all(np.diff(outside) >= -1.0))
        self.assertGreater(outside[-1], 30)
        self.assertGreater(texture.width, plain.width)  # margins reserved

    def test_shadow_follows_offset(self) -> None:
        import numpy as np

        title = _title()
        title.style.shadow_rgba = (0.0, 0.0, 0.0, 1.0)
        title.style.shadow_offset_x_px = 20
        title.style.shadow_offset_y_px = 0
        title.style.shadow_blur_px = 6
        texture = self._render(title)
        pixels = np.frombuffer(texture.bgra_premultiplied, np.uint8).reshape(
            texture.height, texture.width, 4
        )
        alpha = pixels[:, :, 3].astype(float)
        dark = (alpha > 40) & (pixels[:, :, 2] < 60)
        columns = np.nonzero(dark.any(axis=0))[0]
        white = np.nonzero(((pixels[:, :, 2] > 200) & (alpha > 200)).any(axis=0))[0]
        self.assertGreater(columns.max(), white.max())


class MotionBlurTests(unittest.TestCase):
    def test_alpha_weighted_and_dense(self) -> None:
        graph = directional_blur_geq("40", "0", 40)
        self.assertIn("*alpha(", graph)
        self.assertIn("max(", graph)
        self.assertGreaterEqual(graph.count("alpha(") , 25)
        self.assertIn("gblur", graph)
        small = directional_blur_geq("2", "0", 2)
        self.assertNotIn("gblur", small)


class RestoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_restore_brings_back_style_and_keeps_timeline_place(self) -> None:
        from cuvio.controllers.app_controller import AppController

        playback = mock.MagicMock()
        playback.timeline_position_us = 0
        controller = AppController(playback)
        title = controller.timeline_engine.insert_title("Avant", 0, 2_000_000)
        original = title.to_dict()
        style = title.style.to_dict()
        style["glow_radius_px"] = 30.0
        controller.update_title(title.id, {"text": "Après", "style": style, "position_x": 300.0})
        controller.move_title(title.id, 1_000_000, title.track)
        controller.restore_title(title.id, original)
        restored = controller.project.timeline.title_clips[0]
        self.assertEqual(restored.text, "Avant")
        self.assertEqual(restored.style.glow_radius_px, 0.0)
        self.assertEqual(restored.position_x, 0.0)
        self.assertEqual(restored.timeline_start_us, 1_000_000)

    def test_panel_button_enables_after_a_change(self) -> None:
        from cuvio.core.models import Project
        from cuvio.engines.timeline_engine import TimelineEngine
        from cuvio.ui.text_panel_widget import TitleInspectorPage

        project = Project()
        title = TimelineEngine(project.timeline).insert_title("Titre", 0, 2_000_000)
        page = TitleInspectorPage()
        page.set_title(project, title.id)
        self.assertFalse(page.restore_button.isEnabled())
        title.text = "Modifié"
        page.set_title(project, title.id)
        self.assertTrue(page.restore_button.isEnabled())
        sent = []
        page.restoreRequested.connect(lambda title_id, state: sent.append(state))
        page.restore_button.click()
        self.assertEqual(sent[0]["text"], "Titre")


class DiagnosticDiffTests(unittest.TestCase):
    def test_edits_are_journalled_as_before_after(self) -> None:
        import json
        import tempfile
        from pathlib import Path

        from cuvio.core.models import Project
        from cuvio.engines.timeline_engine import TimelineEngine
        from cuvio.services.diagnostic_service import DiagnosticService

        service = DiagnosticService(Path(tempfile.mkdtemp()) / "journal.log")
        project = Project()
        title = TimelineEngine(project.timeline).insert_title("98", 0, 2_000_000)
        service.project_snapshot(project, "controller_initialized")
        title.style.glow_radius_px = 24.0
        service.project_snapshot(project, "Modification du titre")
        lines = [json.loads(line) for line in service.path.read_text(encoding="utf-8").splitlines()]
        edit = lines[-1]
        self.assertEqual(edit["event"], "project_edit")
        self.assertEqual(edit["data"]["changes"], [{
            "path": f"titles[{title.id[:8]}].style.glow_radius_px",
            "before": 0.0, "after": 24.0,
        }])
        # A diff line is much smaller than a full snapshot.
        sizes = [len(line) for line in service.path.read_text(encoding="utf-8").splitlines()]
        self.assertLess(sizes[-1] * 5, sizes[0])


if __name__ == "__main__":
    unittest.main()
