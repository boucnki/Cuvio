"""V0.4.9.9 — options for every style, colour menu, no missing captions."""
from __future__ import annotations

import os
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from cuvio.core.models import Project, SubtitleCue, SubtitleWord
from cuvio.core.subtitle_styles import subtitle_style_definition
from cuvio.engines import subtitle_render as sr


def _cue(text="pour le mois *novembre*", start=0.5, step=0.3, timed=True) -> SubtitleCue:
    words = text.split()
    return SubtitleCue(
        int(start * 1e6), int((start + step * len(words)) * 1e6), text,
        words=[SubtitleWord(w.strip("*"), int((start + i * step) * 1e6),
                            int((start + (i + 1) * step) * 1e6)) for i, w in enumerate(words)]
        if timed else [],
    )


def _project(style_id: str, parameters=None, cues=None) -> Project:
    project = Project()
    project.settings.width, project.settings.height = 1080, 1920
    project.settings.fps_numerator = 30
    for key, value in subtitle_style_definition(style_id).track_values().items():
        setattr(project.subtitle_track, key, value)
    project.subtitle_track.burn_in = True
    project.subtitle_track.style_parameters.update(parameters or {})
    project.subtitle_track.clamp()
    project.subtitles = list(cues or [_cue()])
    return project


def _keyword_words(project):
    states = sr.subtitle_word_states(project, project.subtitles[0])
    return [state["words"][3] for _a, _b, state in states]


class OptionsEverywhereTests(unittest.TestCase):
    def test_sweep_works_on_every_style(self) -> None:
        for style_id in ("stack", "bubble", "hormozi", "minimal", "clean", "karaoke"):
            project = _project(style_id, {"keyword_sweep_ms": 350})
            words = _keyword_words(project)
            with self.subTest(style=style_id):
                self.assertEqual(words[-1][5], "accent")
                self.assertEqual(words[-1][6], 1.0)
                self.assertIn("accent", {w[5] for w in words})

    def test_sweep_without_word_timings_shows_the_colour(self) -> None:
        project = _project("stack", {"keyword_sweep_ms": 350}, [_cue(timed=False)])
        state = sr.subtitle_word_states(project, project.subtitles[0])[0][2]
        self.assertEqual(state["words"][3][5:7], ["accent", 1.0])

    def test_ghost_works_on_every_style(self) -> None:
        for style_id in ("stack", "bubble", "highlighter", "clean"):
            project = _project(style_id, {"keyword_ghost": True})
            with self.subTest(style=style_id):
                self.assertEqual(_keyword_words(project)[-1][:2], ["pending", "pending"])

    def test_fade_on_a_whole_sentence_style_fades_the_words_in(self) -> None:
        project = _project("minimal", {"word_fade_ms": 150})
        words = _keyword_words(project)
        self.assertEqual(words[0][3], 0.0)
        self.assertEqual(words[-1][3], 1.0)

    def test_title_case_wins_over_uppercase_styles(self) -> None:
        project = _project("stack", {"title_case": True})
        layer = sr.subtitle_title_layer(project, project.subtitles[0])
        self.assertEqual(layer.style.text_case, "normal")
        self.assertIn("Pour", layer.text)

    def test_grow_is_drawn_by_default(self) -> None:
        project = _project("stack", {"keyword_grow_ms": 160, "keyword_scale": 1.6})
        states = sr.subtitle_word_states(project, project.subtitles[0])
        spoken = [s for b, _e, s in states if b >= 1_400_000]
        self.assertEqual(len({repr(s["attrs"]) for s in spoken}), 1)


class ColourMenuTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def _gallery(self, style_id):
        from cuvio.ui.subtitle_style_gallery import SubtitleStyleGallery

        project = _project(style_id)
        gallery = SubtitleStyleGallery()
        gallery.set_project(project)
        emitted = []
        gallery.trackChangeRequested.connect(emitted.append)
        return gallery, emitted

    def test_bubble_word_colours_can_be_changed(self) -> None:
        gallery, emitted = self._gallery("bubble")
        labels = [label for label, _t, _k in gallery._color_roles()]
        self.assertIn("Couleur du mot 1", labels)
        self.assertIn("Couleur du mot 5", labels)
        self.assertTrue(gallery.color_button.isEnabled())
        gallery._apply_role_color("palette", 2, QColor("#ff0000"))
        palette = emitted[-1]["style_parameters"]["word_palette"]
        self.assertEqual(palette[2], [1.0, 0.0, 0.0, 1.0])
        self.assertEqual(len(palette), 5)

    def test_highlighter_band_colour_can_be_changed(self) -> None:
        gallery, emitted = self._gallery("highlighter")
        roles = gallery._color_roles()
        self.assertIn(("Bande du surligneur", "param", "marker_rgba"), roles)
        gallery._apply_role_color("param", "marker_rgba", QColor("#00ff00"))
        self.assertEqual(emitted[-1]["style_parameters"]["marker_rgba"], [0.0, 1.0, 0.0, 1.0])
        gallery._fill_color_menu()
        self.assertGreaterEqual(len(gallery.color_menu.actions()), 3)

    def test_text_colour_goes_to_the_style(self) -> None:
        gallery, emitted = self._gallery("stack")
        gallery._apply_role_color("style", "fill_rgba", QColor("#0000ff"))
        self.assertEqual(emitted[-1], {"style": {"fill_rgba": [0.0, 0.0, 1.0, 1.0]}})

    def test_grow_with_a_100_percent_keyword_gives_it_a_size(self) -> None:
        gallery, emitted = self._gallery("stack")
        gallery.grow_checkbox.setChecked(True)
        params = emitted[-1]["style_parameters"]
        self.assertEqual(params["keyword_grow_ms"], 160)
        self.assertEqual(params["keyword_scale"], 1.4)


class MonitorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_a_new_caption_is_shown_from_disk_when_not_prepared(self) -> None:
        from cuvio.services import title_texture_cache as ttc
        from cuvio.ui.video_monitor import FrameCanvas

        cache = ttc.TitleTextureCache(
            tempfile.mkdtemp(), ttc.SoftEffectsTitleRenderer(ttc.QtTitleTextureRenderer())
        )
        project = _project("bubble")
        canvas = FrameCanvas()
        canvas._project = project
        canvas._image = QImage(270, 480, QImage.Format.Format_RGB32)
        view = canvas._subtitle_project()      # V0.13.5 : toile de l'aperçu
        layer = sr.subtitle_cue_layers(view, project.subtitles[0])[-1]
        cache.descriptor(layer, view.settings)   # on disk, not decoded
        canvas._playing = True
        with mock.patch("cuvio.ui.video_monitor.shared_title_texture_cache", return_value=cache), \
                mock.patch.object(canvas, "_queue_subtitle_texture_warmup"):
            entry = canvas._title_image(layer)
        self.assertIsNotNone(entry)


if __name__ == "__main__":
    unittest.main()
