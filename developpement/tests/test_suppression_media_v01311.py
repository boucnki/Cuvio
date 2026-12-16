"""V0.13.11 : Suppr retire un média de la bibliothèque ; un média manquant non
utilisé n'empêche plus l'export."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, Qt  # noqa: E402
from PySide6.QtGui import QKeyEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from cuvio.core.models import MediaAsset, Project, TimelineClip  # noqa: E402
from cuvio.engines.export_engine import ExportEngine, ExportError  # noqa: E402

S = 1_000_000


def _media(media_id: str, path: str) -> MediaAsset:
    return MediaAsset(id=media_id, source_path=path, filename=Path(path).name,
                      duration_us=2 * S, width=320, height=180, fps_numerator=10,
                      has_video=True)


def _project() -> Project:
    project = Project()
    project.media["used"] = _media("used", str(Path(tempfile.gettempdir()) / "cd_used_absent.mp4"))
    project.media["gone"] = _media("gone", "/nulle/part/ancien.mp4")
    project.timeline.clips.append(
        TimelineClip(id="c", media_id="used", timeline_start_us=0, source_in_us=0,
                     source_out_us=2 * S))
    return project


class ControllerRemoveMediaTests(unittest.TestCase):
    def _controller(self):
        from cuvio.controllers.app_controller import AppController

        app = QApplication.instance() or QApplication([])
        self.assertIsNotNone(app)
        controller = AppController(playback=_FakePlayback())
        controller.project = _project()
        controller.timeline_engine.project = controller.project
        return controller

    def test_unused_media_is_removed_and_undo_brings_it_back(self) -> None:
        controller = self._controller()
        errors: list[str] = []
        controller.errorOccurred.connect(errors.append)
        self.assertEqual(controller.remove_media(["gone"]), 1)
        self.assertNotIn("gone", controller.project.media)
        self.assertIn("used", controller.project.media)
        self.assertEqual(errors, [])
        controller.undo()
        self.assertIn("gone", controller.project.media)

    def test_media_used_in_the_timeline_stays_and_says_why(self) -> None:
        controller = self._controller()
        errors: list[str] = []
        controller.errorOccurred.connect(errors.append)
        self.assertEqual(controller.remove_media(["used"]), 0)
        self.assertIn("used", controller.project.media)
        self.assertTrue(errors and "utilisé dans le montage" in errors[0])

    def test_a_mixed_selection_removes_only_what_it_can(self) -> None:
        controller = self._controller()
        errors: list[str] = []
        controller.errorOccurred.connect(errors.append)
        self.assertEqual(controller.remove_media(["used", "gone", "inconnu"]), 1)
        self.assertEqual(set(controller.project.media), {"used"})
        self.assertEqual(len(errors), 1)


class _FakePlayback:
    timeline_position_us = 0

    def __getattr__(self, name):
        return lambda *a, **k: None


class MediaListDeleteKeyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def _widget(self):
        from cuvio.ui.media_library_widget import MediaLibraryWidget

        widget = MediaLibraryWidget()
        widget.set_media(_project().media)
        return widget

    def _key(self, widget, kind, key) -> QKeyEvent:
        event = QKeyEvent(kind, key, Qt.KeyboardModifier.NoModifier)
        if kind == QEvent.Type.ShortcutOverride:
            widget.list_widget.event(event)
        else:
            widget.list_widget.keyPressEvent(event)
        return event

    def test_delete_asks_to_remove_the_selected_media(self) -> None:
        widget = self._widget()
        asked: list[list[str]] = []
        widget.removeRequested.connect(asked.append)
        widget.list_widget.selectAll()
        self._key(widget, QEvent.Type.KeyPress, Qt.Key.Key_Delete)
        self.assertEqual(len(asked), 1)
        self.assertEqual(set(asked[0]), {"used", "gone"})

    def test_delete_does_nothing_without_a_selection(self) -> None:
        widget = self._widget()
        asked: list = []
        widget.removeRequested.connect(asked.append)
        widget.list_widget.clearSelection()
        self._key(widget, QEvent.Type.KeyPress, Qt.Key.Key_Delete)
        self.assertEqual(asked, [])

    def test_delete_is_kept_from_the_window_shortcut_only_with_a_selection(self) -> None:
        widget = self._widget()
        widget.list_widget.clearSelection()
        self.assertFalse(self._key(widget, QEvent.Type.ShortcutOverride,
                                   Qt.Key.Key_Delete).isAccepted())
        widget.list_widget.selectAll()
        self.assertTrue(self._key(widget, QEvent.Type.ShortcutOverride,
                                  Qt.Key.Key_Delete).isAccepted())


class ExportMissingMediaTests(unittest.TestCase):
    def _engine(self):
        engine = ExportEngine.__new__(ExportEngine)
        engine.tools = type("T", (), {"ffmpeg": "ffmpeg"})()
        engine.parallel_segments = False
        return engine

    def test_a_missing_media_outside_the_timeline_does_not_block(self) -> None:
        project = _project()
        project.media["used"].source_path = __file__          # présent
        project.media["used"].filename = Path(__file__).name
        try:
            self._engine()._export_staged(project, Path(tempfile.mkdtemp()) / "x.mp4")
        except ExportError as exc:
            self.assertNotIn("Médias introuvables", str(exc))
        except Exception:  # noqa: BLE001 - la suite de l'export n'est pas l'objet du test
            pass

    def test_a_missing_media_used_in_the_timeline_still_blocks(self) -> None:
        project = _project()
        project.media["used"].source_path = "/nulle/part/utilise.mp4"
        project.media["used"].filename = "utilise.mp4"
        with self.assertRaises(ExportError) as caught:
            self._engine()._export_staged(project, Path(tempfile.mkdtemp()) / "x.mp4")
        message = str(caught.exception)
        self.assertIn("utilise.mp4", message)
        self.assertNotIn("ancien.mp4", message)


if __name__ == "__main__":
    unittest.main()
