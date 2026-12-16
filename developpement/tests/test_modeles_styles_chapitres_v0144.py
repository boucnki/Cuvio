"""V0.14.4 : modèles de projet, Mes styles, marqueurs et chapitres YouTube."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from cuvio.core.models import MediaAsset, Project, TimelineClip, TitleClip  # noqa: E402
from cuvio.core.models.marker import Marker, sorted_markers  # noqa: E402
from cuvio.services import my_styles  # noqa: E402
from cuvio.services.project_templates import TEMPLATES, apply_template, template  # noqa: E402
from cuvio.services.youtube_chapters import chapter_timecode, youtube_chapters  # noqa: E402

from test_registre_commandes_v0140 import _WindowCase  # noqa: E402

S = 1_000_000


class _Playback:
    def __init__(self) -> None:
        self.timeline_position_us = 0

    def seek_timeline(self, position) -> None:
        self.timeline_position_us = int(position)

    def __getattr__(self, name):
        return lambda *a, **k: None


def _project() -> Project:
    project = Project()
    project.media["v"] = MediaAsset(
        id="v", source_path=str(Path(tempfile.gettempdir()) / "cd144.mp4"), filename="cd144.mp4",
        duration_us=60 * S, width=1920, height=1080, fps_numerator=30, has_video=True,
        has_audio=True)
    project.timeline.clips.append(TimelineClip(
        id="a", media_id="v", timeline_start_us=0, source_in_us=0, source_out_us=30 * S))
    project.timeline.clips.append(TimelineClip(
        id="b", media_id="v", timeline_start_us=30 * S, source_in_us=0, source_out_us=30 * S))
    project.timeline.title_clips.append(TitleClip(id="t1", text="Bonjour", timeline_start_us=0))
    return project


def _controller():
    from cuvio.controllers.app_controller import AppController

    controller = AppController(playback=_Playback())
    controller.project = _project()
    controller.timeline_engine.timeline = controller.project.timeline
    return controller


class TemplateTests(unittest.TestCase):
    def test_three_templates_with_the_promised_formats(self) -> None:
        self.assertEqual([t.key for t in TEMPLATES], ["youtube", "short", "podcast"])
        short = template("short")
        self.assertEqual((short.width, short.height), (1080, 1920))
        self.assertIsNone(template("inconnu"))

    def test_applying_the_short_template_sets_format_fps_and_subtitles(self) -> None:
        project = apply_template(Project(), template("short"))
        self.assertEqual((project.settings.width, project.settings.height), (1080, 1920))
        self.assertEqual(project.settings.fps_numerator, 30)
        self.assertEqual(project.subtitle_track.style_id, "block")
        self.assertEqual(project.subtitle_track.max_words, 3)
        self.assertEqual(project.subtitle_track.word_timing_mode, "word")
        self.assertEqual(project.name, "Short 9:16")
        self.assertNotEqual(project.subtitle_track.style.to_dict(),
                            Project().subtitle_track.style.to_dict())

    def test_podcast_runs_at_25(self) -> None:
        project = apply_template(Project(), template("podcast"))
        self.assertEqual(project.settings.fps_numerator, 25)
        self.assertEqual(project.subtitle_track.max_lines, 2)

    def test_the_controller_starts_a_fresh_project_from_a_template(self) -> None:
        controller = _controller()
        self.assertTrue(controller.new_project_from_template("youtube"))
        self.assertEqual(controller.project.timeline.clips, [])
        self.assertEqual(controller.project.settings.fps_numerator, 30)
        self.assertFalse(controller.new_project_from_template("nope"))


class MyStylesTests(unittest.TestCase):
    def setUp(self) -> None:
        os.environ["CUVIO_MY_STYLES"] = os.path.join(tempfile.mkdtemp(prefix="cdsty-"), "s.json")

    def tearDown(self) -> None:
        os.environ.pop("CUVIO_MY_STYLES", None)

    def _styled_project(self) -> Project:
        from cuvio.core.clip_effects import ClipEffect
        from cuvio.core.subtitle_styles import subtitle_style_definition

        project = _project()
        project.timeline.title_clips[0].style.font_family = "Oswald"
        project.timeline.title_clips[0].style.outline_width_px = 6.0
        kind = next(iter(__import__("cuvio.core.clip_effects", fromlist=["EFFECT_CATALOG"]).EFFECT_CATALOG))
        effect = ClipEffect.create(kind)
        effect.amount = 42.0
        project.timeline.clips[0].effects.append(effect)
        project.timeline.clips[0].voice_enhancement_enabled = True
        project.timeline.clips[0].voice_settings = {"intensity": "strong"}
        values = subtitle_style_definition("block").track_values()
        merged = project.subtitle_track.to_dict()
        merged.update(values)
        merged["max_words"] = 4
        from cuvio.core.models.subtitle import SubtitleTrackSettings

        project.subtitle_track = SubtitleTrackSettings.from_dict(merged)
        return project

    def test_capture_keeps_the_four_parts(self) -> None:
        bundle = my_styles.capture_bundle(self._styled_project(), "Mon look")
        self.assertEqual(bundle["name"], "Mon look")
        self.assertEqual(bundle["subtitles"]["style_id"], "block")
        self.assertEqual(bundle["subtitles"]["max_words"], 4)
        self.assertEqual(bundle["title_style"]["font_family"], "Oswald")
        self.assertEqual(bundle["effects"][0]["amount"], 42.0)
        self.assertEqual(bundle["voice"]["intensity"], "strong")
        summary = my_styles.bundle_summary(bundle)
        for word in ("block", "titre", "1 effet", "voix"):
            self.assertIn(word, summary)

    def test_save_load_replace_and_delete(self) -> None:
        bundle = my_styles.capture_bundle(self._styled_project(), "Look A")
        my_styles.save_bundle(bundle)
        my_styles.save_bundle(my_styles.capture_bundle(Project(), "Look B"))
        self.assertEqual([b["name"] for b in my_styles.load_bundles()], ["Look B", "Look A"])
        my_styles.save_bundle(my_styles.capture_bundle(Project(), "look a"))     # remplace
        self.assertEqual(len(my_styles.load_bundles()), 2)
        self.assertEqual(my_styles.bundle("LOOK A")["name"], "look a")
        my_styles.delete_bundle("Look B")
        self.assertEqual([b["name"] for b in my_styles.load_bundles()], ["look a"])
        with self.assertRaises(ValueError):
            my_styles.save_bundle({"name": "  "})

    def test_apply_restyles_another_project_in_one_undo(self) -> None:
        bundle = my_styles.capture_bundle(self._styled_project(), "Mon look")
        controller = _controller()
        target = controller.project
        target.subtitle_track.locked = True        # l'état de la piste reste
        touched = controller.apply_style_bundle(bundle)
        self.assertEqual(touched, {"subtitles": 1, "titles": 1, "effects": 2, "voice": 2})
        self.assertEqual(target.subtitle_track.style_id, "block")
        self.assertTrue(target.subtitle_track.locked)
        self.assertEqual(target.timeline.title_clips[0].style.font_family, "Oswald")
        self.assertEqual(target.timeline.clips[1].effects[0].amount, 42.0)
        self.assertNotEqual(target.timeline.clips[0].effects[0].id, bundle["effects"][0]["id"])
        self.assertTrue(target.timeline.clips[1].voice_enhancement_enabled)
        self.assertEqual(controller.history.undo_label, "Style « Mon look »")
        controller.undo()
        self.assertEqual(controller.project.timeline.clips[1].effects, [])
        self.assertEqual(controller.project.timeline.title_clips[0].style.font_family,
                         TitleClip(id="x").style.font_family)

    def test_apply_can_target_selected_clips_only(self) -> None:
        bundle = my_styles.capture_bundle(self._styled_project(), "Mon look")
        controller = _controller()
        touched = controller.apply_style_bundle(bundle, clip_ids=["b"])
        self.assertEqual(touched["effects"], 1)
        self.assertEqual(controller.project.timeline.clips[0].effects, [])
        self.assertEqual(len(controller.project.timeline.clips[1].effects), 1)


class MarkerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_markers_survive_save_and_load_and_are_a_feature(self) -> None:
        project = _project()
        project.markers.append(Marker(12 * S, "Le sujet"))
        project.markers.append(Marker(0, "Intro"))
        data = project.to_dict()
        self.assertIn("markers_v1", data["required_features"])
        self.assertEqual([m["name"] for m in data["markers"]], ["Intro", "Le sujet"])
        loaded = Project.from_dict(data)
        self.assertEqual([m.name for m in sorted_markers(loaded.markers)], ["Intro", "Le sujet"])
        self.assertNotIn("markers", Project().to_dict())

    def test_add_rename_move_remove_navigate_with_undo(self) -> None:
        controller = _controller()
        playback = controller.playback
        playback.timeline_position_us = 10 * S
        marker = controller.add_marker()
        self.assertEqual(marker.time_us, 10 * S)
        self.assertEqual(controller.history.undo_label, "Marqueur")
        same = controller.add_marker()                       # déjà un là : pas de doublon
        self.assertIs(same, marker)
        self.assertEqual(len(controller.project.markers), 1)
        controller.add_marker(40 * S, "Fin")
        self.assertTrue(controller.rename_marker(marker.id, "Début"))
        self.assertFalse(controller.rename_marker(marker.id, "Début"))
        self.assertTrue(controller.move_marker(marker.id, 5 * S))
        self.assertIsNotNone(controller.marker_at(5 * S))
        playback.timeline_position_us = 20 * S
        self.assertEqual(controller.go_to_marker(-1), 5 * S)
        self.assertEqual(controller.go_to_marker(1), 40 * S)
        self.assertIsNone(controller.go_to_marker(1))
        self.assertTrue(controller.remove_marker())           # celui sous la tête (40 s)
        self.assertEqual([m.name for m in controller.project.markers], ["Début"])
        errors: list[str] = []
        controller.errorOccurred.connect(errors.append)
        playback.timeline_position_us = 25 * S
        self.assertFalse(controller.remove_marker())
        self.assertTrue(errors)
        controller.undo()
        self.assertEqual(len(controller.project.markers), 2)

    def test_markers_do_not_change_the_render_copy(self) -> None:
        from cuvio.engines.offline_media import strip_offline_clips

        project = _project()
        base = strip_offline_clips(project.to_dict(), set())
        project.markers.append(Marker(3 * S, "x"))
        with_markers = project.to_dict()
        with_markers.pop("markers")
        with_markers["required_features"] = [
            f for f in with_markers["required_features"] if f != "markers_v1"]
        with_markers["project"].pop("modified_at")
        base["project"].pop("modified_at")
        self.assertEqual(with_markers, base)


class ChaptersTests(unittest.TestCase):
    def test_timecodes(self) -> None:
        self.assertEqual(chapter_timecode(0), "00:00")
        self.assertEqual(chapter_timecode(83 * S), "01:23")
        self.assertEqual(chapter_timecode(3725 * S), "1:02:05")

    def test_chapters_text_with_an_intro_added_at_zero(self) -> None:
        project = _project()
        project.markers.append(Marker(25 * S, "Le sujet"))
        project.markers.append(Marker(45 * S, ""))
        result = youtube_chapters(project)
        self.assertEqual(result.lines, ["00:00 Intro", "00:25 Le sujet", "00:45 Chapitre 2"])
        self.assertTrue(any("00:00" in w for w in result.warnings))
        self.assertFalse(any("moins de 10 s" in w for w in result.warnings))

    def test_warnings_for_short_chapters_and_too_few(self) -> None:
        project = _project()
        project.markers.append(Marker(0, "Intro"))
        project.markers.append(Marker(4 * S, "Trop court"))
        result = youtube_chapters(project)
        self.assertEqual(result.lines[0], "00:00 Intro")
        self.assertTrue(any("Intro » dure moins de 10 s" in w for w in result.warnings))
        self.assertTrue(any("au moins 3 chapitres" in w for w in result.warnings))

    def test_no_markers(self) -> None:
        result = youtube_chapters(_project())
        self.assertEqual(result.lines, [])
        self.assertEqual(result.text, "")
        self.assertTrue(result.warnings)


class WindowTests(_WindowCase):
    def setUp(self) -> None:
        super().setUp()
        os.environ["CUVIO_MY_STYLES"] = os.path.join(tempfile.mkdtemp(prefix="cdsty-"), "s.json")
        controller = self.window.controller
        controller.project = _project()
        controller.timeline_engine.timeline = controller.project.timeline
        self.window.playback.set_project(controller.project)
        controller._emit_full_project()
        self.app.processEvents()

    def tearDown(self) -> None:
        os.environ.pop("CUVIO_MY_STYLES", None)
        controller = self.window.controller
        controller.project = Project()
        controller.timeline_engine.timeline = controller.project.timeline
        controller.history.clear()
        controller._emit_history()
        self.window.playback.set_project(controller.project)
        controller._emit_full_project()

    def test_the_commands_exist_without_shortcut_conflicts(self) -> None:
        registry = self.commands.registry
        for command_id in ("file.new_youtube", "file.new_short", "file.new_podcast", "marker.add",
                           "marker.rename", "marker.remove", "marker.prev", "marker.next",
                           "file.chapters", "style.manage"):
            self.assertIn(command_id, registry, command_id)
        self.assertEqual(registry.get("marker.add").shortcuts, ("M",))
        self.assertEqual(registry.shortcut_conflicts(), {})
        self.assertIn("Pose d’abord un marqueur", registry.get("file.chapters").reason())

    def test_m_adds_a_marker_drawn_in_the_ruler(self) -> None:
        window = self.window
        window.playback.seek_timeline(10 * S)
        self.commands.trigger("marker.add")
        markers = window.controller.project.markers
        self.assertEqual(len(markers), 1)
        view = window.timeline_panel.view
        x = markers[0].time_us / 1_000_000 * view.pixels_per_second
        self.assertIs(view.marker_at_x(x + 2), markers[0])
        self.assertIsNone(view.marker_at_x(x + 50))
        self.commands.refresh()
        self.assertTrue(self.commands.action("file.chapters").isEnabled())

    def test_the_styles_dialog_saves_and_applies(self) -> None:
        from cuvio.ui.styles_dialog import MyStylesDialog

        dialog = MyStylesDialog(self.window.controller, None)
        self.assertEqual(dialog.list.count(), 0)
        self.assertTrue(dialog.save_current("Test"))
        self.assertEqual(dialog.list.count(), 1)
        self.assertIn("Test", dialog.list.item(0).text())
        self.assertTrue(dialog.apply_selected())
        self.assertEqual(dialog.applied["subtitles"], 1)
        dialog2 = MyStylesDialog(self.window.controller, None)
        self.assertTrue(dialog2.delete_selected(confirm=False))
        self.assertEqual(dialog2.list.count(), 0)
        dialog.deleteLater()
        dialog2.deleteLater()

    def test_the_chapters_dialog_shows_the_text(self) -> None:
        from cuvio.ui.styles_dialog import ChaptersDialog

        controller = self.window.controller
        controller.add_marker(20 * S, "Milieu")
        dialog = ChaptersDialog(controller.youtube_chapters_text(), None)
        self.assertIn("00:00 Intro", dialog.text.toPlainText())
        self.assertIn("00:20 Milieu", dialog.text.toPlainText())
        dialog.copy()
        self.assertEqual(QApplication.clipboard().text(), dialog.text.toPlainText())
        dialog.deleteLater()


if __name__ == "__main__":
    unittest.main()
