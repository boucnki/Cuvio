"""V0.14.2 : mode Simple / Avancé, groupes « Avancé ▸ », Assistant, icônes de la
timeline et menu « ⋯ »."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QWidget  # noqa: E402

from cuvio.core.models import MediaAsset, Project, TimelineClip  # noqa: E402

from test_registre_commandes_v0140 import _WindowCase  # noqa: E402

S = 1_000_000


def _settings_file() -> str:
    return os.path.join(tempfile.mkdtemp(prefix="cdmode-"), "t.ini")


class _ModeCase(unittest.TestCase):
    """QSettings jetables et mode remis à Simple après chaque test."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        from cuvio.ui import ui_mode as module

        QSettings.setDefaultFormat(QSettings.Format.IniFormat)
        QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope,
                          tempfile.mkdtemp(prefix="cdmodeset-"))
        self.module = module
        module.ui_mode().set_simple(True, save=False)

    def tearDown(self) -> None:
        self.module.ui_mode().set_simple(True, save=False)


class UiModeTests(_ModeCase):
    def test_simple_mode_is_withdrawn_v0146(self) -> None:
        # V0.14.6 : retiré pour l'instant ; tout reste visible.
        from cuvio.ui.ui_mode import ui_mode

        mode = ui_mode()
        self.assertTrue(mode.advanced)
        mode.set_simple(True)
        self.assertFalse(mode.simple)

    def test_moving_a_widget_into_the_group_leaves_its_old_layout(self) -> None:
        from PySide6.QtWidgets import QVBoxLayout

        from cuvio.ui.ui_mode import AdvancedGroup

        host = QWidget()
        layout = QVBoxLayout(host)
        label = QLabel("x")
        layout.addWidget(label)
        group = AdvancedGroup("Avancé")
        layout.addWidget(group)
        group.add(label)
        self.assertEqual(layout.indexOf(label), -1)
        self.assertEqual(group.widgets(), [label])
        host.deleteLater()


class InspectorModeTests(_ModeCase):
    def _inspector(self):
        from cuvio.ui.clip_inspector_widget import ClipInspectorWidget

        widget = ClipInspectorWidget()
        widget.show()
        self.app.processEvents()
        return widget

class _Playback:
    def __init__(self) -> None:
        self.timeline_position_us = 0

    def seek_timeline(self, position) -> None:
        self.timeline_position_us = int(position)

    def __getattr__(self, name):
        return lambda *a, **k: None


class FrameSequenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def _controller(self):
        from cuvio.controllers.app_controller import AppController

        controller = AppController(playback=_Playback())
        project = Project()
        project.media["wide"] = MediaAsset(
            id="wide", source_path=str(Path(tempfile.gettempdir()) / "cd142.mp4"),
            filename="cd142.mp4", duration_us=10 * S, width=1920, height=1080,
            fps_numerator=30, has_video=True)
        project.media["snd"] = MediaAsset(
            id="snd", source_path=str(Path(tempfile.gettempdir()) / "cd142.wav"),
            filename="cd142.wav", duration_us=10 * S, width=0, height=0, fps_numerator=0,
            has_audio=True)
        project.timeline.clips.append(TimelineClip(
            id="a", media_id="wide", timeline_start_us=0, source_in_us=0, source_out_us=5 * S))
        project.timeline.clips.append(TimelineClip(
            id="b", media_id="wide", timeline_start_us=5 * S, source_in_us=0, source_out_us=5 * S))
        project.timeline.clips.append(TimelineClip(
            id="s", media_id="snd", timeline_start_us=0, source_in_us=0, source_out_us=5 * S,
            track=2))
        controller.project = project
        controller.timeline_engine.timeline = project.timeline
        return controller

    def test_vertical_framing_fills_every_video_clip_in_one_undo(self) -> None:
        controller = self._controller()
        self.assertEqual(controller.frame_sequence("9:16"), 2)
        settings = controller.project.settings
        self.assertEqual((settings.width, settings.height), (1080, 1920))
        clips = {c.id: c for c in controller.project.timeline.clips}
        # 100 % = le média tient dans le cadre ; remplir un cadre 9:16 avec du 16:9
        # demande le rapport des deux formats (≈ 316 %), comme « Remplir » de l'inspecteur.
        from cuvio.core.transform_geometry import fit_fill_scale_percent

        expected = fit_fill_scale_percent(1920, 1080, 1080, 1920, fill=True)
        self.assertAlmostEqual(clips["a"].scale_percent, expected, delta=0.5)
        self.assertGreater(expected, 300)
        self.assertAlmostEqual(clips["b"].scale_percent, clips["a"].scale_percent)
        self.assertEqual((clips["a"].position_x, clips["a"].position_y), (0.0, 0.0))
        self.assertEqual(controller.history.undo_label, "Cadrage en 9:16")
        controller.undo()
        settings = controller.project.settings
        self.assertEqual((settings.width, settings.height), (1920, 1080))
        clips = {c.id: c for c in controller.project.timeline.clips}
        self.assertEqual(clips["a"].scale_percent, 100.0)

    def test_an_unknown_format_is_refused(self) -> None:
        controller = self._controller()
        errors: list[str] = []
        controller.errorOccurred.connect(errors.append)
        self.assertEqual(controller.frame_sequence("3:2"), 0)
        self.assertTrue(errors)


class WindowModeTests(_WindowCase):
    def setUp(self) -> None:
        super().setUp()
        from cuvio.ui.ui_mode import ui_mode

        self.mode = ui_mode()
        self.mode.set_simple(True, save=False)
        self.app.processEvents()

    def tearDown(self) -> None:
        self.mode.set_simple(True, save=False)

    def test_timeline_toolbar_labels_and_tooltips(self) -> None:
        panel = self.window.timeline_panel
        for action, glyph in ((panel.cut_button, "Couper"), (panel.delete_button, "⌫"),
                              (panel.ripple_button, "⇤"), (panel.snap_button, "Aimant"),
                              (panel.follow_button, "Suivi"), (panel.fit_button, "Tout voir"),
                              (panel.maximize_button, "⛶")):
            self.assertEqual(action.text(), glyph)
            self.assertTrue(action.toolTip())
        self.assertIn("(C)", panel.cut_button.toolTip())

    def test_the_corner_menu_lists_the_other_tools(self) -> None:
        menu = self.commands.context_menu("timeline_tools")
        texts = [a.text() for a in menu.actions() if not a.isSeparator()]
        for expected in ("Ajouter une piste vidéo", "Suivi de la tête de lecture", "Aimant",
                         "Voir toute la séquence"):
            self.assertIn(expected, texts)
        follow = next(a for a in menu.actions() if a.text() == "Suivi de la tête de lecture")
        self.assertTrue(follow.isCheckable())
        self.assertEqual(follow.isChecked(), self.window.timeline_panel.follow_enabled)

    def test_follow_and_snap_commands_toggle_the_timeline(self) -> None:
        panel = self.window.timeline_panel
        before = panel.follow_enabled
        self.commands.trigger("timeline.follow")
        self.assertEqual(panel.follow_enabled, not before)
        self.commands.trigger("timeline.follow")
        self.assertEqual(panel.follow_enabled, before)
        snap = panel.snap_button.isChecked()
        self.commands.trigger("timeline.snapping")
        self.assertEqual(panel.snap_button.isChecked(), not snap)
        self.commands.trigger("timeline.snapping")

if __name__ == "__main__":
    unittest.main()
