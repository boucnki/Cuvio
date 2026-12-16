"""V0.4.9.6 — the eleven new subtitle styles, under an image budget."""
from __future__ import annotations

import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from cuvio.core.models import Project, SubtitleCue, SubtitleWord
from cuvio.core.subtitle_styles import SUBTITLE_STYLES, subtitle_style_definition
from cuvio.engines import subtitle_render as sr

NEW_IDS = (
    "hormozi", "bubble", "minimal", "highlighter", "stack", "word_boxes",
    "underline", "neon", "documentary", "gradient_karaoke", "retro_3d",
)
WORDS = ["Pour", "le", "mois", "*novembre*"]


def _project(style_id: str, timed: bool = True, width: int = 1080, height: int = 1920) -> Project:
    project = Project()
    project.settings.width, project.settings.height = width, height
    project.settings.fps_numerator = 30
    for key, value in subtitle_style_definition(style_id).track_values().items():
        setattr(project.subtitle_track, key, value)
    project.subtitle_track.burn_in = True
    project.subtitle_track.clamp()
    words = [
        SubtitleWord(w.strip("*"), i * 300_000, (i + 1) * 300_000)
        for i, w in enumerate(WORDS)
    ] if timed else []
    project.subtitles = [SubtitleCue(0, 1_600_000, " ".join(WORDS), words=words)]
    return project


def _states(style_id: str, timed: bool = True):
    project = _project(style_id, timed)
    return sr.subtitle_word_states(project, project.subtitles[0]) or []


class CatalogueTests(unittest.TestCase):
    def test_29_styles_in_a_stable_order(self) -> None:
        self.assertEqual(tuple(d.style_id for d in SUBTITLE_STYLES[18:]), NEW_IDS)
        self.assertEqual(len(SUBTITLE_STYLES), 29)

    def test_image_budget(self) -> None:
        for style_id in NEW_IDS:
            project = _project(style_id)
            layers = sr.subtitle_cue_layers(project, project.subtitles[0])
            with self.subTest(style=style_id):
                self.assertLessEqual(len(layers), 13)

    def test_original_states_keep_eight_fields(self) -> None:
        for style_id in ("emphasis",):  # Podcast draws its growth since V0.4.9.7
            project = _project(style_id)
            project.subtitle_track.style_parameters["grow_visual"] = False
            for _a, _b, state in sr.subtitle_word_states(project, project.subtitles[0]):
                self.assertTrue(all(len(word) == 8 for word in state["words"]))


class EngineTests(unittest.TestCase):
    def test_hormozi_pops_and_colours_the_keyword(self) -> None:
        states = _states("hormozi")
        scales = {word[8] for _a, _b, s in states for word in s["words"]}
        self.assertIn(1.1, scales)
        self.assertEqual(states[-1][2]["words"][3][0], "accent")
        self.assertTrue(all(len(word) == 13 for word in states[-1][2]["words"]))

    def test_bubble_palette_and_tilt(self) -> None:
        last = _states("bubble")[-1][2]["words"]
        self.assertEqual([word[0] for word in last[:3]], ["palette0", "palette1", "palette2"])
        self.assertEqual((last[0][9], last[1][9]), (3.0, -3.0))
        self.assertIn(0.6, {word[8] for _a, _b, s in _states("bubble") for word in s["words"]})

    def test_boxes_follow_the_spoken_word(self) -> None:
        states = _states("word_boxes")
        self.assertEqual(len(states), 4)
        for position, (_a, _b, state) in enumerate(states):
            active = [word[12] for word in state["words"]]
            self.assertEqual(active.index(1.0), position)
            self.assertTrue(all(word[10] == "boxes" for word in state["words"]))
        project = _project("word_boxes")
        layer = sr.subtitle_cue_layers(project, project.subtitles[0])[0]
        self.assertEqual(layer._subtitle_render["gap_scale"], 2.6)

    def test_marker_and_underline_are_drawn_progressively(self) -> None:
        marker = [s["words"][3] for _a, _b, s in _states("highlighter")]
        self.assertEqual(marker[0][10], "")
        self.assertEqual(marker[-1][10:12], ["marker", 1.0])
        self.assertEqual(marker[-1][5:7], ["marker_text", 1.0])
        underline = _states("underline")
        drawn = [s["words"][0][11] for _a, _b, s in underline if s["words"][0][10]]
        self.assertEqual(drawn, [0.5, 1.0])

    def test_stack_puts_one_word_per_line(self) -> None:
        project = _project("stack")
        layer = sr.subtitle_cue_layers(project, project.subtitles[0])[-1]
        self.assertEqual(layer.text.count("\n"), 3)
        scales = [attr[0] for attr in layer._subtitle_render["attrs"]]
        self.assertEqual(scales[:2], [1.0, 1.4])

    def test_neon_blinks_even_without_word_timings(self) -> None:
        for timed in (True, False):
            levels = {s["words"][0][3] for _a, _b, s in _states("neon", timed)}
            self.assertIn(0.25, levels)
            self.assertIn(0.7, levels)

    def test_gradient_fills_each_word_while_it_is_said(self) -> None:
        states = _states("gradient_karaoke")
        first = [s["words"][0] for _a, _b, s in states]
        self.assertEqual(first[0][:2], ["pending", "pending"])
        self.assertEqual(first[0][5], "gradient")
        self.assertEqual([w[6] for w in first[:3]], [0.333, 0.667, 1.0])
        project = _project("gradient_karaoke")
        layer = sr.subtitle_cue_layers(project, project.subtitles[0])[0]
        self.assertEqual(len(layer._subtitle_render["colors"]["gradient"]), 8)

    def test_documentary_italic_keyword_and_simple_styles(self) -> None:
        self.assertEqual(len(_states("documentary")), 1)
        self.assertEqual(_states("documentary")[0][2]["attrs"][3][2], True)
        self.assertFalse(sr.layout_parameters(_project("minimal"))["active"])


class RenderTests(unittest.TestCase):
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

    def test_every_state_of_every_new_style_renders(self) -> None:
        from PySide6.QtGui import QImage

        for style_id in NEW_IDS:
            for timed in (True, False):
                project = _project(style_id, timed)
                for layer in sr.subtitle_cue_layers(project, project.subtitles[0]):
                    descriptor = self.cache.descriptor(layer, project.settings)
                    image = QImage(str(descriptor.path))
                    with self.subTest(style=style_id, timed=timed):
                        self.assertFalse(image.isNull())
                        self.assertLessEqual(descriptor.height, project.settings.height)

    def test_popped_word_is_drawn_bigger(self) -> None:
        import numpy as np
        from PySide6.QtGui import QImage

        project = _project("hormozi")
        layers = sr.subtitle_cue_layers(project, project.subtitles[0])
        popped, settled = layers[0], layers[1]
        self.assertEqual(popped._subtitle_render["state"][0][8], 1.1)
        self.assertEqual(settled._subtitle_render["state"][0][8], 1.0)

        def ink_width(layer) -> int:
            path = self.cache.descriptor(layer, project.settings).path
            image = QImage(str(path)).convertToFormat(QImage.Format.Format_ARGB32)
            data = np.frombuffer(image.constBits(), np.uint8).reshape(
                image.height(), image.bytesPerLine()
            )[:, : image.width() * 4].reshape(image.height(), image.width(), 4)
            columns = np.nonzero((data[:, :, 3] > 40).any(axis=0))[0]
            return int(columns[-1] - columns[0])

        self.assertGreater(ink_width(popped), ink_width(settled))

    def test_stack_export_band_contains_the_pile(self) -> None:
        from cuvio.services.subtitle_track_cache import SubtitleTrackVideoCache

        project = _project("stack")
        layers = sr.subtitle_cue_layers(project, project.subtitles[0])
        x, y, width, height = SubtitleTrackVideoCache._estimate_band(
            project, layers, self.cache
        )
        self.assertEqual((x, width), (0, project.settings.width))
        top = min(
            round((project.settings.height - self.cache.descriptor(l, project.settings).height) / 2
                  + l.position_y)
            for l in layers
        )
        self.assertLessEqual(y, top)
        self.assertLessEqual(y + height, project.settings.height)

    def test_gallery_thumbnails_and_scroll(self) -> None:
        from cuvio.ui.subtitle_style_gallery import SubtitleStyleGallery, _layout_preview, _thumbnail

        for style_id in NEW_IDS:
            if style_id in {"minimal"}:
                continue
            self.assertIsNotNone(_layout_preview(style_id))
            self.assertFalse(_thumbnail(style_id).isNull())
        # V0.13.4 : dans la fenêtre, la galerie prend la place libre (onglet
        # Style) ; dans l'inspecteur, sa hauteur reste fixe.
        from PySide6.QtWidgets import QSizePolicy

        gallery = SubtitleStyleGallery(columns=9, thumbnail_width=100)
        self.assertEqual(gallery.style_scroll.sizePolicy().verticalPolicy(),
                         QSizePolicy.Policy.Expanding)
        narrow = SubtitleStyleGallery(columns=2, thumbnail_width=112)
        self.assertEqual(narrow.style_scroll.minimumHeight(), narrow.style_scroll.maximumHeight())


if __name__ == "__main__":
    unittest.main()
