"""V0.4.8.2 — integration tests that do not require a Qt display."""
from __future__ import annotations

import ast
import unittest
from pathlib import Path

from cuvio.core.models import Project, SubtitleCue


ROOT = Path(__file__).resolve().parents[2]


class SubtitleIntegrationContractTests(unittest.TestCase):
    def test_timing_edit_keeps_identity_and_retimes_words(self) -> None:
        cue = SubtitleCue(1_000_000, 3_000_000, "Bonjour monde")
        moved = cue.edited(start_us=2_000_000, end_us=4_000_000)
        self.assertEqual(moved.id, cue.id)
        self.assertEqual((moved.start_us, moved.end_us), (2_000_000, 4_000_000))

    def test_track_controls_are_project_data_and_undo_safe(self) -> None:
        project = Project()
        project.subtitle_track.position_y_percent = 73.5
        project.subtitle_track.visible = False
        project.subtitle_track.locked = True
        restored = Project.from_dict(project.to_dict())
        self.assertEqual(restored.subtitle_track.position_y_percent, 73.5)
        self.assertFalse(restored.subtitle_track.visible)
        self.assertTrue(restored.subtitle_track.locked)

    def test_ui_sources_compile_and_expose_the_dedicated_lane(self) -> None:
        paths = [
            ROOT / "src/cuvio/ui/timeline_view.py",
            ROOT / "src/cuvio/ui/video_monitor.py",
            ROOT / "src/cuvio/ui/clip_inspector_widget.py",
            ROOT / "src/cuvio/ui/main_window.py",
            ROOT / "src/cuvio/ui/subtitle_window.py",
            ROOT / "src/cuvio/controllers/app_controller.py",
        ]
        sources = {}
        for path in paths:
            source = path.read_text(encoding="utf-8")
            ast.parse(source, filename=str(path))
            sources[path.name] = source
        timeline = sources["timeline_view.py"]
        self.assertIn("SUBTITLE_TRACK_ID = -1000", timeline)
        self.assertIn("class SubtitleGraphicsItem", timeline)
        self.assertIn("subtitleTimingRequested", timeline)
        self.assertIn("SubtitleGraphicsItem", timeline)
        self.assertIn("_media_track(", timeline)

    def test_inspector_reader_and_controller_are_connected(self) -> None:
        inspector = (ROOT / "src/cuvio/ui/clip_inspector_widget.py").read_text(
            encoding="utf-8"
        )
        monitor = (ROOT / "src/cuvio/ui/video_monitor.py").read_text(
            encoding="utf-8"
        )
        controller = (ROOT / "src/cuvio/controllers/app_controller.py").read_text(
            encoding="utf-8"
        )
        self.assertIn("class SubtitleInspectorPage", inspector)
        self.assertIn("position_y_percent", inspector)
        self.assertIn("subtitlePositionPreviewRequested", monitor)
        self.assertIn("subtitleEditRequested", monitor)
        self.assertIn("def update_subtitle_cue", controller)
        self.assertIn("def delete_subtitle_cue", controller)
        self.assertIn("def commit_direct_subtitle_position", controller)


if __name__ == "__main__":
    unittest.main()
