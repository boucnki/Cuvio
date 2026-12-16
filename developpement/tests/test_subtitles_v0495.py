"""V0.4.9.5 — style Podcast : budget d'images, mots grisés + mot clé."""
from __future__ import annotations

import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from cuvio.core.models import Project, SubtitleCue, SubtitleWord
from cuvio.core.subtitle_styles import subtitle_style_definition
from cuvio.engines import subtitle_render as sr

WORDS = ["Pour", "le", "mois", "de", "novembre."]


def _project(style_id: str = "podcast", width: int = 1080, height: int = 1920) -> Project:
    project = Project()
    project.settings.width, project.settings.height = width, height
    project.settings.fps_numerator = 30
    for key, value in subtitle_style_definition(style_id).track_values().items():
        setattr(project.subtitle_track, key, value)
    project.subtitle_track.burn_in = True
    project.subtitle_track.clamp()
    project.subtitles = [SubtitleCue(
        0, 1_500_000, " ".join(WORDS),
        words=[SubtitleWord(w, i * 240_000, (i + 1) * 240_000) for i, w in enumerate(WORDS)],
    )]
    return project


class PodcastTests(unittest.TestCase):
    def test_podcast_defaults(self) -> None:
        track = _project().subtitle_track
        self.assertEqual(track.style_id, "podcast")
        self.assertEqual(track.word_effect, "pending")
        self.assertEqual(track.position_y_percent, 55.0)
        self.assertEqual(track.max_words, 5)
        self.assertEqual(track.exit_animation, "fade_out")
        self.assertEqual(track.style.alignment, "left")
        self.assertTrue(sr.layout_parameters(track)["active"])

    def test_image_budget_stays_small(self) -> None:
        project = _project()
        layers = sr.subtitle_cue_layers(project, project.subtitles[0])
        self.assertLessEqual(len(layers), 14)

    def test_budget_is_opt_in_so_other_styles_keep_their_ramps(self) -> None:
        params = sr.layout_parameters(_project("emphasis").subtitle_track)
        self.assertEqual((params["fade_steps"], params["grow_steps"]), (4, 4))

    def test_pending_words_combine_with_keyword_sweep(self) -> None:
        project = _project()
        states = sr.subtitle_word_states(project, project.subtitles[0])
        keyword = states[0][2]["keywords"][0]
        sweeping = [
            state["words"][keyword] for _a, _b, state in states
            if state["words"][keyword][5] == "accent"
        ]
        self.assertTrue(sweeping)
        self.assertEqual(states[-1][2]["words"][keyword][6], 1.0)
        self.assertEqual(states[0][2]["words"][keyword][0], "pending")

    def test_ghost_keeps_the_keyword_translucent(self) -> None:
        project = _project()
        project.subtitle_track.style_parameters["keyword_ghost"] = True
        states = sr.subtitle_word_states(project, project.subtitles[0])
        keyword = states[0][2]["keywords"][0]
        last = states[-1][2]["words"]
        self.assertEqual(last[keyword][1], "pending")
        self.assertEqual(last[keyword][2], 0.0)
        self.assertNotEqual(last[0][1:3], ["pending", 0.0])

    def test_unspoken_keyword_does_not_reserve_its_final_width(self) -> None:
        project = _project()
        states = sr.subtitle_word_states(project, project.subtitles[0])
        keyword = states[0][2]["keywords"][0]
        first = states[0][2]["attrs"][keyword]
        self.assertEqual(first[0], 1.0)  # normal size until it is spoken
        self.assertGreater(states[-1][2]["attrs"][keyword][0], 1.5)


class RenderTests(unittest.TestCase):
    def test_every_state_renders(self) -> None:
        from PySide6.QtGui import QImage

        app = QApplication.instance() or QApplication([])
        from cuvio.services.bundled_fonts import ensure_bundled_fonts_registered
        from cuvio.services.title_texture_cache import (
            QtTitleTextureRenderer, SoftEffectsTitleRenderer, TitleTextureCache,
        )

        ensure_bundled_fonts_registered()
        cache = TitleTextureCache(
            tempfile.mkdtemp(), SoftEffectsTitleRenderer(QtTitleTextureRenderer())
        )
        project = _project()
        for layer in sr.subtitle_cue_layers(project, project.subtitles[0]):
            image = QImage(str(cache.descriptor(layer, project.settings).path))
            self.assertFalse(image.isNull())
        self.assertIsNotNone(app)


class ControllerTests(unittest.TestCase):
    def test_applying_podcast_recuts_long_captions_once(self) -> None:
        from unittest import mock
        from cuvio.controllers.app_controller import AppController

        playback = mock.MagicMock()
        playback.timeline_position_us = 0
        controller = AppController(playback)
        words = "Il faut aller voir un interne pour se faire soigner".split()
        controller.project.subtitles = [SubtitleCue(
            0, 3_000_000, " ".join(words),
            words=[SubtitleWord(w, i * 250_000, (i + 1) * 250_000) for i, w in enumerate(words)],
        )]
        controller.set_subtitle_track_settings(subtitle_style_definition("podcast").track_values())
        # V0.13.6 : « Il faut aller | voir un interne | pour se faire soigner »
        # plutôt que « … voir un | interne … » (jamais un article en fin).
        texts = [cue.text for cue in controller.project.subtitles]
        self.assertEqual(texts, ["Il faut aller", "voir un interne", "pour se faire soigner"])
        controller.undo()
        self.assertEqual(len(controller.project.subtitles), 1)

    def test_plain_max_words_edit_does_not_recut(self) -> None:
        from unittest import mock
        from cuvio.controllers.app_controller import AppController

        playback = mock.MagicMock()
        playback.timeline_position_us = 0
        controller = AppController(playback)
        words = "un deux trois quatre cinq six sept huit".split()
        controller.project.subtitles = [SubtitleCue(
            0, 2_000_000, " ".join(words),
            words=[SubtitleWord(w, i * 250_000, (i + 1) * 250_000) for i, w in enumerate(words)],
        )]
        controller.set_subtitle_track_settings({"max_words": 3})
        self.assertEqual(len(controller.project.subtitles), 1)


if __name__ == "__main__":
    unittest.main()
