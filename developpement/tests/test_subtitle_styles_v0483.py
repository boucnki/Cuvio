"""V0.4.8.3 — 17 styles de sous-titres + transcription rapide."""
from __future__ import annotations

import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from cuvio.core.models import SUBTITLE_STYLE_IDS, Project, SubtitleCue
from cuvio.core.subtitle_styles import SUBTITLE_STYLES, subtitle_style_definition
from cuvio.engines.subtitle_render import subtitle_title_layer
from cuvio.services import transcription_service as ts
from cuvio.services.bundled_fonts import (
    BUNDLED_FONTS,
    bundled_font_directory,
    bundled_fonts_complete,
    is_bundled_font,
)


class StyleCatalogueTests(unittest.TestCase):
    def test_seventeen_styles_in_project_order(self) -> None:
        self.assertEqual(tuple(d.style_id for d in SUBTITLE_STYLES), SUBTITLE_STYLE_IDS)
        self.assertEqual(len({d.label for d in SUBTITLE_STYLES}), 29)

    def test_every_style_font_is_bundled_with_its_files(self) -> None:
        self.assertTrue(bundled_fonts_complete())
        families = {font.family: font for font in BUNDLED_FONTS}
        for definition in SUBTITLE_STYLES:
            family = definition.title_style().font_family
            with self.subTest(style=definition.style_id):
                self.assertTrue(is_bundled_font(family), family)
                for filename in families[family].files:
                    self.assertTrue((bundled_font_directory() / filename).is_file())

    def test_unknown_style_falls_back_to_clean(self) -> None:
        self.assertEqual(subtitle_style_definition("nope").style_id, "clean")


class StyleRenderingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        from cuvio.services.bundled_fonts import ensure_bundled_fonts_registered

        ensure_bundled_fonts_registered()

    def test_every_style_renders_visible_text(self) -> None:
        from cuvio.services.title_texture_cache import QtTitleTextureRenderer

        renderer = QtTitleTextureRenderer()
        for definition in SUBTITLE_STYLES:
            project = Project()
            project.subtitle_track.style = definition.title_style()
            project.subtitle_track.style_id = definition.style_id
            layer = subtitle_title_layer(project, SubtitleCue(0, 1_000_000, "Test"))
            texture = renderer.render(layer, project.settings)
            with self.subTest(style=definition.style_id):
                self.assertTrue(any(texture.bgra_premultiplied[3::4]))

    def test_every_pixel_measure_follows_the_resolution(self) -> None:
        definition = subtitle_style_definition("comic")
        sizes = {}
        for width, height in ((640, 360), (1920, 1080), (3840, 2160)):
            project = Project()
            project.settings.width, project.settings.height = width, height
            project.subtitle_track.style = definition.title_style()
            layer = subtitle_title_layer(project, SubtitleCue(0, 1_000_000, "x"))
            sizes[height] = (layer.style.font_size_px, layer.style.outline_width_px)
        self.assertAlmostEqual(sizes[1080][1], 8.0)
        for height in (360, 2160):
            ratio = height / 1080
            self.assertAlmostEqual(sizes[height][0], sizes[1080][0] * ratio, places=3)
            self.assertAlmostEqual(sizes[height][1], sizes[1080][1] * ratio, places=3)

    def test_choosing_a_style_is_one_undo_step_and_shows_subtitles(self) -> None:
        from cuvio.controllers.app_controller import AppController
        from cuvio.ui.subtitle_style_gallery import SubtitleStyleGallery

        playback = mock.MagicMock()
        playback.timeline_position_us = 0
        controller = AppController(playback)
        gallery = SubtitleStyleGallery()
        gallery.trackChangeRequested.connect(controller.set_subtitle_track_settings)
        gallery.set_project(controller.project)
        gallery._buttons["block"].click()
        track = controller.project.subtitle_track
        self.assertEqual(track.style_id, "block")
        self.assertTrue(track.burn_in)
        self.assertEqual(track.style.font_family, "Heebo")
        gallery.set_project(controller.project)
        gallery.size_input.setValue(150)
        self.assertAlmostEqual(controller.project.subtitle_track.style.font_size_px, 87.0)
        controller.undo()
        controller.undo()
        self.assertEqual(controller.project.subtitle_track.style_id, "clean")
        self.assertFalse(controller.project.subtitle_track.burn_in)


class _FakeExport:
    def render_audio_mix(self, project, path, **_kwargs):
        Path(path).write_bytes(b"RIFF")

    def cancel(self):
        pass


class _FakeModel:
    def __init__(self, device: str, calls: list) -> None:
        self.device = device
        self.calls = calls

    def transcribe(self, _path, **options):
        self.calls.append((self.device, options))
        if self.device == "cuda":
            def failing():
                raise RuntimeError("Library cublas64_12.dll is not found")
                yield  # pragma: no cover

            return failing(), SimpleNamespace(language="fr", language_probability=1)
        word = SimpleNamespace(word=" Salut", start=0.0, end=0.4, probability=0.9)
        segment = SimpleNamespace(start=0.0, end=0.5, text="Salut", words=[word])
        return iter([segment]), SimpleNamespace(language="fr", language_probability=1)


class FastTranscriptionTests(unittest.TestCase):
    def _service(self, calls, loads):
        def factory(model_size, **kwargs):
            loads.append((model_size, kwargs["device"], kwargs["compute_type"]))
            return _FakeModel(kwargs["device"], calls)

        return ts.TranscriptionService(
            model_directory=Path(tempfile.mkdtemp()),
            export_engine=_FakeExport(),
            model_factory=factory,
        )

    def _project(self) -> Project:
        project = Project()
        project.timeline.clips = []
        return project

    def test_default_profile_is_turbo_with_light_search(self) -> None:
        calls, loads = [], []
        service = self._service(calls, loads)
        cues = service.transcribe_project(self._project(), language="fr")
        self.assertEqual(loads[0][0], "large-v3-turbo")
        options = calls[0][1]
        self.assertEqual(options["beam_size"], 5)
        self.assertFalse(options["condition_on_previous_text"])
        self.assertTrue(options["word_timestamps"])
        self.assertEqual(cues[0].text, "Salut")
        service.set_profile("precise")
        service.transcribe_project(self._project(), language="fr")
        self.assertEqual(loads[-1][0], "large-v3")

    def test_model_is_loaded_once_per_session(self) -> None:
        calls, loads = [], []
        service = self._service(calls, loads)
        service.transcribe_project(self._project(), language="fr")
        service.transcribe_project(self._project(), language="fr")
        self.assertEqual(len(loads), 1)

    def test_broken_gpu_falls_back_to_cpu_during_decoding(self) -> None:
        calls, loads = [], []
        service = self._service(calls, loads)
        with mock.patch.object(ts, "_CUDA_DISABLED", False), mock.patch.object(
            service, "_model_factory", service._model_factory
        ):
            original = ts.TranscriptionService._load_model

            def load(self_):
                model = original(self_)
                if not getattr(self_, "_forced", False):
                    self_._forced = True
                    self_._model = _FakeModel("cuda", calls)
                    self_._device = "cuda"
                    return self_._model
                return model

            with mock.patch.object(ts.TranscriptionService, "_load_model", load):
                cues = service.transcribe_project(self._project(), language="fr")
            self.assertEqual([device for device, _ in calls], ["cuda", "cpu"])
            self.assertEqual(cues[0].text, "Salut")
            self.assertEqual(ts.transcription_device(), ("cpu", "int8"))
        ts._CUDA_DISABLED = False


if __name__ == "__main__":
    unittest.main()
