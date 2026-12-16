"""V0.4.9.3 — clic sur la règle avec « Suivi », suppression multiple, dossier rangé."""
from __future__ import annotations

import os
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from cuvio.core.models import Project, SubtitleCue, SubtitleWord

ROOT = Path(__file__).resolve().parents[2]


def _cues(count: int = 4) -> list[SubtitleCue]:
    return [
        SubtitleCue(start, start + 900_000, f"Phrase {index}",
                    words=[SubtitleWord("Phrase", start, start + 400_000),
                           SubtitleWord(str(index), start + 400_000, start + 900_000)])
        for index, start in enumerate(range(1_000_000, 1_000_000 + count * 2_000_000, 2_000_000))
    ]


class _Duration:
    def __init__(self, project: Project, duration_us: int) -> None:
        self.patcher = mock.patch.object(
            type(project.timeline), "duration_us",
            new_callable=mock.PropertyMock, return_value=duration_us,
        )

    def __enter__(self):
        self.patcher.start()
        return self

    def __exit__(self, *exc):
        self.patcher.stop()


class RulerClickTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_click_near_right_edge_with_follow_seeks_where_clicked(self) -> None:
        from cuvio.ui.timeline_view import TimelineView

        project = Project()
        project.subtitles = [SubtitleCue(110_000_000, 111_000_000, "Fin")]
        with _Duration(project, 120_000_000):
            view = TimelineView()
            view.resize(800, 300)
            view.show()
            view.set_project(project)
            view.set_follow_enabled(True)
            view.setSceneRect(view.scene().sceneRect())  # offscreen: refresh the scroll range
            QApplication.processEvents()
            bar = view.horizontalScrollBar()
            self.assertGreater(bar.maximum(), 0)
            bar.setValue(0)
            seeks: list[int] = []
            view.seekRequested.connect(seeks.append)
            x = view.viewport().width() - 15
            expected_us = round(view.mapToScene(QPoint(x, 10)).x()
                                / view.pixels_per_second * 1_000_000)
            QTest.mousePress(view.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(x, 10))
            self.assertEqual(bar.value(), 0)  # no scroll while the button is down
            QTest.mouseRelease(view.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(x, 10))
            self.assertEqual(len(seeks), 1)
            self.assertLess(abs(seeks[0] - expected_us), 250_000)
            view.close()


class MultiDeleteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_controller_deletes_several_in_one_undo(self) -> None:
        from cuvio.controllers.app_controller import AppController

        playback = mock.MagicMock()
        playback.timeline_position_us = 0
        controller = AppController(playback)
        controller.set_subtitles(_cues())
        ids = [str(c.id) for c in controller.project.subtitles]
        self.assertEqual(controller.delete_subtitle_cues([ids[0], ids[2], "inconnu"]), 2)
        self.assertEqual([c.text for c in controller.project.subtitles], ["Phrase 1", "Phrase 3"])
        controller.undo()
        self.assertEqual(len(controller.project.subtitles), 4)
        self.assertEqual(controller.delete_subtitle_cues([]), 0)

    def test_view_keeps_several_captions_selected_and_deletes_them(self) -> None:
        from cuvio.ui.timeline_view import SubtitleGraphicsItem, TimelineView

        project = Project()
        project.subtitles = _cues()
        with _Duration(project, 20_000_000):
            view = TimelineView()
            view.resize(900, 300)
            view.show()
            view.set_project(project)
            QApplication.processEvents()
            items = sorted(
                (i for i in view.scene().items() if isinstance(i, SubtitleGraphicsItem)),
                key=lambda i: i.cue.start_us,
            )
            self.assertEqual(len(items), 4)
            items[3].setSelected(True)
            items[1].setSelected(True)
            QApplication.processEvents()
            self.assertEqual(view.selected_subtitle_ids,
                             [str(project.subtitles[1].id), str(project.subtitles[3].id)])
            received = []
            view.subtitlesDeleteRequested.connect(received.append)
            view.setFocus()
            QTest.keyClick(view, Qt.Key.Key_Delete)
            self.assertEqual(received, [[str(project.subtitles[1].id),
                                         str(project.subtitles[3].id)]])
            view.close()


class FolderTests(unittest.TestCase):
    def test_install_folder_root_is_tidy(self) -> None:
        names = {p.name for p in ROOT.iterdir()} - {
            "__pycache__", ".pytest_cache", ".venv", ".cuvio-runtime",
            "cuvio-install.log", "cuvio-runtime.txt", "tools", "build", "cuvio-build.log",
        }
        self.assertFalse([n for n in names if n.startswith("VALIDATION_")])
        self.assertFalse([n for n in names if n.endswith(".cmd")])
        for required in ("INSTALLER_CUVIO.bat", "LANCER_CUVIO.bat", "COMMENCER-ICI.txt",
                         "run_cuvio.py", "requirements.txt", "src", "resources"):
            self.assertIn(required, names)
        # V0.13.6 : + « exemples » (voix à nettoyer, pour essayer Son de la voix).
        self.assertLessEqual(len(names), 18)   # V0.18.0.1 : + INSTALLER_CLAUDE.bat
        self.assertTrue((ROOT / "developpement" / "versions").is_dir())

    def test_build_script_writes_dll_into_resources(self) -> None:
        script = (ROOT / "developpement" / "BUILD_NATIVE_TITLES.ps1").read_text(encoding="utf-8")
        self.assertIn('(Split-Path -Parent $Root) "resources\\native"', script)


if __name__ == "__main__":
    unittest.main()
