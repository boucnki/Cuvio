"""V0.4.8.4 — mot à mot : surlignage, karaoké, mot clé, machine à écrire,
regroupement automatique, conversion en titres."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from cuvio.core.models import Project, SubtitleCue, SubtitleWord
from cuvio.core.subtitle_styles import subtitle_style_definition
from cuvio.engines import subtitle_render as sr
from cuvio.services import transcription_service as ts

TOKENS = [
    ("Salut", 0.0, 0.4), ("tout", 0.4, 0.7), ("le", 0.7, 0.85), ("monde,", 0.85, 1.3),
    ("c", 1.4, 1.5), ("'est", 1.5, 1.6), ("parti", 1.6, 2.0), ("!", 2.0, 2.05),
]


def _cue() -> SubtitleCue:
    return SubtitleCue(
        start_us=0, end_us=2_400_000, text="Salut tout le monde,\nc'est parti!",
        words=[SubtitleWord(t, round(a * 1e6), round(b * 1e6)) for t, a, b in TOKENS],
    )


def _project(style_id: str = "karaoke", effect: str | None = None) -> Project:
    project = Project()
    project.settings.width, project.settings.height = 1080, 1920
    for key, value in subtitle_style_definition(style_id).track_values().items():
        setattr(project.subtitle_track, key, value)
    project.subtitle_track.style = subtitle_style_definition(style_id).title_style()
    project.subtitle_track.burn_in = True
    if effect is not None:
        project.subtitle_track.word_effect = effect
    project.subtitle_track.clamp()
    project.subtitles = [_cue()]
    return project


class WordStateTests(unittest.TestCase):
    def test_whisper_tokens_are_glued_to_displayed_words(self) -> None:
        timings = _cue().display_word_timings()
        self.assertEqual(len(timings), 6)  # Salut tout le monde, c'est parti!
        self.assertEqual(timings[4], (1_400_000, 1_600_000))
        self.assertEqual(timings[5], (1_600_000, 2_050_000))

    def test_states_cover_the_whole_caption_for_every_effect(self) -> None:
        for effect in ("highlight", "karaoke", "reveal", "pending", "typewriter", "emphasis"):
            with self.subTest(effect=effect):
                project = _project(effect=effect)
                states = sr.subtitle_word_states(project, project.subtitles[0])
                self.assertTrue(states)
                self.assertEqual(states[0][0], 0)
                self.assertEqual(states[-1][1], 2_400_000)
                for (_a, end, _s), (start, _b, _t) in zip(states, states[1:]):
                    self.assertEqual(end, start)
        project = _project(effect="karaoke")
        states = sr.subtitle_word_states(project, project.subtitles[0])
        self.assertEqual([s[2]["active"] for s in states], list(range(6)))
        self.assertEqual(states[4][0], 1_400_000)

    def test_no_effect_or_rewritten_text_keeps_one_layer(self) -> None:
        project = _project(effect="none")
        self.assertEqual(len(sr.subtitle_cue_layers(project, project.subtitles[0])), 1)
        project = _project(effect="karaoke")
        project.subtitles[0].words = []
        self.assertEqual(len(sr.subtitle_cue_layers(project, project.subtitles[0])), 1)

    def test_layers_and_active_state(self) -> None:
        project = _project(effect="karaoke")
        layers = sr.renderable_subtitle_titles(project)
        self.assertEqual(len(layers), 6)
        self.assertEqual(len({layer.id for layer in layers}), 6)
        self.assertTrue(all(sr.subtitle_cue_id(l.id) == project.subtitles[0].id for l in layers))
        active = sr.active_subtitle_titles(project, 1_450_000)
        self.assertEqual(active[0]._subtitle_render["state"], {"active": 4})
        nearby = sr.nearby_subtitle_titles(project, 1_450_000, limit=6)
        self.assertEqual([l.id for l in nearby], [l.id for l in layers[4:]])

    def test_emphasis_marker_and_srt_export(self) -> None:
        from cuvio.services.subtitle_service import serialize_srt

        self.assertEqual(sr.emphasis_index("on *va* tout casser"), 1)
        self.assertEqual(sr.emphasis_index("on va tout casser"), 3)
        self.assertIsNone(sr.emphasis_index("on y va"))
        cue = _cue().edited(text="Salut tout le *monde*,\nc'est parti!")
        self.assertTrue(cue.words_match_text())  # markers keep the timings
        self.assertNotIn("*", serialize_srt([cue]))
        self.assertNotIn("*", sr.subtitle_title_layer(Project(), cue).text)

    def test_corrected_word_keeps_its_timing(self) -> None:
        cue = _cue().edited(text="Salut tout le monde,\nc'est fini!")
        self.assertTrue(cue.words_match_text())
        self.assertEqual(cue.display_word_timings()[5], (1_600_000, 2_050_000))


class WordRenderTests(unittest.TestCase):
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

    def _images(self, project):
        import numpy as np
        from PySide6.QtGui import QImage

        images = []
        for layer in sr.renderable_subtitle_titles(project):
            descriptor = self.cache.descriptor(layer, project.settings)
            image = QImage(str(descriptor.path)).convertToFormat(QImage.Format.Format_ARGB32)
            data = np.frombuffer(image.constBits(), np.uint8).reshape(
                image.height(), image.bytesPerLine()
            )[:, : image.width() * 4].reshape(image.height(), image.width(), 4)
            images.append(data.copy())
        return images

    def test_geometry_finds_every_word(self) -> None:
        from cuvio.services.subtitle_word_render import caption_geometry, probe_clip

        project = _project(effect="karaoke")
        layer = sr.subtitle_title_layer(project, project.subtitles[0])
        probe = self.cache.renderer.render(probe_clip(layer), project.settings)
        geometry = caption_geometry(probe, layer)
        self.assertEqual(len(geometry.words), 6)
        self.assertEqual([w.line for w in geometry.words], [0, 0, 0, 0, 1, 1])
        first_line = [w.ink for w in geometry.words[:4]]
        self.assertTrue(all(a[2] <= b[0] for a, b in zip(first_line, first_line[1:])))

    def test_karaoke_pill_follows_the_spoken_word(self) -> None:
        project = _project(effect="karaoke")
        images = self._images(project)
        self.assertEqual(len({image.shape for image in images}), 1)
        blue = [((img[:, :, 0] > 150) & (img[:, :, 2] < 60) & (img[:, :, 3] > 200)) for img in images]
        centers = [mask.nonzero()[1].mean() for mask in blue[:4]]
        self.assertTrue(all(blue_mask.any() for blue_mask in blue))
        self.assertTrue(all(a < b for a, b in zip(centers, centers[1:])))

    def test_typewriter_and_reveal_grow(self) -> None:
        for effect in ("typewriter", "reveal"):
            with self.subTest(effect=effect):
                images = self._images(_project("typewriter", effect=effect))
                ink = [int((image[:, :, 3] > 40).sum()) for image in images]
                self.assertTrue(all(a <= b for a, b in zip(ink, ink[1:])))
                self.assertLess(ink[0], ink[-1] * 0.3)

    def test_emphasis_and_pending_recolour_words(self) -> None:
        emphasis = self._images(_project("emphasis"))
        yellow = (emphasis[-1][:, :, 2] > 200) & (emphasis[-1][:, :, 0] < 80)
        self.assertTrue(yellow.any())
        pending = self._images(_project("social_pop"))
        self.assertFalse((pending[0] == pending[-1]).all())


class GroupingTests(unittest.TestCase):
    def _segments(self):
        words = [SimpleNamespace(word=t, start=a, end=b, probability=0.9) for t, a, b in [
            ("mais", 3.68, 3.86), ("le", 3.86, 3.96), ("son", 3.96, 4.18), ("n", 4.18, 4.28),
            ("'est", 4.28, 4.32), ("pas", 4.32, 4.46), ("forcément", 4.46, 4.9),
            ("bien", 4.9, 5.22), ("parce", 5.7, 6.02), ("que", 6.02, 6.3), ("ça", 6.3, 7.36),
        ]]
        tail = [SimpleNamespace(word=t, start=a, end=b, probability=0.9) for t, a, b in [
            ("que", 14.92, 15.0), ("j", 15.0, 15.1), ("'ai", 15.1, 15.16), ("dit", 15.16, 15.26),
        ]]
        return [
            SimpleNamespace(start=3.68, end=7.36, text="", words=words),
            SimpleNamespace(start=14.92, end=15.0, text="", words=tail[:1]),
            SimpleNamespace(start=15.0, end=15.26, text="", words=tail[1:]),
        ]

    def test_glued_words_count_once_and_segments_join(self) -> None:
        cues = ts.cues_from_whisper_segments(self._segments(), duration_us=20_000_000, max_words=3)
        texts = [cue.text for cue in cues]
        self.assertIn("que j'ai dit", texts)  # across two Whisper segments
        self.assertTrue(all(len(t.split()) <= 3 for t in texts))
        self.assertTrue(all(a.end_us <= b.start_us for a, b in zip(cues, cues[1:])))
        self.assertFalse(any(t.split()[-1] in {"le", "de"} for t in texts))

    def test_french_decoding_asks_for_punctuation(self) -> None:
        calls = []

        class Model:
            def transcribe(self, _path, **options):
                calls.append(options)
                word = SimpleNamespace(word=" Salut", start=0.0, end=0.4, probability=0.9)
                return iter([SimpleNamespace(start=0, end=0.5, text="Salut", words=[word])]), \
                    SimpleNamespace(language="fr", language_probability=1)

        class Export:
            def render_audio_mix(self, project, path, **_kwargs):
                Path(path).write_bytes(b"RIFF")

            def cancel(self):
                pass

        service = ts.TranscriptionService(
            model_directory=Path(tempfile.mkdtemp()), export_engine=Export(),
            model_factory=lambda *a, **k: Model(),
        )
        project = Project()
        service.transcribe_project(project, language="fr")
        self.assertIn("hotwords", calls[-1])
        service.transcribe_project(project, language=None)
        # V0.13.0 : détection d'abord (sans indice), puis décodage dans la
        # langue détectée, avec son indice de ponctuation.
        self.assertIsNone(calls[-2]["language"])
        self.assertNotIn("hotwords", calls[-2])
        self.assertEqual(calls[-1]["language"], "fr")
        self.assertIn("hotwords", calls[-1])
        self.assertEqual(service.last_language, "fr")


class ControllerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def _controller(self):
        from cuvio.controllers.app_controller import AppController

        playback = mock.MagicMock()
        playback.timeline_position_us = 0
        controller = AppController(playback)
        controller.set_subtitles([_cue(), SubtitleCue(3_000_000, 4_000_000, "Deuxième")])
        controller.set_subtitle_track_settings({"burn_in": True})
        return controller

    def test_convert_to_titles_is_one_undo_step(self) -> None:
        controller = self._controller()
        titles_before = len(controller.project.timeline.title_clips)
        self.assertEqual(controller.convert_subtitles_to_titles(), 2)
        titles = controller.project.timeline.title_clips
        self.assertEqual(len(titles) - titles_before, 2)
        layer = sr.subtitle_title_layer(controller.project, controller.project.subtitles[0])
        converted = next(t for t in titles if t.text == layer.text)
        self.assertEqual(converted.timeline_start_us, 0)
        self.assertAlmostEqual(converted.position_y, layer.position_y)
        self.assertAlmostEqual(converted.style.font_size_px, layer.style.font_size_px)
        self.assertFalse(controller.project.subtitle_track.burn_in)
        controller.undo()
        self.assertEqual(len(controller.project.timeline.title_clips), titles_before)
        self.assertTrue(controller.project.subtitle_track.burn_in)

    def test_gallery_effect_and_style(self) -> None:
        from cuvio.ui.subtitle_style_gallery import SubtitleStyleGallery

        controller = self._controller()
        gallery = SubtitleStyleGallery()
        gallery.trackChangeRequested.connect(controller.set_subtitle_track_settings)
        gallery.set_project(controller.project)
        gallery._buttons["karaoke"].click()
        self.assertEqual(controller.project.subtitle_track.word_effect, "karaoke")
        self.assertEqual(controller.project.subtitle_track.word_timing_mode, "word")
        gallery.set_project(controller.project)
        gallery.effect_combo.setCurrentIndex(gallery.effect_combo.findData("typewriter"))
        self.assertEqual(controller.project.subtitle_track.word_effect, "typewriter")
        controller.undo()
        self.assertEqual(controller.project.subtitle_track.word_effect, "karaoke")


if __name__ == "__main__":
    unittest.main()


class ExportTrackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    @unittest.skipUnless(__import__("shutil").which("ffmpeg"), "FFmpeg absent")
    def test_word_states_reach_the_burned_track(self) -> None:
        import subprocess

        from cuvio.services.subtitle_track_cache import SubtitleTrackVideoCache
        from cuvio.services.title_texture_cache import (
            QtTitleTextureRenderer, SoftEffectsTitleRenderer, TitleTextureCache,
        )

        project = _project(effect="karaoke")
        project.settings.width, project.settings.height = 360, 640
        project.timeline.clips = []
        with mock.patch.object(type(project.timeline), "duration_us",
                               new_callable=mock.PropertyMock, return_value=2_400_000):
            with tempfile.TemporaryDirectory() as directory:
                textures = TitleTextureCache(
                    directory, SoftEffectsTitleRenderer(QtTitleTextureRenderer())
                )
                track = SubtitleTrackVideoCache(Path(directory) / "tracks")
                output = track.prepare(project, textures, "ffmpeg")
                self.assertTrue(output and output.is_file())
                frames = []
                for seconds in (0.2, 1.0, 1.8):
                    raw = subprocess.run(
                        ["ffmpeg", "-v", "error", "-ss", str(seconds), "-i", str(output),
                         "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgba", "-"],
                        capture_output=True, check=True,
                    ).stdout
                    frames.append(raw)
                self.assertEqual(len(set(frames)), 3)  # pill moved twice
