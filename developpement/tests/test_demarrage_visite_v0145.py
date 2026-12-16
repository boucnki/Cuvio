"""V0.14.5 : écran vide utile, exemple fourni, projets récents, visite guidée."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QSettings, Qt, QUrl  # noqa: E402
from PySide6.QtGui import QKeyEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from cuvio.core.models import Project  # noqa: E402
from cuvio.services.examples import example_video, examples_dir  # noqa: E402

from test_registre_commandes_v0140 import _WindowCase  # noqa: E402

S = 1_000_000


class _TempSettings(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        QSettings.setDefaultFormat(QSettings.Format.IniFormat)
        QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope,
                          tempfile.mkdtemp(prefix="cdstart-"))


class ExampleFilesTests(unittest.TestCase):
    def test_the_example_video_ships_with_cuvio(self) -> None:
        video = example_video()
        self.assertIsNotNone(video)
        self.assertEqual(video.parent, examples_dir())
        self.assertLess(video.stat().st_size, 2_000_000)      # léger dans le ZIP

    def test_a_missing_folder_gives_none(self) -> None:
        os.environ["CUVIO_EXAMPLES"] = tempfile.mkdtemp(prefix="cdnoex-")
        try:
            self.assertIsNone(example_video())
        finally:
            os.environ.pop("CUVIO_EXAMPLES", None)


class RecentProjectsTests(_TempSettings):
    def test_remember_order_limit_and_forget(self) -> None:
        from cuvio.services.recent_projects import (
            RECENT_LIMIT, forget_project, recent_projects, remember_project,
        )

        root = Path(tempfile.mkdtemp(prefix="cdrec-"))
        files = []
        for index in range(RECENT_LIMIT + 2):
            path = root / f"p{index}.cuvio.json"
            path.write_text("{}", encoding="utf-8")
            remember_project(path)
            files.append(path.resolve())
        listed = recent_projects()
        self.assertEqual(len(listed), RECENT_LIMIT)
        self.assertEqual(listed[0], files[-1])
        remember_project(files[-3])                 # remonte en tête, sans doublon
        self.assertEqual(recent_projects()[0], files[-3])
        self.assertEqual(len(recent_projects()), RECENT_LIMIT)
        files[-1].unlink()
        self.assertNotIn(files[-1], recent_projects())
        self.assertIn(files[-1], recent_projects(existing_only=False))
        forget_project(files[-3])
        self.assertNotIn(files[-3], recent_projects())


class ControllerExampleTests(_TempSettings):
    def test_the_example_project_is_a_ready_short(self) -> None:
        from cuvio.controllers.app_controller import AppController

        class _Playback:
            timeline_position_us = 0

            def __getattr__(self, name):
                return lambda *a, **k: None

        controller = AppController(playback=_Playback())
        self.assertTrue(controller.open_example_project())
        project = controller.project
        self.assertEqual(project.name, "Exemple Cuvio")
        self.assertEqual((project.settings.width, project.settings.height), (1080, 1920))
        self.assertEqual(len(project.media), 1)
        self.assertEqual(len(project.timeline.clips), 1)
        clip = project.timeline.clips[0]
        self.assertAlmostEqual(clip.duration_us / S, 22.0, delta=0.1)
        self.assertAlmostEqual(clip.scale_percent, 100.0)        # déjà en 9:16 : remplit
        self.assertFalse(controller.history.can_undo)
        self.assertFalse(controller.dirty)
        media = next(iter(project.media.values()))
        self.assertTrue(media.fingerprint)


class TourStateTests(_TempSettings):
    def test_tour_done_flag(self) -> None:
        from cuvio.ui.guided_tour import set_tour_done, tour_done

        self.assertFalse(tour_done())
        set_tour_done(True)
        self.assertTrue(tour_done())
        set_tour_done(False)
        self.assertFalse(tour_done())


class WindowStartTests(_WindowCase):
    def setUp(self) -> None:
        super().setUp()
        self._reset()

    def tearDown(self) -> None:
        tour = getattr(self.window, "tour", None)
        if tour is not None and tour.isVisible():
            tour.close_tour(False)
        self._reset()

    def _reset(self) -> None:
        controller = self.window.controller
        controller.project = Project()
        controller.project_path = None
        controller.timeline_engine.timeline = controller.project.timeline
        controller.history.clear()
        controller._emit_history()
        controller._set_dirty(False)
        self.window.playback.set_project(controller.project)
        controller._emit_full_project()
        self.app.processEvents()

    def test_the_start_panel_is_gone_v0146(self) -> None:
        # V0.14.6 : plus d'écran « Commencer » ; Nouveau projet ouvre un montage vide.
        self.assertIsNone(getattr(self.window, "start_panel", None))
        with self.assertRaises(ImportError):
            __import__("cuvio.ui.start_panel")

    def test_opening_the_example_selects_the_clip(self) -> None:
        self.window._open_example()
        self.app.processEvents()
        clips = self.window.controller.project.timeline.clips
        self.assertEqual(self.window.timeline_panel.selected_clip_ids, [clips[0].id])
        self._reset()

    def test_recent_projects_are_listed_and_a_vanished_one_is_forgotten(self) -> None:
        from cuvio.services.recent_projects import recent_projects, remember_project

        folder = Path(tempfile.mkdtemp(prefix="cdrecw-"))
        saved = folder / "Mon film.cuvio.json"
        self.window.controller.save_project(saved)
        self._reset()
        self.window._refresh_recent_projects()
        names = [a.text() for a in self.window.recent_menu.actions()]
        self.assertIn("Mon film", names)          # Fichier › Projets récents (V0.14.6)
        gone = folder / "Disparu.cuvio.json"
        gone.write_text("{}", encoding="utf-8")
        remember_project(gone)
        gone.unlink()
        self.window._open_recent_project(str(gone))
        self.assertNotIn(gone.resolve(), recent_projects(existing_only=False))
        self.window._open_recent_project(str(saved))
        self.assertEqual(self.window.controller.project_path, saved.resolve())

    def test_the_tour_has_five_steps_and_walks_with_the_keyboard(self) -> None:
        window = self.window
        window.start_tour()
        tour = window.tour
        self.assertTrue(tour.isVisible())
        self.assertEqual(len(tour.steps), 5)
        self.assertEqual(tour.counter.text(), "Étape 1 sur 5")
        self.assertFalse(tour.target_rect().isNull())
        self.assertTrue(tour.action_button.isVisible() or not tour.action_button.isHidden())
        ran: list[str] = []
        self.commands.commandRun.connect(ran.append)
        try:
            for _ in range(3):
                QApplication.sendEvent(tour, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Right,
                                                       Qt.KeyboardModifier.NoModifier))
            self.assertEqual(tour.index, 3)
            self.assertIs(window.sidebar_tabs.currentWidget(), window.ai_tab)   # Outils IA
            QApplication.sendEvent(tour, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Left,
                                                   Qt.KeyboardModifier.NoModifier))
            self.assertEqual(tour.index, 2)
            override = QKeyEvent(QEvent.Type.ShortcutOverride, Qt.Key.Key_Space,
                                 Qt.KeyboardModifier.NoModifier)
            QApplication.sendEvent(tour, override)
            self.assertTrue(override.isAccepted())        # Espace ne lance pas la lecture
            tour.go(4)
            self.assertEqual(tour.next_button.text(), "Terminer")
            done: list[bool] = []
            tour.finished.connect(done.append)
            tour.next()
            self.assertEqual(done, [True])
            self.assertFalse(tour.isVisible())
        finally:
            self.commands.commandRun.disconnect(ran.append)
        self.assertNotIn("play.toggle", ran)

    def test_the_first_step_can_open_the_example(self) -> None:
        self.window.start_tour()
        tour = self.window.tour
        tour.go(0)
        tour.action_button.click()
        self.app.processEvents()
        self.assertEqual(len(self.window.controller.project.timeline.clips), 1)
        tour.close_tour(False)

    def test_the_tour_does_not_start_by_itself_in_tests_or_once_seen(self) -> None:
        from cuvio.ui.guided_tour import set_tour_done

        os.environ["CUVIO_NO_TOUR"] = "1"
        self.window._maybe_start_tour()
        self.assertFalse(getattr(self.window, "tour", None) is not None
                         and self.window.tour.isVisible())
        os.environ.pop("CUVIO_NO_TOUR")
        try:
            set_tour_done(True)
            self.window._maybe_start_tour()
            self.assertFalse(getattr(self.window, "tour", None) is not None
                             and self.window.tour.isVisible())
        finally:
            os.environ["CUVIO_NO_TOUR"] = "1"

    def test_new_commands_are_registered_without_conflict(self) -> None:
        registry = self.commands.registry
        for command_id in ("help.tour", "help.example"):
            self.assertIn(command_id, registry)
            self.assertTrue(registry.get(command_id).description)
        self.assertEqual(registry.shortcut_conflicts(), {})


if __name__ == "__main__":
    unittest.main()
