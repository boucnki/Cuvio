"""V0.4.9.8 — stabilisation: image budget, captions kept inside the frame,
cheap chained-caption lookup, fallback reset on style change."""
from __future__ import annotations

import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from cuvio.core.models import Project, SubtitleCue, SubtitleWord
from cuvio.core.subtitle_styles import SUBTITLE_STYLES, subtitle_style_definition
from cuvio.engines import subtitle_render as sr

LONG = "une phrase vraiment très longue avec beaucoup de mots pour tester le retour à la ligne"


def _cue(text: str, start: float = 1.0, step: float = 0.2, timed: bool = True) -> SubtitleCue:
    words = text.split()
    return SubtitleCue(
        int(start * 1e6), int((start + step * len(words)) * 1e6), text,
        words=[SubtitleWord(w.strip("*"), int((start + i * step) * 1e6),
                            int((start + (i + 1) * step) * 1e6)) for i, w in enumerate(words)]
        if timed else [],
    )


def _project(style_id: str, cues, size=(1080, 1920)) -> Project:
    project = Project()
    project.settings.width, project.settings.height = size
    project.settings.fps_numerator = 30
    for key, value in subtitle_style_definition(style_id).track_values().items():
        setattr(project.subtitle_track, key, value)
    project.subtitle_track.burn_in = True
    project.subtitle_track.clamp()
    project.subtitles = list(cues)
    return project


class BudgetTests(unittest.TestCase):
    def test_long_captions_stay_within_the_image_budget(self) -> None:
        for definition in SUBTITLE_STYLES[17:]:
            cue = _cue(LONG)
            project = _project(definition.style_id, [cue])
            layers = sr.subtitle_cue_layers(project, cue)
            with self.subTest(style=definition.style_id):
                self.assertLessEqual(len(layers), sr.MAX_LAYOUT_STATES)
                self.assertEqual(layers[0].timeline_start_us, cue.start_us)

    def test_short_captions_keep_their_full_animation(self) -> None:
        cue = _cue("pour le mois *novembre*", step=0.3)
        project = _project("bubble", [cue])
        states = sr.subtitle_word_states(project, cue)
        self.assertIn(0.6, {word[8] for _a, _b, s in states for word in s["words"]})


class FrameFitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        from cuvio.services.bundled_fonts import ensure_bundled_fonts_registered
        from cuvio.services.title_texture_cache import (
            QtTitleTextureRenderer, SoftEffectsTitleRenderer, TitleTextureCache,
        )

        ensure_bundled_fonts_registered()
        cls.cache = TitleTextureCache(
            tempfile.mkdtemp(), SoftEffectsTitleRenderer(QtTitleTextureRenderer())
        )

    def test_a_long_pile_fits_in_the_frame(self) -> None:
        for size in ((1080, 1920), (1920, 1080)):
            cue = _cue(LONG)
            project = _project("stack", [cue], size)
            layer = sr.subtitle_cue_layers(project, cue)[-1]
            descriptor = self.cache.descriptor(layer, project.settings)
            height = descriptor.height / max(1.0, descriptor.raster_scale)
            top = size[1] / 2 + layer.position_y - height / 2
            with self.subTest(size=size):
                self.assertGreaterEqual(top, 0)
                self.assertLessEqual(top + height, size[1])


class ChainTests(unittest.TestCase):
    def test_chain_flags_follow_edits(self) -> None:
        first, second = _cue("je vais faire", 1.0), _cue("les questions", 1.6)
        project = _project("podcast", [first, second])
        self.assertEqual(sr._chained(project, first), (False, True))
        moved = _cue("les questions", 3.0)
        project.subtitles = [first, moved]
        sr.active_subtitle_titles(project, 0)  # any lookup refreshes the index
        self.assertEqual(sr._chained(project, first), (False, False))
        self.assertEqual(sr._chained(project, moved), (False, False))


class MonitorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_style_change_drops_the_previous_look(self) -> None:
        from cuvio.ui.video_monitor import FrameCanvas

        cue = _cue("pour le mois novembre")
        project = _project("podcast", [cue])
        canvas = FrameCanvas()
        canvas.set_context(project, None, 0)
        canvas._subtitle_last_image["x"] = ("old",)
        canvas.set_context(project, None, 100_000)  # same style: kept
        self.assertIn("x", canvas._subtitle_last_image)
        for key, value in subtitle_style_definition("bubble").track_values().items():
            setattr(project.subtitle_track, key, value)
        project.subtitle_track.clamp()
        canvas.set_context(project, None, 100_000)
        self.assertNotIn("x", canvas._subtitle_last_image)


if __name__ == "__main__":
    unittest.main()
