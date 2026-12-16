from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QColor, QMouseEvent
    from PySide6.QtWidgets import QApplication
except ImportError:
    PYSIDE_AVAILABLE = False
else:
    PYSIDE_AVAILABLE = True
    from cuvio.core.models import Project, TitleStyle
    from cuvio.engines.timeline_engine import TimelineEngine
    from cuvio.infrastructure.ffmpeg_tools import FFmpegTools
    from cuvio.services.live_preview_service import LivePreviewService
    from cuvio.ui.text_panel_widget import TextPanelWidget
    from cuvio.ui.video_monitor import FrameCanvas


@unittest.skipUnless(PYSIDE_AVAILABLE, "PySide6 est requis pour les tests GUI")
class TitleDirectManipulationV0465Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def _project(self) -> tuple[Project, object]:
        project = Project()
        title = TimelineEngine(project.timeline).insert_title(
            "Titre net",
            0,
            2_000_000,
            style=TitleStyle(
                font_family="DejaVu Sans",
                font_size_px=96,
                fill_rgba=(0.9, 0.3, 0.2, 1.0),
            ),
        )
        return project, title

    def test_left_editor_reflects_the_selected_title(self) -> None:
        project, title = self._project()
        panel = TextPanelWidget()
        panel.set_title(project, title.id)
        self.assertEqual(panel.text_input.toPlainText(), "Titre net")
        self.assertEqual(panel.font_input.currentFont().family(), "DejaVu Sans")
        self.assertEqual(panel.size_input.value(), 96)
        self.assertEqual(panel._color.name(), QColor.fromRgbF(*title.style.fill_rgba).name())

        changes: list[tuple[str, dict[str, object]]] = []
        panel.changeRequested.connect(lambda title_id, values: changes.append((title_id, values)))
        panel.text_input.setPlainText("Même valeur à gauche")
        panel.flush_pending()
        self.assertEqual(changes[-1][0], title.id)
        self.assertEqual(changes[-1][1]["text"], "Même valeur à gauche")

    def test_monitor_selects_and_drags_a_title(self) -> None:
        project, title = self._project()
        canvas = FrameCanvas()
        canvas.resize(960, 540)
        canvas.set_frame(bytes(480 * 270 * 3), 480, 270)
        canvas.set_context(project, None, 500_000, title_id=None)
        geometry = canvas._title_geometry(title)
        self.assertIsNotNone(geometry)
        assert geometry is not None
        center = geometry["center"]
        selected: list[str] = []
        previews: list[dict[str, object]] = []
        commits: list[dict[str, object]] = []
        canvas.titleSelected.connect(selected.append)
        canvas.titleTransformPreviewRequested.connect(
            lambda _title_id, values: previews.append(values)
        )
        canvas.titleTransformCommitted.connect(
            lambda _title_id, values: commits.append(values)
        )

        press = QMouseEvent(
            QEvent.Type.MouseButtonPress, center, center,
            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        canvas.mousePressEvent(press)
        destination = QPointF(center.x() + 40, center.y() + 20)
        move = QMouseEvent(
            QEvent.Type.MouseMove, destination, destination,
            Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        canvas.mouseMoveEvent(move)
        release = QMouseEvent(
            QEvent.Type.MouseButtonRelease, destination, destination,
            Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        canvas.mouseReleaseEvent(release)
        self.assertEqual(selected, [title.id])
        self.assertTrue(commits)
        self.assertGreater(float(commits[-1]["position_x"]), 0.0)
        self.assertGreater(float(commits[-1]["position_y"]), 0.0)

    def test_low_resolution_preview_does_not_bake_title_textures(self) -> None:
        project, _title = self._project()
        service = LivePreviewService(FFmpegTools("ffmpeg", "ffprobe"))
        command, _clips, _transitions, _packages, titles = (
            service._base_video_input_command(project, False)
        )
        self.assertEqual(titles, {})
        self.assertNotIn("title-textures-v1", " ".join(command))


if __name__ == "__main__":
    unittest.main()
