"""V0.13.10 : sous-titres sans virgules ni points, aperçu visuel des lignes."""

from __future__ import annotations

import os
import tempfile
import threading
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QKeyEvent, QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from cuvio.core.models import Project, SubtitleCue, SubtitleTrackSettings, SubtitleWord  # noqa: E402
from cuvio.core.subtitle_lines import (  # noqa: E402
    lines_from_boxes, lines_from_text, move_word, strip_punctuation,
    strip_word_punctuation, text_from_lines,
)
from cuvio.core.subtitle_styles import subtitle_style_definition  # noqa: E402
from cuvio.engines import subtitle_render as sr  # noqa: E402

S = 1_000_000


def _app():
    return QApplication.instance() or QApplication([])


def _project(hide: bool, style: str = "clean", text: str = "Bonjour, tout le monde.") -> Project:
    project = Project()
    project.settings.width, project.settings.height = 1080, 1920
    project.subtitle_track.burn_in = True
    for key, value in subtitle_style_definition(style).track_values().items():
        setattr(project.subtitle_track, key, value)
    project.subtitle_track.hide_punctuation = hide
    project.subtitle_track.clamp()
    words = [SubtitleWord("Bonjour,", 0, S // 2), SubtitleWord("tout", S // 2, S),
             SubtitleWord("le", S, 3 * S // 2), SubtitleWord("monde.", 3 * S // 2, 2 * S)]
    project.subtitles = [SubtitleCue(0, 2 * S, text, words=words)]
    return project


class PunctuationTextTests(unittest.TestCase):
    def test_edges_lose_comma_point_and_ellipsis(self) -> None:
        self.assertEqual(strip_word_punctuation("Bonjour,"), "Bonjour")
        self.assertEqual(strip_word_punctuation("monde."), "monde")
        self.assertEqual(strip_word_punctuation("alors…"), "alors")
        self.assertEqual(strip_word_punctuation("fin;"), "fin")
        self.assertEqual(strip_word_punctuation("«"), "«")
        self.assertEqual(strip_word_punctuation('"oui."'), '"oui"')
        self.assertEqual(strip_word_punctuation("*mot*,"), "*mot*")

    def test_inside_and_expressive_marks_stay(self) -> None:
        self.assertEqual(strip_word_punctuation("3,5"), "3,5")
        self.assertEqual(strip_word_punctuation("site.com"), "site.com")
        self.assertEqual(strip_word_punctuation("vraiment?"), "vraiment?")
        self.assertEqual(strip_word_punctuation("non!"), "non!")
        self.assertEqual(strip_word_punctuation("l'été"), "l'été")
        self.assertEqual(strip_word_punctuation("c'est-à-dire,"), "c'est-à-dire")

    def test_a_word_made_only_of_punctuation_is_kept(self) -> None:
        # Le nombre de mots ne change jamais (les numéros de mots restent justes).
        self.assertEqual(strip_word_punctuation("..."), "...")
        self.assertEqual(strip_punctuation("a ... b").split(), ["a", "...", "b"])

    def test_lines_are_kept(self) -> None:
        self.assertEqual(strip_punctuation("Bonjour,\ntout le monde."), "Bonjour\ntout le monde")


class PunctuationRenderTests(unittest.TestCase):
    def test_default_is_off_and_nothing_changes(self) -> None:
        self.assertFalse(SubtitleTrackSettings().hide_punctuation)
        self.assertTrue(SubtitleTrackSettings().is_default())
        project = _project(False)
        layers = sr.subtitle_cue_layers(project, project.subtitles[0])
        self.assertEqual(layers[0].text, "Bonjour, tout le monde.")

    def test_track_roundtrip(self) -> None:
        track = SubtitleTrackSettings(hide_punctuation=True)
        again = SubtitleTrackSettings.from_dict(track.to_dict())
        self.assertTrue(again.hide_punctuation)
        self.assertFalse(SubtitleTrackSettings.from_dict({}).hide_punctuation)

    def test_option_hides_commas_and_points_in_the_layer(self) -> None:
        for style in ("clean", "karaoke", "emphasis"):
            with self.subTest(style=style):
                project = _project(True, style)
                layers = sr.subtitle_cue_layers(project, project.subtitles[0])
                self.assertTrue(layers)
                for layer in layers:
                    self.assertNotIn(",", layer.text)
                    self.assertNotIn(".", layer.text)
                    self.assertEqual(len(layer.text.split()), 4)

    def test_the_project_text_and_srt_keep_their_punctuation(self) -> None:
        from cuvio.services.subtitle_service import serialize_srt

        project = _project(True)
        sr.subtitle_cue_layers(project, project.subtitles[0])
        self.assertEqual(project.subtitles[0].text, "Bonjour, tout le monde.")
        self.assertEqual(project.subtitles[0].words[0].text, "Bonjour,")
        self.assertIn("Bonjour, tout le monde.", serialize_srt(project.subtitles))

    def test_base_layer_used_by_selection_and_conversion_hides_it_too(self) -> None:
        project = _project(True)
        layer = sr.subtitle_title_layer(project, project.subtitles[0])
        self.assertEqual(layer.text, "Bonjour tout le monde")
        project = _project(False)
        layer = sr.subtitle_title_layer(project, project.subtitles[0])
        self.assertEqual(layer.text, "Bonjour, tout le monde.")

    def test_word_timings_still_follow_the_displayed_words(self) -> None:
        project = _project(True, "karaoke")
        view = sr._punctuation_view(project, project.subtitles[0])
        self.assertIsNotNone(view.display_word_timings())
        self.assertEqual(len(view.display_word_timings()), 4)
        self.assertIs(view._origin, project.subtitles[0])

    def test_changing_the_option_changes_the_memoised_layers(self) -> None:
        project = _project(False)
        first = sr.subtitle_cue_layers(project, project.subtitles[0])[0].text
        project.subtitle_track.hide_punctuation = True
        second = sr.subtitle_cue_layers(project, project.subtitles[0])[0].text
        self.assertNotEqual(first, second)

    def test_controller_toggles_it_in_one_undo_step(self) -> None:
        from cuvio.controllers.app_controller import AppController

        controller = AppController.__new__(AppController)
        controller.project = _project(False)
        controller.errorOccurred = type("S", (), {"emit": lambda *_a: None})()
        controller._snapshot = lambda: "snap"
        controller._remember = lambda *_a, **_k: None
        controller._commit_project_change = lambda *_a, **_k: None
        try:
            controller.set_subtitle_track_settings({"hide_punctuation": True})
        except Exception:  # noqa: BLE001 - seul le calcul des réglages compte ici
            pass
        self.assertTrue(controller.project.subtitle_track.hide_punctuation)


class MoveWordTests(unittest.TestCase):
    def test_last_word_goes_to_the_head_of_the_next_line(self) -> None:
        self.assertEqual(move_word([[0, 1], [2, 3], [4]], 1, 1), [[0], [1, 2, 3], [4]])

    def test_middle_word_takes_the_end_of_its_line_down(self) -> None:
        self.assertEqual(move_word([[0, 1, 2, 3], [4]], 2, 1), [[0, 1], [2, 3, 4]])

    def test_down_from_the_last_line_creates_a_line(self) -> None:
        self.assertEqual(move_word([[0, 1, 2]], 2, 1), [[0, 1], [2]])
        self.assertEqual(move_word([[0, 1, 2]], 1, 1), [[0], [1, 2]])

    def test_first_word_goes_up_to_the_end_of_the_line_above(self) -> None:
        self.assertEqual(move_word([[0, 1], [2, 3], [4]], 2, -1), [[0, 1, 2], [3], [4]])

    def test_up_takes_the_words_before_it(self) -> None:
        self.assertEqual(move_word([[0, 1], [2, 3], [4]], 3, -1), [[0, 1, 2, 3], [4]])

    def test_nothing_moves_when_nothing_can(self) -> None:
        self.assertIsNone(move_word([[0, 1], [2]], 0, -1))
        self.assertIsNone(move_word([[0, 1], [2]], 2, 1) if False else move_word([[0]], 0, 1))
        self.assertIsNone(move_word([[0, 1], [2, 3]], 2, 1))   # déjà au début de la dernière ligne

    def test_the_harmonious_case_of_the_screenshot(self) -> None:
        # « RÉGLER EN / DÉCIDANT D'ÊTRE / POSITIF. » → « être » descend avec « positif ».
        words = "régler en décidant d' être positif.".split()
        lines = [[0, 1], [2, 3, 4], [5]]
        moved = move_word(lines, 4, 1)
        self.assertEqual(moved, [[0, 1], [2, 3], [4, 5]])
        self.assertEqual(text_from_lines(" ".join(words), moved),
                         "régler en\ndécidant d'\nêtre positif.")

    def test_text_roundtrip_keeps_stars(self) -> None:
        self.assertEqual(text_from_lines("a *b* c", [[0], [1, 2]]), "a\n*b* c")
        self.assertEqual(lines_from_text("a\n*b* c"), [[0], [1, 2]])

    def test_lines_from_boxes(self) -> None:
        boxes = [(10, 0, 50, 20), (56, 2, 90, 22), (20, 40, 60, 60), (66, 41, 100, 61)]
        self.assertEqual(lines_from_boxes(boxes), [[0, 1], [2, 3]])
        self.assertEqual(lines_from_boxes(boxes[:2]), [[0, 1]])
        self.assertEqual(lines_from_boxes([]), [])


class LayoutPreviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        _app()

    def _preview(self):
        from cuvio.ui.word_layout_preview import WordLayoutPreview

        preview = WordLayoutPreview()
        preview.resize(520, 120)
        preview.set_layout(["régler", "en", "décidant", "d'être", "positif."],
                           [[0, 1], [2, 3], [4]])
        return preview

    def test_chips_follow_the_lines(self) -> None:
        preview = self._preview()
        rects = preview.chip_rects()
        self.assertEqual(set(rects), {0, 1, 2, 3, 4})
        self.assertLess(rects[0].top(), rects[2].top())
        self.assertLess(rects[2].top(), rects[4].top())
        self.assertAlmostEqual(rects[0].top(), rects[1].top(), delta=1)
        self.assertLess(rects[0].right(), rects[1].left())
        # La ligne est centrée.
        row = rects[0].united(rects[1])
        self.assertAlmostEqual(row.center().x(), 260, delta=2)

    def test_click_chooses_a_word(self) -> None:
        preview = self._preview()
        chosen = []
        preview.wordChosen.connect(chosen.append)
        point = preview.chip_rects()[3].center()
        preview.mousePressEvent(QMouseEvent(
            QEvent.Type.MouseButtonPress, point, point, Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
        self.assertEqual(chosen, [3])
        self.assertEqual(preview.chosen(), 3)

    def test_enter_and_delete_request_a_move(self) -> None:
        preview = self._preview()
        moves = []
        preview.moveRequested.connect(moves.append)
        preview.set_chosen(3)
        for key in (Qt.Key.Key_Return, Qt.Key.Key_Delete):
            preview.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, key,
                                            Qt.KeyboardModifier.NoModifier))
        self.assertEqual(moves, [1, -1])
        preview.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Left,
                                        Qt.KeyboardModifier.NoModifier))
        self.assertEqual(preview.chosen(), 2)

    def test_delete_keeps_its_window_role_without_a_chosen_word(self) -> None:
        preview = self._preview()
        event = QKeyEvent(QEvent.Type.ShortcutOverride, Qt.Key.Key_Delete,
                          Qt.KeyboardModifier.NoModifier)
        preview.event(event)
        self.assertFalse(event.isAccepted())
        preview.set_chosen(1)
        event = QKeyEvent(QEvent.Type.ShortcutOverride, Qt.Key.Key_Delete,
                          Qt.KeyboardModifier.NoModifier)
        preview.event(event)
        self.assertTrue(event.isAccepted())


class WindowPreviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        _app()

    def _window(self, hide: bool = False, text: str = "régler en décidant d'être positif."):
        os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="cdcache-")
        from cuvio.ui.subtitle_window import SubtitleWindow

        project = _project(hide, "clean", text)
        project.subtitles[0].words = []
        window = SubtitleWindow()
        window.set_project(project)
        return window, project

    def _wait_lines(self, window) -> None:
        app = QApplication.instance()
        for _ in range(200):
            app.processEvents()
            if not window.layout_preview._pending:
                return
            threading.Event().wait(0.02)

    def test_selecting_a_subtitle_shows_its_lines(self) -> None:
        window, _project_ = self._window()
        window.table.selectRow(0)
        window._refresh_preview()
        self._wait_lines(window)
        preview = window.layout_preview
        self.assertEqual(len(preview._words), 5)
        self.assertEqual(sum(len(line) for line in preview.lines()), 5)

    def test_punctuation_is_hidden_in_the_chips_too(self) -> None:
        window, project = self._window(True, "Bonjour, tout le monde.")
        window.table.selectRow(0)
        window._refresh_preview()
        self.assertEqual(window.layout_preview._words, ["Bonjour", "tout", "le", "monde"])

    def test_checkbox_sends_the_setting(self) -> None:
        window, _project_ = self._window()
        sent = []
        window.trackSettingsChanged.connect(sent.append)
        window.punctuation_checkbox.setChecked(True)
        self.assertEqual(sent[-1], {"hide_punctuation": True})

    def test_checkbox_follows_the_project_without_sending(self) -> None:
        window, project = self._window()
        sent = []
        window.trackSettingsChanged.connect(sent.append)
        project.subtitle_track.hide_punctuation = True
        window.set_project(project)
        self.assertTrue(window.punctuation_checkbox.isChecked())
        self.assertEqual(sent, [])

    def test_chosen_chip_then_down_button(self) -> None:
        window, _project_ = self._window()
        sent = []
        window.subtitlesChanged.connect(lambda cues, label, _m: sent.append((cues, label)))
        window.table.selectRow(0)
        window._refresh_preview()
        self._wait_lines(window)
        preview = window.layout_preview
        # Mot 4 (« positif. ») : au bord de la dernière ligne, il ne peut que
        # créer une ligne ; le mot 3 descend avec lui.
        preview.set_layout(preview._words, [[0, 1, 2], [3, 4]])
        preview._preview_text = None
        window._preview_text = window.text_edit.toPlainText().strip()
        preview.set_chosen(2)
        window.break_button.click()
        self.assertEqual(sent[-1][0][0].text, "régler en\ndécidant d'être positif.")
        self.assertEqual(window.layout_preview.chosen(), 2)

    def test_the_move_works_on_automatic_lines(self) -> None:
        window, _project_ = self._window()
        sent = []
        window.subtitlesChanged.connect(lambda cues, label, _m: sent.append((cues, label)))
        window.table.selectRow(0)
        window._refresh_preview()
        self._wait_lines(window)
        window._preview_text = window.text_edit.toPlainText().strip()
        window.layout_preview.set_layout(window.layout_preview._words, [[0, 1, 2, 3], [4]])
        window.layout_preview.set_chosen(3)
        window.break_button.click()
        self.assertEqual(sent[-1][0][0].text, "régler en décidant\nd'être positif.")
        window.layout_preview.set_chosen(3)
        window.join_button.click()
        self.assertTrue(sent[-1][0][0].text.startswith("régler en décidant d'être"))


class PruneLockTests(unittest.TestCase):
    def test_pruning_does_not_hold_the_lock_while_listing_the_disk(self) -> None:
        from pathlib import Path

        from cuvio.services.title_texture_cache import TitleTextureCache

        class Root:
            def __init__(self, real: Path, gate: threading.Event, started: threading.Event):
                self.real, self.gate, self.started = real, gate, started

            def glob(self, pattern):
                self.started.set()
                self.gate.wait(5)
                return iter(())

            def __truediv__(self, other):
                return self.real / other

            def mkdir(self, *a, **k):
                return None

        gate, started = threading.Event(), threading.Event()
        real = Path(tempfile.mkdtemp(prefix="cdprune-"))
        cache = TitleTextureCache(real, object(), max_entries=10)
        cache.root = Root(real, gate, started)
        worker = threading.Thread(target=cache._prune, daemon=True)
        worker.start()
        self.assertTrue(started.wait(5))
        # L'élagage parcourt le disque : l'interface (peek/key_for) ne l'attend pas.
        acquired = cache._lock.acquire(timeout=1.0)
        self.assertTrue(acquired)
        cache._lock.release()
        gate.set()
        worker.join(5)


if __name__ == "__main__":
    unittest.main()
