"""V0.14.6 : retours du test de la V0.14.

Sortie audio qui change (casque ↔ enceintes), outils IA en grille, mode Simple
et Assistant retirés, style de texte au clic droit, menus rangés, plusieurs
séquences par projet, import d'un projet, format fixé par le premier clip.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMenu  # noqa: E402

from cuvio.core.models import MediaAsset, Project, TimelineClip  # noqa: E402
from cuvio.core.models.sequence import (  # noqa: E402
    SequenceSlot, remap_ids, unique_sequence_name,
)
from cuvio.services.media_library import adopt_media_format  # noqa: E402

from test_registre_commandes_v0140 import _WindowCase  # noqa: E402

S = 1_000_000


def _media(media_id: str = "m", width: int = 1080, height: int = 1920, fps=(30, 1),
           path: str = __file__) -> MediaAsset:
    return MediaAsset(
        id=media_id, source_path=path, filename=f"{media_id}.mp4", duration_us=6 * S,
        width=width, height=height, fps_numerator=fps[0], fps_denominator=fps[1],
        has_video=True, has_audio=True)


# -- modèle -----------------------------------------------------------------------------

class SequenceModelTests(unittest.TestCase):
    def test_a_new_project_has_one_open_sequence(self) -> None:
        project = Project()
        self.assertEqual(len(project.sequences), 1)
        self.assertTrue(project.active_sequence.is_open)
        self.assertEqual(project.active_sequence.name, "Séquence 1")

    def test_switching_keeps_each_timeline_and_settings(self) -> None:
        project = Project()
        project.media["m"] = _media()
        project.timeline.clips.append(TimelineClip(
            id="c1", media_id="m", timeline_start_us=0, source_in_us=0, source_out_us=2 * S))
        project.settings.width, project.settings.height = 1080, 1920
        first = project.active_sequence_id
        blank = Project()
        second = SequenceSlot(name="Séquence 2", data=blank.capture_sequence())
        project.sequences.append(second)
        self.assertTrue(project.activate_sequence(second.id, playhead_us=3 * S))
        self.assertEqual(project.timeline.clips, [])
        self.assertEqual((project.settings.width, project.settings.height), (1920, 1080))
        self.assertEqual(project.sequence(first).playhead_us, 3 * S)
        self.assertTrue(project.activate_sequence(first))
        self.assertEqual([c.id for c in project.timeline.clips], ["c1"])
        self.assertEqual(project.settings.height, 1920)
        self.assertFalse(project.activate_sequence(first))      # déjà ouverte

    def test_the_file_keeps_every_sequence_and_old_versions_are_warned(self) -> None:
        project = Project()
        project.sequences.append(SequenceSlot(name="B", data=Project().capture_sequence()))
        data = project.to_dict()
        self.assertIn("sequences_v1", data["required_features"])
        self.assertEqual(data["active_sequence_id"], project.active_sequence_id)
        loaded = Project.from_dict(data)
        self.assertEqual([s.name for s in loaded.sequences], ["Séquence 1", "B"])
        self.assertEqual(loaded.active_sequence_id, project.active_sequence_id)
        # Les copies de rendu ne portent pas les autres séquences.
        self.assertNotIn("sequences", project.to_dict(include_sequences=False))

    def test_an_old_file_opens_with_one_sequence(self) -> None:
        data = Project().to_dict(include_sequences=False)
        loaded = Project.from_dict(data)
        self.assertEqual(len(loaded.sequences), 1)
        self.assertTrue(loaded.active_sequence.is_open)

    def test_two_open_sequences_in_a_file_are_repaired(self) -> None:
        data = Project().to_dict()
        data["sequences"].append({"id": "x", "name": "X"})      # sans données : « ouverte »
        loaded = Project.from_dict(data)
        self.assertEqual(sum(1 for s in loaded.sequences if s.is_open), 1)

    def test_names_and_id_remapping(self) -> None:
        self.assertEqual(unique_sequence_name(["Séquence 1"]), "Séquence 2")
        self.assertEqual(unique_sequence_name(["Film"], "Film"), "Film 2")
        self.assertEqual(unique_sequence_name([], "Film"), "Film")
        self.assertEqual(remap_ids({"a": ["m", {"media_id": "m"}], "b": "x"}, {"m": "n"}),
                         {"a": ["n", {"media_id": "n"}], "b": "x"})


class FormatAdoptionTests(unittest.TestCase):
    def test_the_first_video_clip_sets_size_and_rate(self) -> None:
        project = Project()
        project.settings.format_auto = True
        self.assertTrue(adopt_media_format(project, _media(fps=(30_050, 1_000))))
        self.assertEqual((project.settings.width, project.settings.height), (1080, 1920))
        self.assertEqual((project.settings.fps_numerator, project.settings.fps_denominator), (30, 1))
        self.assertFalse(project.settings.format_auto)
        self.assertFalse(adopt_media_format(project, _media(width=1920, height=1080)))

    def test_a_chosen_format_or_an_image_or_audio_does_not_adopt(self) -> None:
        project = Project()                                    # format_auto faux (ancien projet)
        self.assertFalse(adopt_media_format(project, _media()))
        project.settings.format_auto = True
        image = _media()
        image.media_kind = "image"
        self.assertFalse(adopt_media_format(project, image))
        sound = _media()
        sound.has_video = False
        self.assertFalse(adopt_media_format(project, sound))
        self.assertTrue(project.settings.format_auto)

    def test_the_flag_is_saved_only_when_pending(self) -> None:
        project = Project()
        self.assertNotIn("format_auto", project.settings.to_dict())
        project.settings.format_auto = True
        self.assertTrue(Project.from_dict(project.to_dict()).settings.format_auto)

    def test_new_projects_and_templates(self) -> None:
        from cuvio.services.project_manager import ProjectManager
        from cuvio.services.project_templates import apply_template, template

        project = ProjectManager().new_project()
        self.assertTrue(project.settings.format_auto)
        apply_template(project, template("short"))
        self.assertFalse(project.settings.format_auto)


# -- sortie audio ------------------------------------------------------------------------

class AudioOutputChangeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_a_device_change_forgets_the_cached_output_and_resumes(self) -> None:
        from cuvio.infrastructure.live_playback_backend import LivePlaybackEngine

        engine = LivePlaybackEngine()
        try:
            class _Output:
                def description(self) -> str:
                    return "Haut-parleurs"

            engine._cached_audio_output = _Output()               # noqa: SLF001
            engine._cached_audio_choices[48_000] = object()        # noqa: SLF001
            warmed: list[bool] = []
            engine._warm_audio_output = lambda: warmed.append(True)  # noqa: SLF001
            started: list[str] = []
            engine._start_live_session = started.append            # noqa: SLF001
            engine.project = Project()
            engine._play_requested = True                          # noqa: SLF001
            engine.reset_audio_output()
            self.assertIsNone(engine._cached_audio_output)         # noqa: SLF001
            self.assertEqual(engine._cached_audio_choices, {})     # noqa: SLF001
            self.assertEqual(warmed, [True])
            self.assertEqual(started, ["audio_device"])
            # Un signal de Windows ne relance qu'une fois, après un court délai.
            engine._audio_outputs_changed()                        # noqa: SLF001
            engine._audio_outputs_changed()                        # noqa: SLF001
            self.assertTrue(engine._audio_reset_timer.isActive())  # noqa: SLF001
        finally:
            engine.shutdown()


# -- fenêtre ---------------------------------------------------------------------------

class _Reset(_WindowCase):
    def setUp(self) -> None:
        super().setUp()
        self._shown: list[QMenu] = []
        self._old_show = self.commands.show_menu
        self.commands.show_menu = lambda menu, pos: self._shown.append(menu)
        self._reset()

    def tearDown(self) -> None:
        self.commands.show_menu = self._old_show
        self._reset()

    def _reset(self) -> None:
        controller = self.window.controller
        controller.project = Project()
        controller.project.settings.format_auto = True
        controller.project_path = None
        controller.timeline_engine.timeline = controller.project.timeline
        controller.history.clear()
        controller._emit_history()
        controller._set_dirty(False)
        self.window.playback.set_project(controller.project)
        controller._emit_full_project()
        self.app.processEvents()

    def _with_media(self, **kwargs) -> MediaAsset:
        media = _media(**kwargs)
        self.window.controller.project.media[media.id] = media
        return media


class WindowLayoutTests(_Reset):
    def test_no_assistant_no_mode_button_and_the_ai_tab_is_named_ia(self) -> None:
        window = self.window
        self.assertIsNone(getattr(window, "assistant_panel", None))
        self.assertIsNone(getattr(window, "mode_button", None))
        self.assertEqual(window.sidebar_tabs.tabText(window.sidebar_tabs.indexOf(window.ai_tab)), "IA")
        registry = self.commands.registry
        for command_id in ("assist.vertical", "assist.silences", "view.mode_simple"):
            self.assertIsNone(registry.get(command_id), command_id)

    def test_ai_tools_are_tiles_two_per_row_with_a_page_each(self) -> None:
        panel = self.window.ai_panel
        grid = panel.tool_grid
        positions = {}
        for section in panel._tool_sections:                       # noqa: SLF001
            index = grid.indexOf(section.header)
            self.assertGreaterEqual(index, 0, section._title)       # noqa: SLF001
            row, column, _rs, _cs = grid.getItemPosition(index)
            positions[section._title] = (row, column)               # noqa: SLF001
        self.assertEqual({c for _r, c in positions.values()}, {0, 1})
        # V1.13.0 : les 4 outils « Montage » (et leur ligne d'aide) passent devant
        self.assertEqual(positions["Détection de scènes"], (4, 0))
        self.assertEqual(positions["Autozoom"], (4, 1))
        self.assertIs(panel.tool_stack.currentWidget(), panel.tool_grid_page)
        panel.autozoom_section.header.click()
        self.assertIs(panel.current_tool(), panel.autozoom_section)
        self.assertIsNot(panel.tool_stack.currentWidget(), panel.tool_grid_page)
        panel.autozoom_section.back_button.click()
        self.assertIs(panel.tool_stack.currentWidget(), panel.tool_grid_page)
        self.assertIsNone(panel.current_tool())
        panel.open_tool(panel.scene_section)
        self.assertTrue(panel.scene_section.expanded)
        panel.open_tool(None)
        self.assertIs(panel.tool_stack.currentWidget(), panel.tool_grid_page)

    def test_menus_are_split_and_short(self) -> None:
        from PySide6.QtWidgets import QMenuBar

        bar = QMenuBar()          # mêmes menus, construits à part (QAction.menu() est fragile)
        menus = self.commands.build_menus(bar)
        self.assertEqual([a.text() for a in bar.actions()],
                         ["Fichier", "Édition", "Montage", "Séquence", "Affichage",
                          "Sous-titres", "Diagnostic", "Claude", "Aide"])
        for path in ("Édition", "Montage/Marqueurs", "Montage/Espace de travail",
                     "Montage/Lecture et navigation", "Séquence", "Séquence/Fréquence d’image"):
            self.assertIn(path, menus)
        self.assertIn(self.commands.action("edit.undo"), menus["Édition"].actions())
        self.assertIn(self.commands.action("marker.add"), menus["Montage/Marqueurs"].actions())
        self.assertLessEqual(len([a for a in menus["Montage"].actions() if not a.isSeparator()]), 17)
        bar.deleteLater()

    def test_new_project_needs_no_media(self) -> None:
        self.window.controller.new_project()
        self.assertTrue(self.window.controller.project.settings.format_auto)
        self.assertIsNone(getattr(self.window, "start_panel", None))


class WindowFormatTests(_Reset):
    def test_the_first_clip_dropped_sets_the_sequence_and_one_undo_restores(self) -> None:
        controller = self.window.controller
        media = self._with_media(width=1080, height=1920, fps=(60, 1))
        controller.add_media_at(media.id, None)
        settings = controller.project.settings
        self.assertEqual((settings.width, settings.height, settings.fps_numerator), (1080, 1920, 60))
        other = self._with_media(media_id="n", width=3840, height=2160, fps=(25, 1))
        controller.add_media_at(other.id, None)
        self.assertEqual(controller.project.settings.width, 1080)  # le premier décide
        controller.undo()
        controller.undo()
        settings = controller.project.settings
        self.assertEqual((settings.width, settings.height), (1920, 1080))
        self.assertTrue(settings.format_auto)

    def test_choosing_a_format_by_hand_keeps_it(self) -> None:
        controller = self.window.controller
        controller.set_sequence_format("9:16")
        media = self._with_media(width=1920, height=1080)
        controller.add_media_at(media.id, None)
        self.assertEqual((controller.project.settings.width, controller.project.settings.height),
                         (1080, 1920))


class WindowSequenceTests(_Reset):
    def test_new_switch_rename_duplicate_delete_and_undo(self) -> None:
        window, controller = self.window, self.window.controller
        media = self._with_media()
        controller.add_media_at(media.id, None)
        first = controller.active_sequence_id
        tabs = window.sequence_tabs
        self.assertEqual(tabs.names(), ["Séquence 1"])
        window.commands.trigger("sequence.new")
        self.assertEqual(tabs.names(), ["Séquence 1", "Séquence 2"])
        second = controller.active_sequence_id
        self.assertNotEqual(first, second)
        self.assertEqual(controller.project.timeline.clips, [])
        self.assertEqual(tabs.current_id(), second)
        tabs.tab_bar.setCurrentIndex(0)                       # clic sur l'onglet
        self.assertEqual(controller.active_sequence_id, first)
        self.assertEqual(len(controller.project.timeline.clips), 1)
        controller.rename_sequence(second, "Version courte")
        self.assertEqual(tabs.names(), ["Séquence 1", "Version courte"])
        copy = controller.duplicate_sequence(first)
        self.assertEqual(controller.active_sequence_id, copy)
        self.assertEqual(len(controller.project.timeline.clips), 1)
        self.assertEqual(tabs.names()[1], "Séquence 1 copie")
        self.assertTrue(controller.delete_sequence(copy))
        self.assertEqual(len(controller.project.sequences), 2)
        self.assertIsNone(controller.project.sequence(copy))
        controller.undo()
        self.assertIsNotNone(controller.project.sequence(copy))
        self.assertEqual(len(tabs.names()), 3)

    def test_the_last_sequence_cannot_be_deleted_and_cycle_needs_two(self) -> None:
        controller = self.window.controller
        self.assertFalse(controller.delete_sequence(controller.active_sequence_id))
        self.assertIsNotNone(self.commands.registry.get("sequence.delete").reason())
        self.assertIsNotNone(self.commands.registry.get("sequence.next").reason())
        controller.new_sequence()
        self.assertIsNone(self.commands.registry.get("sequence.next").reason())
        first = controller.project.sequences[0].id
        self.window.commands.trigger("sequence.next")
        self.assertEqual(controller.active_sequence_id, first)

    def test_the_tab_context_menu(self) -> None:
        tabs = self.window.sequence_tabs
        menu = tabs.context_menu_for(0)
        labels = [a.text() for a in menu.actions() if not a.isSeparator()]
        self.assertEqual(labels, ["Renommer…", "Dupliquer", "Supprimer la séquence",
                                  "Nouvelle séquence"])
        self.assertFalse(menu.actions()[3].isEnabled())       # une seule séquence

    def test_saving_and_reopening_keeps_the_sequences(self) -> None:
        controller = self.window.controller
        media = self._with_media()
        controller.add_media_at(media.id, None)
        controller.add_marker()
        controller.new_sequence("Teaser")
        folder = Path(tempfile.mkdtemp(prefix="cdseq-"))
        path = folder / "Film.cuvio.json"
        controller.save_project(path)
        controller.open_project(path)
        self.assertEqual([s.name for s in controller.project.sequences], ["Séquence 1", "Teaser"])
        self.assertEqual(controller.project.active_sequence.name, "Teaser")
        controller.activate_sequence(controller.project.sequences[0].id)
        self.assertEqual(len(controller.project.timeline.clips), 1)
        self.assertEqual(len(controller.project.markers), 1)

    def test_importing_a_project_adds_its_sequences_and_media(self) -> None:
        controller = self.window.controller
        # Un autre projet : un média, une séquence avec un clip.
        other = Project(name="Vlog Rome")
        other.media["m"] = _media()
        other.timeline.clips.append(TimelineClip(
            id="c1", media_id="m", timeline_start_us=0, source_in_us=0, source_out_us=2 * S))
        other.sequences.append(SequenceSlot(name="Teaser", data=Project().capture_sequence()))
        folder = Path(tempfile.mkdtemp(prefix="cdimp-"))
        path = folder / "rome.cuvio.json"
        from cuvio.services.project_manager import ProjectManager

        ProjectManager().save(other, path)
        # Le projet ouvert a déjà ce média sous un autre identifiant, et du contenu.
        mine = self._with_media(media_id="mine")
        controller.add_media_at(mine.id, None)
        created = controller.import_project_sequences(path)
        self.assertEqual(len(created), 2)
        names = [s.name for s in controller.project.sequences]
        self.assertEqual(names, ["Séquence 1", "Vlog Rome – Séquence 1", "Vlog Rome – Teaser"])
        self.assertEqual(controller.active_sequence_id, created[0])
        self.assertEqual(len(controller.project.media), 1)          # même fichier, un seul média
        self.assertEqual(controller.project.timeline.clips[0].media_id, "mine")
        controller.undo()
        self.assertEqual(len(controller.project.sequences), 1)

    def test_importing_into_an_empty_project_replaces_its_blank_sequence(self) -> None:
        controller = self.window.controller
        other = Project(name="Projet sans titre")
        folder = Path(tempfile.mkdtemp(prefix="cdimp2-"))
        path = folder / "Mariage.cuvio.json"
        from cuvio.services.project_manager import ProjectManager

        ProjectManager().save(other, path)
        controller.import_project_sequences(path)
        self.assertEqual([s.name for s in controller.project.sequences], ["Mariage"])


class WindowTitleStyleTests(_Reset):
    def _title(self) -> str:
        controller = self.window.controller
        title = controller.add_title_at("Bonjour", 0)
        title_id = title.id if hasattr(title, "id") else controller.project.timeline.title_clips[-1].id
        self.window.timeline_panel.view.select_title(title_id)
        self.app.processEvents()
        return title_id

    def test_the_monitor_and_timeline_menus_offer_text_styles(self) -> None:
        title_id = self._title()
        menu = QMenu()
        menu.addAction("Lecture / Pause")
        self.window.monitor.context_menu_extender(menu)
        first = menu.actions()[0]
        self.assertIsNotNone(first.menu())
        self.assertEqual(first.text(), "Style de texte")
        menu2 = QMenu()
        self.window.timeline_panel.view.title_menu_extender(menu2, title_id)
        self.assertEqual(menu2.actions()[0].text(), "Style de texte")

    def test_no_style_menu_without_a_title(self) -> None:
        menu = QMenu()
        menu.addAction("Lecture / Pause")
        self.window._add_title_style_menu(menu, None)
        self.assertEqual([a.text() for a in menu.actions()], ["Lecture / Pause"])

    def test_choosing_a_style_changes_the_title_in_one_undo(self) -> None:
        title_id = self._title()
        controller = self.window.controller
        store = self.window.text_widget.preset_library.store
        preset = next(p for p in store.presets if p.builtin and p.name == "Impact jaune") \
            if any(p.name == "Impact jaune" for p in store.presets) else store.presets[0]
        before = controller.project.timeline.title_clips[0].style.to_dict()
        steps = len(controller.history._undo) if hasattr(controller.history, "_undo") else None
        self.window._apply_title_style(title_id, preset)
        self.app.processEvents()
        after = controller.project.timeline.title_clips[0].style.to_dict()
        self.assertNotEqual(before, after)
        self.assertEqual(after["font_family"], preset.normalized_style()["font_family"])
        self.assertIn(preset.id, store.recents)
        if steps is not None:
            self.assertEqual(len(controller.history._undo), steps + 1)


if __name__ == "__main__":
    unittest.main()
