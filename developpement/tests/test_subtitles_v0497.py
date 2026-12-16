"""V0.4.9.7 — smoother captions: chained fades, no flash captions, lighter
monitor images, visual keyword growth and a keyword chooser."""
from __future__ import annotations

import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from cuvio.core.models import Project, SubtitleCue, SubtitleWord
from cuvio.core.subtitle_styles import subtitle_style_definition
from cuvio.engines import subtitle_render as sr


def _cue(text: str, start: float, step: float = 0.2) -> SubtitleCue:
    words = text.split()
    return SubtitleCue(
        int(start * 1e6), int((start + step * len(words)) * 1e6), text,
        words=[SubtitleWord(w, int((start + i * step) * 1e6), int((start + (i + 1) * step) * 1e6))
               for i, w in enumerate(words)],
    )


def _project(style_id: str, cues, width: int = 1080, height: int = 1920) -> Project:
    project = Project()
    project.settings.width, project.settings.height = width, height
    project.settings.fps_numerator = 30
    for key, value in subtitle_style_definition(style_id).track_values().items():
        setattr(project.subtitle_track, key, value)
    project.subtitle_track.burn_in = True
    project.subtitle_track.clamp()
    project.subtitles = list(cues)
    return project


class ChainTests(unittest.TestCase):
    def test_chained_captions_do_not_fade_out_and_in(self) -> None:
        first = _cue("je vais faire", 1.0)
        second = _cue("les questions pour", 1.6)       # starts when first ends
        alone = _cue("plus tard", 4.0)
        project = _project("podcast", [first, second, alone])
        a = sr.subtitle_cue_layers(project, first)
        b = sr.subtitle_cue_layers(project, second)
        c = sr.subtitle_cue_layers(project, alone)
        self.assertIsNotNone(a[0].animation.entry)       # nothing before it
        self.assertIsNone(a[-1].animation.exit)          # chained to the next
        self.assertIsNone(b[0].animation.entry)
        self.assertIsNotNone(c[0].animation.entry)
        self.assertIsNotNone(c[-1].animation.exit)

    def test_monitor_layers_follow_the_same_rule(self) -> None:
        first = _cue("je vais faire", 1.0)
        second = _cue("les questions pour", 1.6)
        project = _project("podcast", [first, second])
        active = sr.active_subtitle_titles(project, 1_650_000)
        self.assertEqual(len(active), 1)
        self.assertIsNone(active[0].animation.entry)


class FlashTests(unittest.TestCase):
    def test_regroup_avoids_flash_captions(self) -> None:
        from cuvio.services.transcription_service import regroup_subtitle_cues

        timed = [("Donc,", 4.02, 5.68), ("je", 5.92, 5.98), ("vais", 5.98, 6.04),
                 ("faire", 6.04, 6.12), ("les", 6.12, 6.30), ("questions", 6.30, 6.60),
                 ("pour", 6.60, 6.75), ("le", 6.75, 6.96), ("mois", 6.96, 7.30),
                 ("de", 7.30, 7.45), ("novembre.", 7.45, 7.92)]
        words = [SubtitleWord(t, int(a * 1e6), int(b * 1e6)) for t, a, b in timed]
        cue = SubtitleCue(words[0].start_us, words[-1].end_us,
                          " ".join(t for t, _a, _b in timed), words=words)
        for limit in (4, 5):
            cues = regroup_subtitle_cues([cue], duration_us=9_000_000, max_words=limit)
            shortest = min(c.end_us - c.start_us for c in cues)
            with self.subTest(limit=limit):
                self.assertGreaterEqual(shortest, 500_000)
                self.assertTrue(all(c.words_match_text() for c in cues))
                for before, after in zip(cues, cues[1:]):
                    self.assertLessEqual(before.end_us, after.start_us)


class GrowTests(unittest.TestCase):
    def test_keyword_growth_is_drawn_not_rerendered(self) -> None:
        cue = _cue("pour le mois *novembre*", 0.0, 0.3)
        project = _project("podcast", [cue])
        states = sr.subtitle_word_states(project, cue)
        spoken = [s for begin, _e, s in states if begin >= 899_000]
        # One layout once the keyword is said; growth = visual scale only.
        self.assertEqual(len({repr(s["attrs"]) for s in spoken}), 1)
        ratios = [s["words"][3][8] for s in spoken]
        self.assertLess(ratios[0], 1.0)
        self.assertEqual(ratios[-1], 1.0)


class MonitorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_caption_images_are_reduced_to_the_monitor(self) -> None:
        from cuvio.ui.video_monitor import FrameCanvas, _preview_scale

        self.assertEqual(_preview_scale(0.2), 0.25)
        self.assertEqual(_preview_scale(0.95), 1.0)
        cue = _cue("pour le mois *novembre*", 0.0, 0.3)
        project = _project("bubble", [cue], 2160, 3840)
        canvas = FrameCanvas()
        canvas._project = project
        canvas._image = QImage(270, 480, QImage.Format.Format_RGB32)
        canvas.resize(320, 560)
        geometries = {}
        for scale in (1.0, 0.25):
            canvas._title_images.clear()
            with mock.patch.object(canvas, "_subtitle_preview_scale", return_value=scale):
                # V0.13.5 : la couche est calculée sur la toile de l'aperçu.
                layer = sr.subtitle_cue_layers(canvas._subtitle_project(), cue)[-1]
                entry = canvas._title_image(layer)
                geometries[scale] = canvas._title_geometry(layer)
            if scale < 1:
                # V0.13.5 : toile à 2 fois la taille affichée (0,25 → 0,5).
                self.assertLess(entry[0].width(), 0.55 * full_width + 2)
            else:
                full_width = entry[0].width()
        # Même taille affichée (à 2 % près : texte dessiné sur une toile 4 fois
        # plus petite, arrondis de la police).
        # On compare l'encre (contour visible), pas les marges transparentes.
        boxes = {scale: geometry["polygon"].boundingRect()
                 for scale, geometry in geometries.items()}
        self.assertAlmostEqual(boxes[1.0].width(), boxes[0.25].width(),
                               delta=0.03 * boxes[1.0].width())
        self.assertAlmostEqual(boxes[1.0].height(), boxes[0.25].height(),
                               delta=0.05 * boxes[1.0].height())


class KeywordChooserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_choose_then_reset_the_keyword(self) -> None:
        from cuvio.ui.subtitle_window import SubtitleWindow

        cue = _cue("pour le mois novembre.", 0.0, 0.3)
        project = _project("podcast", [cue])
        window = SubtitleWindow()
        window.set_project(project)
        emitted = []
        window.subtitlesChanged.connect(lambda cues, label, _m: emitted.append(cues))
        window.table.selectRow(0)
        combo = window.keyword_combo
        self.assertTrue(combo.isEnabled())
        self.assertTrue(combo.itemText(0).startswith("Automatique"))
        combo.setCurrentIndex(combo.findData(2))
        window._keyword_chosen(0)
        chosen = emitted[-1][0]
        self.assertEqual(chosen.text, "pour le *mois* novembre.")
        self.assertTrue(chosen.words_match_text())
        self.assertEqual(sr.caption_keywords(chosen.text, 1), [2])
        combo.setCurrentIndex(0)
        window._keyword_chosen(0)
        self.assertEqual(emitted[-1][0].text, "pour le mois novembre.")


if __name__ == "__main__":
    unittest.main()
