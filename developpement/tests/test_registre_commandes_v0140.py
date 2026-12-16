"""V0.14.0 : registre de commandes, palette Ctrl+K, menus et états grisés."""

from __future__ import annotations

import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, Qt  # noqa: E402
from PySide6.QtGui import QAction, QKeyEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from cuvio.core.commands import (  # noqa: E402
    Command, CommandError, CommandRegistry, fold, normalize_shortcut,
)

S = 1_000_000


def _registry() -> tuple[CommandRegistry, list[str]]:
    calls: list[str] = []
    registry = CommandRegistry()
    registry.add("file.export", "Exporter…", "Fichier", lambda: calls.append("export"),
                 shortcuts="Ctrl+E", keywords="rendu mp4")
    registry.add("file.export_frame", "Exporter l’image affichée…", "Fichier",
                 lambda: calls.append("frame"), keywords="capture photo")
    registry.add("edit.undo", "Annuler", "Édition", lambda: calls.append("undo"),
                 shortcuts="Ctrl+Z", enabled=lambda: "Il n’y a rien à annuler.")
    registry.add("clip.split", "Couper à la tête", "Timeline", lambda: calls.append("split"),
                 shortcuts="C", keywords="scinder diviser")
    registry.add("subs.open", "Ouvrir l’éditeur de sous-titres…", "Sous-titres",
                 lambda: calls.append("subs"))
    return registry, calls


class ShortcutTextTests(unittest.TestCase):
    def test_normalised_form_ignores_order_and_case(self) -> None:
        self.assertEqual(normalize_shortcut("shift+ctrl+e"), "Ctrl+Shift+E")
        self.assertEqual(normalize_shortcut("Ctrl+Shift+E"), "Ctrl+Shift+E")
        self.assertEqual(normalize_shortcut("Delete"), "Delete")
        self.assertEqual(normalize_shortcut("alt + left"), "Alt+Left")
        self.assertEqual(normalize_shortcut(""), "")

    def test_fold_removes_accents(self) -> None:
        self.assertEqual(fold("Rétablir À la tête"), "retablir a la tete")


class RegistryTests(unittest.TestCase):
    def test_a_command_id_is_unique(self) -> None:
        registry, _calls = _registry()
        with self.assertRaises(CommandError):
            registry.add("file.export", "Autre", "Fichier", lambda: None)

    def test_conflicting_shortcuts_are_found(self) -> None:
        registry, _calls = _registry()
        self.assertEqual(registry.shortcut_conflicts(), {})
        registry.add("x.two", "Deux", "Test", lambda: None, shortcuts="shift+ctrl+e")
        registry.add("x.three", "Trois", "Test", lambda: None, shortcuts="Ctrl+E")
        self.assertEqual(registry.shortcut_conflicts(), {"Ctrl+E": ["file.export", "x.three"]})

    def test_run_executes_an_available_command_and_remembers_it(self) -> None:
        registry, calls = _registry()
        result = registry.run("file.export")
        self.assertTrue(result.ok)
        self.assertEqual(calls, ["export"])
        self.assertEqual(registry.recent, ["file.export"])

    def test_run_refuses_an_unavailable_command_and_says_why(self) -> None:
        registry, calls = _registry()
        result = registry.run("edit.undo")
        self.assertFalse(result.ok)
        self.assertEqual(result.reason, "Il n’y a rien à annuler.")
        self.assertEqual(calls, [])
        self.assertEqual(registry.recent, [])

    def test_unknown_command(self) -> None:
        registry, _calls = _registry()
        self.assertFalse(registry.run("nope").ok)

    def test_a_failing_availability_check_never_crashes(self) -> None:
        command = Command("x", "X", "Test", lambda: None, enabled=lambda: 1 / 0)
        self.assertEqual(command.reason(), "Indisponible pour le moment.")

    def test_recent_list_is_bounded_and_ordered(self) -> None:
        registry = CommandRegistry()
        for number in range(12):
            registry.add(f"c.{number}", f"Commande {number}", "Test", lambda: None)
        for number in range(12):
            registry.run(f"c.{number}")
        registry.run("c.3")
        self.assertEqual(len(registry.recent), 8)
        self.assertEqual(registry.recent[0], "c.3")


class SearchTests(unittest.TestCase):
    def test_accents_and_case_do_not_matter(self) -> None:
        registry, _calls = _registry()
        self.assertEqual(registry.search("retablir"), [])
        self.assertEqual([c.id for c in registry.search("ANNULER")], ["edit.undo"])
        self.assertEqual([c.id for c in registry.search("couper a la tete")], ["clip.split"])

    def test_best_match_comes_first(self) -> None:
        registry, _calls = _registry()
        found = [c.id for c in registry.search("export")]
        self.assertEqual(found[0], "file.export")
        self.assertIn("file.export_frame", found)

    def test_keywords_and_group_are_searched(self) -> None:
        registry, _calls = _registry()
        self.assertEqual(registry.search("rendu")[0].id, "file.export")
        self.assertEqual(registry.search("scinder")[0].id, "clip.split")
        self.assertEqual(registry.search("sous-titres")[0].id, "subs.open")

    def test_every_word_must_match(self) -> None:
        registry, _calls = _registry()
        self.assertEqual([c.id for c in registry.search("exporter image")], ["file.export_frame"])
        self.assertEqual(registry.search("exporter zzz"), [])

    def test_a_typing_slip_still_finds_by_letters(self) -> None:
        registry, _calls = _registry()
        self.assertEqual(registry.search("expr")[0].id, "file.export")

    def test_without_text_the_recent_ones_come_first(self) -> None:
        registry, _calls = _registry()
        registry.run("clip.split")
        registry.run("file.export")
        listed = [c.id for c in registry.search("")]
        self.assertEqual(listed[:2], ["file.export", "clip.split"])
        self.assertEqual(len(listed), 5)

    def test_a_recent_command_wins_a_tie(self) -> None:
        registry = CommandRegistry()
        registry.add("a", "Zoom avant", "Test", lambda: None)
        registry.add("b", "Zoom arrière", "Test", lambda: None)
        self.assertEqual(registry.search("zoom")[0].id, "a")
        registry.run("b")
        self.assertEqual(registry.search("zoom")[0].id, "b")


_SHARED: dict = {}


def _shared_window():
    """Une seule fenêtre pour tout le fichier (la créer coûte ~2 s ; la fermer
    demanderait d'enregistrer)."""

    if "window" not in _SHARED:
        app = QApplication.instance() or QApplication([])
        os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="cdcmd-")
        os.environ["CUVIO_NO_TOUR"] = "1"                     # V0.14.5 : pas de visite
        from cuvio.ui.main_window import MainWindow

        MainWindow._offer_recovery = lambda self: None          # pas de fenêtre modale
        window = MainWindow()
        window.show()
        app.processEvents()
        _SHARED["window"] = window
        _SHARED["app"] = app
    return _SHARED["window"], _SHARED["app"]


class _WindowCase(unittest.TestCase):
    window = None

    @classmethod
    def setUpClass(cls) -> None:
        cls.window, cls.app = _shared_window()

    def setUp(self) -> None:
        self.commands = self.window.commands
        self.commands.set_isolated(False)
        self.commands.registry.recent.clear()


class WindowRegistryTests(_WindowCase):
    def test_no_shortcut_is_claimed_twice(self) -> None:
        # Ctrl+Maj+E servait à « File d'exports » et à « Montage par le texte ».
        self.assertEqual(self.commands.registry.shortcut_conflicts(), {})

    def test_every_command_has_a_label_a_group_and_a_reason_when_unavailable(self) -> None:
        for command in self.commands.registry:
            with self.subTest(command=command.id):
                self.assertTrue(command.label.strip())
                self.assertTrue(command.group.strip())
                reason = command.reason()
                self.assertTrue(reason is None or (isinstance(reason, str) and reason.strip()))
                if reason:
                    self.assertTrue(reason.endswith("."))

    def test_there_is_no_action_outside_the_registry(self) -> None:
        known = set(self.commands.actions().values())
        stray = [a.text() for a in self.window.actions() if a not in known]
        self.assertEqual(stray, [])

        def walk(menu):
            for action in menu.actions():
                if action.isSeparator():
                    continue
                if action.menu() is not None:
                    yield from walk(action.menu())
                else:
                    yield action

        recent = getattr(self.window, "recent_menu", None)
        for top in self.window.menuBar().actions():
            for action in walk(top.menu()):
                if recent is not None and action in recent.actions():
                    continue      # V0.14.6 : liste des projets récents (fichiers)
                with self.subTest(menu=top.text(), action=action.text()):
                    self.assertIn(action, known)

    def test_every_command_with_a_menu_is_in_that_menu(self) -> None:
        # V0.14.6 : « Montage/Marqueurs » = sous-menu Marqueurs du menu Montage.
        for command in self.commands.registry:
            if not command.menu:
                continue
            with self.subTest(command=command.id):
                self.assertIn(self.commands.action(command.id),
                              list(self.window.menus[command.menu].actions()))

    def test_the_menu_bar_keeps_its_layout(self) -> None:
        names = [a.text() for a in self.window.menuBar().actions()]
        self.assertEqual(names, ["Fichier", "Édition", "Montage", "Séquence", "Affichage",
                                 "Sous-titres", "Diagnostic", "Claude", "Aide"])

    def test_legacy_names_point_to_the_registry_actions(self) -> None:
        self.assertIs(self.window.action_undo, self.commands.action("edit.undo"))
        self.assertIs(self.window.action_split, self.commands.action("clip.split"))
        self.assertEqual(len(self.window.fps_actions), 8)

    def test_the_text_edit_window_has_its_own_shortcut(self) -> None:
        self.assertEqual(self.commands.registry.get("subs.text_edit").shortcuts, ("Ctrl+Shift+M",))
        self.assertEqual(self.commands.registry.get("file.export_queue").shortcuts,
                         ("Ctrl+Shift+E",))


class WindowAvailabilityTests(_WindowCase):
    def _with_clip(self):
        from cuvio.core.models import MediaAsset, TimelineClip

        project = self.window.controller.project
        project.media["m"] = MediaAsset(
            id="m", source_path=__file__, filename="m.mp4", duration_us=4 * S, width=320,
            height=180, fps_numerator=10, has_video=True)
        project.timeline.clips[:] = [
            TimelineClip(id="c1", media_id="m", timeline_start_us=0, source_in_us=0,
                         source_out_us=4 * S)]
        self.window.timeline_panel.set_project(project)
        self.window._on_project_changed(project)
        return project

    def tearDown(self) -> None:
        project = self.window.controller.project
        project.timeline.clips.clear()
        project.media.pop("m", None)
        self.window.timeline_panel.set_project(project)
        self.window.timeline_panel.view.select_clip_ids([])
        self.commands.refresh()

    def test_empty_project_greys_what_needs_a_clip_and_says_why(self) -> None:
        self.commands.refresh()
        for command_id in ("file.export", "clip.split", "edit.copy", "edit.delete"):
            with self.subTest(command=command_id):
                reason = self.commands.availability(self.commands.registry.get(command_id))
                self.assertTrue(reason)
                action = self.commands.action(command_id)
                self.assertFalse(action.isEnabled())
                self.assertIn(reason, action.toolTip())
        self.assertTrue(self.commands.action("file.save").isEnabled())

    def test_selecting_a_clip_enables_the_clip_commands(self) -> None:
        self._with_clip()
        self.window.timeline_panel.view.select_clip_ids(["c1"])
        self.app.processEvents()
        self.commands.refresh()
        for command_id in ("edit.copy", "edit.cut", "edit.delete", "edit.ripple_delete",
                           "clip.nudge_back", "file.export", "clip.split"):
            with self.subTest(command=command_id):
                self.assertTrue(self.commands.action(command_id).isEnabled())
        self.assertIn("Ctrl+C", self.commands.action("edit.copy").toolTip())

    def test_copy_then_paste_becomes_available(self) -> None:
        self._with_clip()
        self.window.timeline_panel.view.select_clip_ids(["c1"])
        self.commands.refresh()
        self.assertFalse(self.commands.action("edit.paste").isEnabled())
        self.window._copy_selected()
        self.commands.refresh()
        self.assertTrue(self.commands.action("edit.paste").isEnabled())

    def test_undo_label_follows_the_history(self) -> None:
        self.assertEqual(self.commands.action("edit.undo").text(), "Annuler")
        self._with_clip()
        self.window.controller.split_at(2 * S, ["c1"])
        self.commands.refresh()
        self.assertTrue(self.commands.action("edit.undo").isEnabled())
        self.assertTrue(self.commands.action("edit.undo").text().startswith("Annuler "))

    def test_a_disabled_command_says_why_instead_of_running(self) -> None:
        messages: list[str] = []
        self.commands.messageRequested.connect(messages.append)
        result = self.commands.trigger("edit.copy")
        self.assertFalse(result.ok)
        self.assertIn("Sélectionne d’abord un clip", messages[-1])

    def test_media_commands_follow_the_media_selection(self) -> None:
        self.commands.refresh()
        self.assertFalse(self.commands.action("media.remove").isEnabled())
        self.assertIn("onglet Médias", self.commands.action("media.remove").toolTip())


class WindowIsolationTests(_WindowCase):
    def test_subtitle_window_isolation_greys_the_timeline_commands(self) -> None:
        self.window._set_subtitle_shortcut_isolation(True)
        try:
            for command_id in ("edit.undo", "edit.delete", "play.toggle", "clip.split",
                               "timeline.snapping"):
                with self.subTest(command=command_id):
                    self.assertFalse(self.commands.action(command_id).isEnabled())
            self.assertIn("Sous-titres", self.commands.action("play.toggle").toolTip())
            self.assertTrue(self.commands.action("file.save").isEnabled())
        finally:
            self.window._set_subtitle_shortcut_isolation(False)
        self.assertTrue(self.commands.action("play.toggle").isEnabled())

    def test_the_isolated_commands_were_already_the_application_wide_editing_ones(self) -> None:
        isolated = {c.id for c in self.commands.registry if c.isolatable}
        self.assertTrue({"edit.undo", "edit.redo", "edit.cut", "edit.copy", "edit.paste",
                         "edit.select_all", "edit.delete", "edit.ripple_delete", "play.toggle",
                         "clip.split", "play.step_back", "play.step_forward",
                         "play.step_back_5", "play.step_forward_5", "clip.nudge_back",
                         "clip.nudge_forward", "timeline.snapping"} <= isolated)


class WindowCheckableTests(_WindowCase):
    def test_frame_rate_check_follows_the_sequence(self) -> None:
        project = self.window.controller.project
        rate = (project.settings.fps_numerator, project.settings.fps_denominator)
        self.commands.refresh()
        checked = [key for key, action in self.window.fps_actions.items() if action.isChecked()]
        self.assertEqual(checked, [rate])

    def test_choosing_a_frame_rate_goes_through_the_registry(self) -> None:
        self.commands.trigger("fps.25_1")
        project = self.window.controller.project
        self.assertEqual((project.settings.fps_numerator, project.settings.fps_denominator), (25, 1))
        self.commands.refresh()
        self.assertTrue(self.window.fps_actions[(25, 1)].isChecked())
        self.commands.trigger("fps.30_1")
        self.commands.refresh()
        self.assertTrue(self.window.fps_actions[(30, 1)].isChecked())
        self.assertFalse(self.window.fps_actions[(25, 1)].isChecked())

    def test_panels_toggle_and_the_check_follows(self) -> None:
        self.assertTrue(self.commands.action("view.sources").isChecked())
        self.commands.trigger("view.sources")
        self.commands.refresh()
        self.assertTrue(self.window.sidebar_tabs.isHidden())
        self.assertFalse(self.commands.action("view.sources").isChecked())
        self.commands.trigger("view.sources")
        self.commands.refresh()
        self.assertFalse(self.window.sidebar_tabs.isHidden())
        self.assertTrue(self.commands.action("view.sources").isChecked())

    def test_focus_then_reset_keeps_the_checks_right(self) -> None:
        self.window._focus_monitor()
        self.commands.refresh()
        self.assertFalse(self.commands.action("view.inspector").isChecked())
        self.window._reset_workspace()
        self.commands.refresh()
        self.assertTrue(self.commands.action("view.inspector").isChecked())


class WindowKeyboardTests(_WindowCase):
    def test_the_real_shortcuts_reach_the_registry(self) -> None:
        from PySide6.QtTest import QTest

        window = self.window
        window.activateWindow()
        window.setFocus()
        self.app.processEvents()
        ran: list[str] = []
        self.commands.commandRun.connect(ran.append)
        palette = getattr(window, "_palette", None)
        if palette is not None:
            palette.hide()
        QTest.keyClick(window, Qt.Key.Key_K, Qt.KeyboardModifier.ControlModifier)
        self.app.processEvents()
        self.assertIn("help.palette", ran)
        self.assertTrue(window._palette.isVisible())
        window._palette.hide()
        self.app.processEvents()
        # Le raccourci a ouvert une boîte modale pendant l'appui : on relâche Ctrl
        # explicitement, sinon l'état des modificateurs fuit vers les tests suivants
        # (une sélection en mode étendu se « bascule » au lieu de se poser).
        QTest.keyRelease(window, Qt.Key.Key_Control)
        self.app.processEvents()
        self.assertFalse(
            bool(QApplication.keyboardModifiers() & Qt.KeyboardModifier.ControlModifier)
        )

    def test_a_greyed_command_does_not_run_from_its_shortcut(self) -> None:
        from PySide6.QtTest import QTest

        window = self.window
        window.setFocus()
        ran: list[str] = []
        self.commands.commandRun.connect(ran.append)
        QTest.keyClick(window, Qt.Key.Key_C)             # « Couper à la tête » : timeline vide
        self.app.processEvents()
        self.assertNotIn("clip.split", ran)


class PaletteTests(_WindowCase):
    def _palette(self):
        self.window._open_command_palette()
        palette = self.window._palette
        self.assertTrue(palette.isVisible())
        return palette

    def tearDown(self) -> None:
        palette = getattr(self.window, "_palette", None)
        if palette is not None:
            palette.hide()

    def _enter(self, palette) -> None:
        palette.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return,
                                        Qt.KeyboardModifier.NoModifier))

    def test_ctrl_k_is_the_palette_shortcut(self) -> None:
        self.assertEqual(self.commands.registry.get("help.palette").shortcuts, ("Ctrl+K",))
        self.commands.trigger("help.palette")
        self.assertTrue(self.window._palette.isVisible())

    def test_typing_filters_the_commands(self) -> None:
        palette = self._palette()
        palette.edit.setText("sous-titres")
        ids = [c.id for c in palette.commands_shown()]
        self.assertIn("subs.open", ids)
        self.assertNotIn("file.save", ids)
        palette.edit.setText("zzzzzz")
        self.assertEqual(palette.commands_shown(), [])

    def test_empty_search_lists_every_command_with_recents_first(self) -> None:
        self.commands.registry.touch("view.reset")
        palette = self._palette()
        shown = palette.commands_shown()
        self.assertEqual(shown[0].id, "view.reset")
        self.assertEqual(len(shown), min(60, len(self.commands.registry)))

    def test_unavailable_commands_are_listed_grey_with_their_reason(self) -> None:
        palette = self._palette()
        palette.edit.setText("copier")
        row = [c.id for c in palette.commands_shown()].index("edit.copy")
        item = palette.list.item(row)
        self.assertIsNotNone(item.foreground())
        palette.list.setCurrentRow(row)
        self.assertIn("Sélectionne d’abord un clip", palette.hint.text())

    def test_enter_runs_the_chosen_command(self) -> None:
        palette = self._palette()
        palette.edit.setText("réinitialiser la disposition")
        self.assertEqual(palette.commands_shown()[0].id, "view.reset")
        self._enter(palette)
        self.assertFalse(palette.isVisible())
        self.assertEqual(self.commands.registry.recent[0], "view.reset")

    def test_enter_on_an_unavailable_command_stays_open_and_explains(self) -> None:
        palette = self._palette()
        palette.edit.setText("copier les clips")
        self.assertEqual(palette.commands_shown()[0].id, "edit.copy")
        self._enter(palette)
        self.assertTrue(palette.isVisible())
        self.assertIn("Indisponible", palette.hint.text())
        self.assertEqual(self.commands.registry.recent, [])

    def test_arrows_move_the_choice(self) -> None:
        palette = self._palette()
        palette.edit.setText("exporter")
        first = palette.list.currentRow()
        palette.eventFilter(palette.edit, QKeyEvent(
            QEvent.Type.KeyPress, Qt.Key.Key_Down, Qt.KeyboardModifier.NoModifier))
        self.assertEqual(palette.list.currentRow(), first + 1)

    def test_every_menu_command_can_be_found_by_its_label(self) -> None:
        for command in self.commands.registry:
            with self.subTest(command=command.id):
                found = [c.id for c in self.commands.registry.search(command.current_label())]
                self.assertIn(command.id, found)


if __name__ == "__main__":
    unittest.main()
