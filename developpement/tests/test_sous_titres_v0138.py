"""V0.13.8 : sous-titres plus harmonieux et plus fluides.

Lignes équilibrées (pas de mot seul), mêmes lignes à chaque état d'animation
(le mot clé qui grandit ne fait plus sauter les mots), retours à la ligne
choisis à la main, et un fil d'interface moins chargé pendant la lecture.
"""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from cuvio.core.models import Project, SubtitleCue, SubtitleTrackSettings, SubtitleWord  # noqa: E402
from cuvio.core.subtitle_lines import (  # noqa: E402
    break_before, join_before, move_break, starts_line, without_breaks,
    word_index_at, word_spans,
)
from cuvio.core.subtitle_styles import subtitle_style_definition  # noqa: E402
from cuvio.engines import subtitle_render as sr  # noqa: E402
from cuvio.services import subtitle_word_layout as wl  # noqa: E402
from cuvio.services.subtitle_word_layout import wrap_source_lines  # noqa: E402

S = 1_000_000


def _app():
    return QApplication.instance() or QApplication([])


def _wrap(text: str, width: float, per_char: float = 10.0, gap: float = 6.0):
    words = text.split()
    lines = wrap_source_lines(
        [words], words, lambda i: len(words[i]) * per_char, lambda a, b: gap, width)
    return [" ".join(words[i] for i in line) for line in lines]


class LineBreakTextTests(unittest.TestCase):
    text = "régler en décidant d'être positif."

    def test_word_under_the_cursor(self) -> None:
        self.assertEqual(word_spans("a bc")[1], (2, 4))
        self.assertEqual(word_index_at(self.text, 0), 0)
        self.assertEqual(word_index_at(self.text, 22), 3)      # dans « d'être »
        self.assertEqual(word_index_at(self.text, 18), 2)      # fin de « décidant »
        self.assertEqual(word_index_at("a  b", 2), 1)          # entre deux espaces : le suivant
        self.assertEqual(word_index_at(self.text, 999), 4)
        self.assertIsNone(word_index_at("   ", 1))

    def test_move_a_word_down_and_up(self) -> None:
        down = move_break(self.text, 3, 1)
        self.assertEqual(down, "régler en décidant\nd'être positif.")
        self.assertTrue(starts_line(down, 3))
        self.assertEqual(move_break(down, 3, 1), down)          # déjà en bas
        self.assertEqual(move_break(down, 3, -1), self.text)    # revient en haut
        self.assertEqual(break_before(self.text, 0), self.text)  # pas avant le 1er mot
        self.assertEqual(join_before(self.text, 2), self.text)   # rien à joindre

    def test_automatic_lines_remove_every_break(self) -> None:
        self.assertEqual(without_breaks("a b\nc  d\n\ne"), "a b c d e")


class BalancedWrapTests(unittest.TestCase):
    def test_no_word_left_alone_when_it_can_be_avoided(self) -> None:
        text = "RÉGLER EN DÉCIDANT D'ÊTRE POSITIF."
        for width in (170, 200, 230):
            lines = _wrap(text, width)
            with self.subTest(width=width, lines=lines):
                self.assertLessEqual(len(lines), 3)
                self.assertGreater(len(lines[-1].split()), 1)
                for line in lines:
                    self.assertLessEqual(len(line) * 10 + (len(line.split()) - 1) * 6, width)

    def test_fewest_lines_and_never_after_a_weak_word(self) -> None:
        text = "c'est quoi la santé mentale ? et pourquoi on en parle autant"
        words = text.split()
        greedy = wl._greedy_wrap(range(len(words)), lambda i: len(words[i]) * 10.0,
                                 lambda a, b: 6.0, 190)
        lines = _wrap(text, 190)
        self.assertEqual(len(lines), len(greedy))
        self.assertGreaterEqual(len(lines), 3)
        for line in lines[:-1]:
            self.assertNotIn(line.split()[-1], ("la", "de", "le", "en", "et", "on"))

    def test_text_that_fits_stays_on_one_line(self) -> None:
        self.assertEqual(_wrap("Bonjour tout le monde", 900), ["Bonjour tout le monde"])

    def test_breaks_chosen_by_hand_are_kept(self) -> None:
        words = ["un", "deux", "trois", "quatre"]
        lines = wrap_source_lines(
            [words[:1], words[1:]], words, lambda i: 40, lambda a, b: 6, 500)
        self.assertEqual(lines, [[0], [1, 2, 3]])


class SteadyLinesTests(unittest.TestCase):
    """Un mot clé qui grandit ne doit pas changer les lignes d'un état à l'autre."""

    def _project(self) -> Project:
        project = Project()
        project.settings.width, project.settings.height = 2160, 3840
        track = SubtitleTrackSettings()
        for key, value in subtitle_style_definition("emphasis").track_values().items():
            setattr(track, key, value)
        track.burn_in = True
        track.style_parameters.update({"keyword_scale": 1.5, "keyword_grow_ms": 160})
        track.clamp()
        project.subtitle_track = track
        texts = ["notre travail, l'école, etc.", "en bonne santé mentale,",
                 "faire face à des difficultés.", "de nombreux facteurs qui interagissent",
                 "régler en décidant d'être positif."]
        cues, start = [], 0
        for text in texts:
            words = text.split()
            step = 260_000
            cues.append(SubtitleCue(
                start, start + step * len(words), text,
                words=[SubtitleWord(w, start + i * step, start + (i + 1) * step)
                       for i, w in enumerate(words)]))
            start += step * len(words)
        project.subtitles = cues
        return project

    def test_same_lines_in_every_state(self) -> None:
        _app()
        os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="cdcache-")
        from cuvio.services.title_texture_cache import shared_title_texture_cache

        project = self._project()
        view = sr.preview_subtitle_project(project, 0.5)
        cache = shared_title_texture_cache()
        record: list = []
        original = wl._layout

        def spy(renderer, settings, title, *args, **kwargs):
            plan = original(renderer, settings, title, *args, **kwargs)
            if plan is not None:
                words = [w for line in wl._lines(title) for w in line]
                record.append(tuple(tuple(words[i] for i in line) for line in plan["lines"]))
            return plan

        renderer = cache.renderer
        wl._WRAP_MEMO.clear()
        with mock.patch.object(wl, "_layout", spy):
            for cue in project.subtitles:
                shapes = set()
                layers = sr.subtitle_cue_layers(view, cue)
                self.assertGreater(len(layers), 1, cue.text)
                for layer in layers:
                    record.clear()
                    # Rendu direct (sans le cache disque partagé avec les autres tests).
                    wl.render_layout_state(renderer, layer, view.settings)
                    if record:
                        shapes.add(record[-1])
                with self.subTest(cue=cue.text):
                    self.assertGreater(len(shapes), 0)
                    self.assertEqual(len(shapes), 1, shapes)

    def test_states_share_the_widest_size_of_each_word(self) -> None:
        _app()
        project = self._project()
        view = sr.preview_subtitle_project(project, 0.5)
        layers = sr.subtitle_cue_layers(view, project.subtitles[1])
        shared = {tuple(layer._subtitle_render.get("wrap_scales") or ()) for layer in layers}
        self.assertEqual(len(shared), 1)
        scales = list(shared)[0]
        self.assertAlmostEqual(max(scales), 1.5, places=2)


class SignatureScopeTests(unittest.TestCase):
    def test_track_signature_is_computed_once_per_image(self) -> None:
        project = Project()
        project.settings.width, project.settings.height = 1080, 1920
        project.subtitle_track.burn_in = True
        project.subtitles = [
            SubtitleCue(i * S, (i + 1) * S, f"mot {i} deux trois") for i in range(12)]
        calls = []
        original = SubtitleTrackSettings.to_dict

        def counting(self):
            calls.append(1)
            return original(self)

        with mock.patch.object(SubtitleTrackSettings, "to_dict", counting):
            with sr.signature_scope():
                for cue in project.subtitles:
                    sr.subtitle_cue_layers(project, cue)
            inside = len(calls)
            calls.clear()
            for cue in project.subtitles:
                sr.subtitle_cue_layers(project, cue)
            outside = len(calls)
        self.assertEqual(inside, 1)
        self.assertEqual(outside, 12)

    def test_scope_does_not_hide_a_changed_track(self) -> None:
        project = Project()
        project.subtitles = [SubtitleCue(0, S, "un deux")]
        with sr.signature_scope():
            first = sr._track_signature(project.subtitle_track)
        project.subtitle_track.position_y_percent = 30.0
        with sr.signature_scope():
            second = sr._track_signature(project.subtitle_track)
        self.assertNotEqual(first, second)


class MonitorLoadTests(unittest.TestCase):
    def test_warmup_is_not_recomputed_at_every_frame(self) -> None:
        _app()
        from cuvio.ui.video_monitor import FrameCanvas

        project = Project()
        project.settings.width, project.settings.height = 1080, 1920
        project.subtitle_track.burn_in = True
        project.subtitles = [SubtitleCue(0, 10 * S, "un deux trois quatre")]
        canvas = FrameCanvas()
        canvas.resize(300, 520)
        canvas.set_frame(bytes(270 * 480 * 4), 270, 480)
        canvas.set_context(project, None, 0)
        canvas.set_playing(True)
        with mock.patch.object(canvas, "_queue_subtitle_texture_warmup") as warm:
            started = time.monotonic()
            for frame in range(30):
                canvas.set_position(frame * 33_333)
            elapsed = time.monotonic() - started
            calls_in_one_second = warm.call_count
            canvas.set_position(8 * S)      # grand saut : recalculé tout de suite
            self.assertEqual(warm.call_count, calls_in_one_second + 1)
        self.assertLess(elapsed, 5.0)
        self.assertLessEqual(calls_in_one_second, 3)
        canvas.set_playing(False)

    def test_scaled_view_is_reused(self) -> None:
        _app()
        from cuvio.ui.video_monitor import FrameCanvas

        project = Project()
        project.settings.width, project.settings.height = 2160, 3840
        canvas = FrameCanvas()
        canvas.resize(300, 520)
        canvas.set_frame(bytes(270 * 480 * 4), 270, 480)
        canvas.set_context(project, None, 0)
        self.assertIs(canvas._subtitle_project(), canvas._subtitle_project())
        before = canvas._subtitle_project().settings.width
        project.settings.width = 1080
        project.settings.height = 1920
        self.assertLess(canvas._subtitle_project().settings.width, before)


class WindowLineButtonsTests(unittest.TestCase):
    def _window(self):
        _app()
        from cuvio.ui.subtitle_window import SubtitleWindow

        project = Project()
        project.subtitles = [
            SubtitleCue(0, 2 * S, "régler en décidant d'être positif."),
            SubtitleCue(2 * S, 4 * S, "un\ndeux trois"),
        ]
        window = SubtitleWindow()
        window.set_project(project)
        return window

    def test_word_goes_down_then_up(self) -> None:
        window = self._window()
        sent: list = []
        window.subtitlesChanged.connect(lambda cues, label, _m: sent.append((cues, label)))
        window.table.selectRow(0)
        cursor = window.text_edit.textCursor()
        cursor.setPosition(window.text_edit.toPlainText().index("être") + 1)  # dans « d'être »
        window.text_edit.setTextCursor(cursor)
        window.break_button.click()
        self.assertEqual(sent[-1][0][0].text, "régler en décidant\nd'être positif.")
        self.assertEqual(sent[-1][1], "Retour à la ligne d’un sous-titre")
        window.table.selectRow(0)
        cursor = window.text_edit.textCursor()
        cursor.setPosition(window.text_edit.toPlainText().index("d'être") + 2)
        window.text_edit.setTextCursor(cursor)
        window.join_button.click()
        # V0.13.10 : « d'être » remonte seul à la ligne du dessus.
        self.assertEqual(sent[-1][0][0].text, "régler en décidant d'être\npositif.")

    def test_automatic_lines_clear_hand_made_breaks(self) -> None:
        window = self._window()
        sent: list = []
        window.subtitlesChanged.connect(lambda cues, label, _m: sent.append(cues))
        window.table.clearSelection()
        window.auto_lines_button.click()      # aucun choisi : tous
        self.assertEqual([cue.text for cue in sent[-1]],
                         ["régler en décidant d'être positif.", "un deux trois"])

    def test_buttons_follow_the_selection_and_the_lock(self) -> None:
        window = self._window()
        window.table.selectRow(0)
        self.assertTrue(window.break_button.isEnabled())
        window.table.clearSelection()
        self.assertFalse(window.break_button.isEnabled())
        self.assertTrue(window.auto_lines_button.isEnabled())


if __name__ == "__main__":
    unittest.main()
