"""V0.14.1 : menus clic droit lus depuis le registre, touches façon Premiere
(Début / Fin, points de montage, Q / W, zoom, I / O) et éditeur de raccourcis."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings, Qt  # noqa: E402
from PySide6.QtGui import QKeySequence  # noqa: E402
from PySide6.QtWidgets import QApplication, QMenu, QSpinBox  # noqa: E402

from cuvio.core.commands import (  # noqa: E402
    SEPARATOR, CommandError, CommandRegistry, Submenu,
)
from cuvio.core.models import MediaAsset, Project, TimelineClip  # noqa: E402

from test_registre_commandes_v0140 import _WindowCase  # noqa: E402

S = 1_000_000


# -- cœur du registre (sans Qt) ------------------------------------------------------


def _registry() -> CommandRegistry:
    registry = CommandRegistry()
    for command_id, label, keys in (
        ("a", "Alpha", ("Q",)), ("b", "Bravo", ("W", "Ctrl+Shift+W")), ("c", "Charlie", ()),
    ):
        registry.add(command_id, label, "Test", lambda: None, shortcuts=keys)
    return registry


class RegistryContextTests(unittest.TestCase):
    def test_a_context_lists_its_commands_and_marks_them(self) -> None:
        registry = _registry()
        registry.set_context("clip", ("a", SEPARATOR, Submenu("Plus", ("b",)), "c"))
        self.assertEqual(registry.context_ids("clip"), ["a", "b", "c"])
        self.assertEqual(registry.get("b").contexts, ("clip",))
        registry.set_context("media", ("a",))
        self.assertEqual(registry.get("a").contexts, ("clip", "media"))
        self.assertEqual(registry.context_ids("absent"), [])

    def test_an_unknown_command_in_a_menu_is_refused(self) -> None:
        with self.assertRaises(CommandError):
            _registry().set_context("clip", ("a", "zzz"))

    def test_shortcut_overrides_are_remembered_against_the_defaults(self) -> None:
        registry = _registry()
        registry.remember_defaults()
        self.assertEqual(registry.shortcut_overrides(), {})
        registry.apply_shortcut_overrides({"a": ["shift+ctrl+a"], "c": ["F5"], "inconnu": ["F1"]})
        self.assertEqual(registry.get("a").shortcuts, ("Ctrl+Shift+A",))
        self.assertEqual(registry.shortcut_overrides(),
                         {"a": ["Ctrl+Shift+A"], "c": ["F5"]})
        self.assertEqual(registry.default_shortcuts["a"], ("Q",))

    def test_who_owns_a_shortcut(self) -> None:
        registry = _registry()
        self.assertEqual(registry.shortcut_owner("ctrl+shift+w").id, "b")
        self.assertIsNone(registry.shortcut_owner("Q", ignore="a"))
        self.assertIsNone(registry.shortcut_owner("F9"))


# -- contrôleur : points de montage et rognage Q / W ------------------------------------


class _Playback:
    def __init__(self) -> None:
        self.timeline_position_us = 0

    def seek_timeline(self, position) -> None:
        self.timeline_position_us = int(position)

    def __getattr__(self, name):
        return lambda *a, **k: None


def _project() -> Project:
    project = Project()
    project.media["m"] = MediaAsset(
        id="m", source_path=str(Path(tempfile.gettempdir()) / "cd141.mp4"), filename="cd141.mp4",
        duration_us=30 * S, width=320, height=180, fps_numerator=30, has_video=True)
    project.timeline.clips.append(TimelineClip(
        id="one", media_id="m", timeline_start_us=0, source_in_us=0, source_out_us=10 * S))
    project.timeline.clips.append(TimelineClip(
        id="two", media_id="m", timeline_start_us=10 * S, source_in_us=0, source_out_us=4 * S))
    return project


class ControllerEditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def _controller(self):
        from cuvio.controllers.app_controller import AppController

        playback = _Playback()
        controller = AppController(playback=playback)
        controller.project = _project()
        controller.timeline_engine.timeline = controller.project.timeline
        return controller, playback

    def _spans(self, controller) -> list[tuple[int, int]]:
        return [(c.timeline_start_us, c.timeline_end_us) for c in controller.project.timeline.clips]

    def test_trim_before_removes_the_start_and_closes_the_gap(self) -> None:
        controller, playback = self._controller()
        playback.timeline_position_us = 4 * S
        controller.ripple_trim_to(4 * S, "before")
        self.assertEqual(self._spans(controller), [(0, 6 * S), (6 * S, 10 * S)])
        self.assertEqual(controller.project.timeline.clips[0].source_in_us, 4 * S)
        self.assertEqual(playback.timeline_position_us, 0)

    def test_trim_after_removes_the_end_and_pulls_the_next_clip(self) -> None:
        controller, playback = self._controller()
        controller.ripple_trim_to(4 * S, "after")
        self.assertEqual(self._spans(controller), [(0, 4 * S), (4 * S, 8 * S)])
        self.assertEqual(playback.timeline_position_us, 4 * S)

    def test_one_undo_restores_everything(self) -> None:
        controller, _playback = self._controller()
        before = self._spans(controller)
        controller.ripple_trim_to(4 * S, "before")
        controller.undo()
        self.assertEqual(self._spans(controller), before)
        self.assertEqual(len(controller.project.timeline.clips), 2)
        controller.ripple_trim_to(4 * S, "after")
        controller.undo()
        self.assertEqual(self._spans(controller), before)

    def test_outside_a_clip_it_says_so_and_changes_nothing(self) -> None:
        controller, _playback = self._controller()
        errors: list[str] = []
        controller.errorOccurred.connect(errors.append)
        before = self._spans(controller)
        controller.ripple_trim_to(20 * S, "before")
        self.assertEqual(self._spans(controller), before)
        self.assertTrue(errors and "tête de lecture" in errors[0])

    def test_only_the_chosen_clip_is_trimmed(self) -> None:
        controller, _playback = self._controller()
        controller.project.timeline.clips.append(TimelineClip(
            id="other", media_id="m", timeline_start_us=0, source_in_us=0,
            source_out_us=10 * S, track=1))
        controller.timeline_engine.sort()
        controller.ripple_trim_to(4 * S, "before", ["one"])
        spans = sorted((c.track, c.timeline_start_us, c.timeline_end_us)
                       for c in controller.project.timeline.clips)
        self.assertEqual(spans, [(0, 0, 6 * S), (0, 6 * S, 10 * S), (1, 0, 10 * S)])

    def test_a_bad_side_is_refused(self) -> None:
        controller, _playback = self._controller()
        with self.assertRaises(ValueError):
            controller.ripple_trim_to(4 * S, "middle")

    def test_edit_points_and_navigation(self) -> None:
        controller, playback = self._controller()
        self.assertEqual(controller.edit_points(), [0, 10 * S, 14 * S])
        playback.timeline_position_us = 4 * S
        self.assertEqual(controller.go_to_edit(1), 10 * S)
        self.assertEqual(playback.timeline_position_us, 10 * S)
        self.assertEqual(controller.go_to_edit(-1), 0)
        self.assertIsNone(controller.go_to_edit(-1))        # déjà au début
        playback.timeline_position_us = 14 * S
        self.assertIsNone(controller.go_to_edit(1))         # déjà à la fin
        self.assertEqual(controller.go_to_sequence_edge(False), 0)
        self.assertEqual(controller.go_to_sequence_edge(True), 14 * S)


# -- fenêtre : clic droit, touches, éditeur ---------------------------------------------


class _Isolated(_WindowCase):
    """Chaque test travaille avec des réglages jetables et rend les raccourcis."""

    def setUp(self) -> None:
        super().setUp()
        self._ini = os.path.join(tempfile.mkdtemp(prefix="cdset-"), "t.ini")
        self._old_settings = self.commands.settings
        self.commands.settings = lambda: QSettings(self._ini, QSettings.Format.IniFormat)

    def tearDown(self) -> None:
        self.commands.reset_shortcuts()
        self.commands.settings = self._old_settings
        self.commands.registry.recent.clear()


class ContextMenuTests(_Isolated):
    def _texts(self, menu: QMenu) -> list[str]:
        """Libellés du menu, sous-menus compris (le titre du sous-menu y figure aussi)."""

        found: list[str] = []
        for action in menu.actions():
            if action.isSeparator():
                continue
            found.append(action.text().split("\t")[0])
            if action.menu() is not None:
                found.extend(self._texts(action.menu()))
        return found

    def _top(self, menu: QMenu) -> list[str]:
        return [a.text() for a in menu.actions() if not a.isSeparator()]

    def test_every_menu_exists_and_names_its_commands(self) -> None:
        registry = self.commands.registry
        for name in ("clip", "timeline", "media", "monitor"):
            with self.subTest(menu=name):
                menu = self.commands.context_menu(name)
                self.assertIsNotNone(menu)
                self.assertTrue(registry.context_ids(name))
                for command_id in registry.context_ids(name):
                    self.assertIn(name, registry.get(command_id).contexts)

    def test_no_menu_starts_ends_or_doubles_a_separator(self) -> None:
        for name in ("clip", "timeline", "media", "monitor"):
            menu = self.commands.context_menu(name)
            flags = [a.isSeparator() for a in menu.actions()]
            self.assertFalse(flags[0] or flags[-1], name)
            self.assertFalse(any(a and b for a, b in zip(flags, flags[1:])), name)

    def test_no_menu_has_more_than_ten_entries_on_its_first_level(self) -> None:
        for name in ("clip", "timeline", "media", "monitor"):
            self.assertLessEqual(len(self._top(self.commands.context_menu(name))), 10, name)

    def test_the_most_used_come_first_and_the_rest_is_grouped(self) -> None:
        top = self._top(self.commands.context_menu("clip"))
        self.assertEqual(top[0], "Couper à la tête")
        for group in ("Édition", "Effets", "Audio"):
            self.assertIn(group, top)
        sub = next(a for a in self.commands.context_menu("clip").actions() if a.text() == "Effets")
        self.assertEqual(len(sub.menu().actions()), 5)  # V0.16.0 : + Harmoniser les couleurs

    def test_the_clip_menu_has_the_old_entries_and_the_new_ones(self) -> None:
        texts = self._texts(self.commands.context_menu("clip"))
        for expected in ("Afficher les propriétés du clip", "Couper à la tête", "Arrêt sur image…",
                         "Copier les clips", "Taille : échelle 50 %", "Fermer l’espace avant le clip",
                         "Supprimer — garder l’espace", "Supprimer + raccorder",
                         "Supprimer le début jusqu’à la tête et raccorder"):
            self.assertIn(expected, texts)

    def test_entries_are_greyed_with_their_reason_when_nothing_is_selected(self) -> None:
        self.window.timeline_panel.view.scene().clearSelection()
        menu = self.commands.context_menu("clip")
        copy = next(a for a in menu.actions() if a.text().startswith("Copier"))
        self.assertFalse(copy.isEnabled())
        self.assertIn("Sélectionne", copy.toolTip())

    def test_the_menu_shares_the_actions_of_the_menu_bar(self) -> None:
        menu = self.commands.context_menu("timeline")
        shared = set(self.commands.actions().values())
        for action in menu.actions():
            if not action.isSeparator() and action.menu() is None:
                self.assertIn(action, shared)

    def test_an_override_replaces_what_one_entry_does(self) -> None:
        calls: list[str] = []
        command = self.commands.registry.get("clip.freeze")
        saved, command.enabled = command.enabled, None          # timeline vide : grisée sinon
        try:
            menu = self.commands.context_menu("clip", None, {"clip.freeze": lambda: calls.append("ici")})
        finally:
            command.enabled = saved
        freeze = next(a for a in menu.actions() if a.text().startswith("Arrêt sur image"))
        self.assertIn("Shift+F", freeze.text())
        freeze.trigger()
        self.assertEqual(calls, ["ici"])

    def test_the_media_menu_acts_on_the_chosen_media(self) -> None:
        texts = self._texts(self.commands.context_menu("media"))
        self.assertEqual(texts[0], "Ajouter les médias choisis au montage")
        self.assertIn("Retirer les médias choisis de la bibliothèque", texts)

    def test_the_old_context_signal_is_gone(self) -> None:
        self.assertFalse(hasattr(self.window.timeline_panel, "contextActionRequested"))
        self.assertIs(self.window.timeline_panel.view.command_center, self.commands)
        self.assertIs(self.window.monitor.command_center, self.commands)
        self.assertIs(self.window.media_widget.list_widget.command_center, self.commands)

    def test_right_click_in_the_empty_timeline_opens_the_registry_menu(self) -> None:
        from PySide6.QtCore import QPoint
        from PySide6.QtGui import QContextMenuEvent

        view = self.window.timeline_panel.view
        shown: list[QMenu] = []
        original = self.commands.show_menu
        self.commands.show_menu = lambda menu, pos: shown.append(menu)      # type: ignore[method-assign]
        try:
            view.contextMenuEvent(QContextMenuEvent(
                QContextMenuEvent.Reason.Mouse, QPoint(5, 5), QPoint(5, 5)))
        finally:
            self.commands.show_menu = original                              # type: ignore[method-assign]
        self.assertEqual(len(shown), 1)
        self.assertIn("Tout sélectionner", self._texts(shown[0]))


class PremiereKeysTests(_Isolated):
    def test_the_new_keys_are_registered_without_conflict(self) -> None:
        registry = self.commands.registry
        wanted = {
            "play.start": "Home", "play.end": "End", "play.prev_edit": "Up",
            "play.next_edit": "Down", "clip.trim_before": "Q", "clip.trim_after": "W",
            "view.zoom_in": "=", "view.zoom_out": "-", "work.start": "A", "work.end": "Z",
        }
        for command_id, key in wanted.items():
            self.assertIn(key, registry.get(command_id).shortcuts, command_id)
        self.assertIn("I", registry.get("work.start").shortcuts)
        self.assertIn("O", registry.get("work.end").shortcuts)
        self.assertEqual(registry.shortcut_conflicts(), {})

    def test_trim_commands_say_why_they_are_greyed(self) -> None:
        self.window.timeline_panel.view.scene().clearSelection()
        reason = self.commands.registry.get("clip.trim_before").reason()
        self.assertIn("tête de lecture", reason or "")

    def test_zoom_commands_move_the_slider(self) -> None:
        panel = self.window.timeline_panel
        panel.zoom_slider.setValue(500)
        self.commands.trigger("view.zoom_in")
        self.assertGreater(panel.zoom_slider.value(), 500)
        value = panel.zoom_slider.value()
        self.commands.trigger("view.zoom_out")
        self.assertLess(panel.zoom_slider.value(), value)

    def test_the_real_keys_reach_the_commands(self) -> None:
        from PySide6.QtTest import QTest

        window = self.window
        window.activateWindow()
        window.setFocus()
        self.app.processEvents()
        ran: list[str] = []
        self.commands.commandRun.connect(ran.append)
        try:
            for key in (Qt.Key.Key_Home, Qt.Key.Key_End, Qt.Key.Key_Up, Qt.Key.Key_Down):
                QTest.keyClick(window, key)
                self.app.processEvents()
            QTest.keyClick(window, Qt.Key.Key_Q)           # grisée : pas de clip sous la tête
            self.app.processEvents()
        finally:
            self.commands.commandRun.disconnect(ran.append)
        self.assertEqual(ran, ["play.start", "play.end", "play.prev_edit", "play.next_edit"])

    def test_arrow_keys_stay_with_a_number_field(self) -> None:
        from PySide6.QtTest import QTest

        window = self.window
        spin = QSpinBox(window.centralWidget())
        spin.setRange(0, 100)
        spin.setValue(50)
        spin.show()
        window.activateWindow()
        spin.setFocus()
        self.app.processEvents()
        ran: list[str] = []
        self.commands.commandRun.connect(ran.append)
        try:
            QTest.keyClick(spin, Qt.Key.Key_Down)
            self.app.processEvents()
        finally:
            self.commands.commandRun.disconnect(ran.append)
            spin.deleteLater()
        self.assertEqual(spin.value(), 49)
        self.assertNotIn("play.next_edit", ran)


class ShortcutEditingTests(_Isolated):
    def test_a_new_shortcut_reaches_the_action_the_palette_and_the_settings(self) -> None:
        conflicts = self.commands.assign_shortcuts("clip.mute", ["Ctrl+Alt+M"])
        self.assertEqual(conflicts, [])
        self.assertEqual(self.commands.registry.get("clip.mute").shortcut_text(), "Ctrl+Alt+M")
        self.assertEqual(
            [s.toString() for s in self.commands.action("clip.mute").shortcuts()], ["Ctrl+Alt+M"])
        self.assertEqual(self.commands._load_overrides(), {"clip.mute": ["Ctrl+Alt+M"]})

    def test_a_taken_shortcut_changes_nothing_until_replacing_is_allowed(self) -> None:
        conflicts = self.commands.assign_shortcuts("clip.mute", ["Q"])
        self.assertEqual([c[0] for c in conflicts], ["Q"])
        self.assertEqual(self.commands.registry.get("clip.mute").shortcuts, ())
        self.assertIn("Q", self.commands.registry.get("clip.trim_before").shortcuts)
        self.assertEqual(self.commands.assign_shortcuts("clip.mute", ["Q"], replace=True), [])
        self.assertEqual(self.commands.registry.get("clip.mute").shortcuts, ("Q",))
        self.assertEqual(self.commands.registry.get("clip.trim_before").shortcuts, ())
        self.assertEqual(self.commands.registry.shortcut_conflicts(), {})

    def test_reset_brings_the_original_keys_back_everywhere(self) -> None:
        self.commands.assign_shortcuts("clip.mute", ["Q"], replace=True)
        self.commands.reset_shortcuts()
        self.assertEqual(self.commands.registry.get("clip.trim_before").shortcuts, ("Q",))
        self.assertEqual(self.commands.registry.get("clip.mute").shortcuts, ())
        self.assertEqual(self.commands._load_overrides(), {})

    def test_removing_a_shortcut_is_remembered(self) -> None:
        self.commands.set_shortcuts("clip.trim_after", [])
        self.assertEqual(self.commands._load_overrides(), {"clip.trim_after": []})
        self.assertEqual(self.commands.action("clip.trim_after").shortcuts(), [])

    def test_saved_choices_are_applied_at_start(self) -> None:
        QSettings(self._ini, QSettings.Format.IniFormat).setValue(
            "commands/shortcuts", '{"clip.mute": ["Ctrl+Alt+M"], "pas.une.commande": ["F1"]}')
        loaded = self.commands._load_overrides()
        self.assertEqual(loaded, {"clip.mute": ["Ctrl+Alt+M"]})
        QSettings(self._ini, QSettings.Format.IniFormat).setValue("commands/shortcuts", "{abîmé")
        self.assertEqual(self.commands._load_overrides(), {})

    def test_the_editor_lists_filters_and_applies(self) -> None:
        from cuvio.ui.shortcut_editor import ShortcutEditor

        editor = ShortcutEditor(self.commands)
        self.assertEqual(editor.table.rowCount(), len(self.commands.registry))
        editor.search.setText("muet")
        self.assertEqual(editor.table.rowCount(), 1)
        editor.select_command("clip.mute")
        self.assertEqual(editor.selected_id(), "clip.mute")
        editor.primary.setKeySequence(QKeySequence("Ctrl+Alt+M"))
        self.assertTrue(editor.apply_selected(confirm=False))
        self.assertEqual(self.commands.registry.get("clip.mute").shortcuts, ("Ctrl+Alt+M",))
        editor.primary.setKeySequence(QKeySequence("Q"))
        self.assertFalse(editor.apply_selected(confirm=False))
        self.assertIn("Déjà utilisé", editor.message.text())
        self.assertEqual(self.commands.registry.get("clip.mute").shortcuts, ("Ctrl+Alt+M",))
        editor.reset_selected()
        self.assertEqual(self.commands.registry.get("clip.mute").shortcuts, ())
        editor.deleteLater()

    def test_the_cheat_sheet_lists_the_current_keys(self) -> None:
        from cuvio.ui.shortcut_editor import ShortcutSheet, cheatsheet_html

        html = cheatsheet_html(self.commands)
        for label in ("Couper à la tête", "Lecture / Pause", "Aller au point de montage suivant"):
            self.assertIn(label, html)
        self.commands.assign_shortcuts("clip.mute", ["Ctrl+Alt+M"])
        self.assertIn("Ctrl+Alt+M", cheatsheet_html(self.commands))
        sheet = ShortcutSheet(self.commands)
        self.assertIn("Home", sheet.view.toPlainText())
        sheet.deleteLater()
        command = self.commands.registry.get("help.cheatsheet")
        self.assertEqual(command.shortcuts, ("?", "F1"))

    def test_the_editor_opens_from_a_command_and_a_key(self) -> None:
        command = self.commands.registry.get("help.shortcuts")
        self.assertEqual(command.shortcuts, ("Ctrl+Alt+K",))
        self.assertIsNone(command.reason())


if __name__ == "__main__":
    unittest.main()
