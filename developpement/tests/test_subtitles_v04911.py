"""V0.4.9.11 — editing comforts: own look per caption, find / replace,
« Mes styles », int8_float16 transcription with fallback."""
from __future__ import annotations

import os
import sys
import tempfile
import types
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from cuvio.core.models import Project, SubtitleCue, SubtitleWord
from cuvio.core.subtitle_styles import subtitle_style_definition
from cuvio.engines import subtitle_render as sr

S = 1_000_000


def _cue(text: str, start: float, step: float = 0.25, look=None) -> SubtitleCue:
    words = text.split()
    return SubtitleCue(
        int(start * S), int((start + step * len(words)) * S), text,
        words=[SubtitleWord(w, int((start + i * step) * S), int((start + (i + 1) * step) * S))
               for i, w in enumerate(words)],
        look=dict(look or {}),
    )


def _project(cues) -> Project:
    project = Project()
    project.settings.width, project.settings.height = 1080, 1920
    project.settings.fps_numerator = 30
    for key, value in subtitle_style_definition("clean").track_values().items():
        setattr(project.subtitle_track, key, value)
    project.subtitle_track.burn_in = True
    project.subtitle_track.clamp()
    project.subtitles = list(cues)
    return project


def _bubble_look() -> dict:
    values = subtitle_style_definition("bubble").track_values()
    values.pop("position_y_percent")
    values.pop("max_words")
    return values


class CueLookTests(unittest.TestCase):
    def test_a_caption_can_have_its_own_style_and_position(self) -> None:
        plain = _cue("un deux trois", 1.0)
        special = _cue("quatre cinq six", 3.0, look={**_bubble_look(), "position_y_percent": 20.0})
        project = _project([plain, special])
        a = sr.subtitle_cue_layers(project, plain)
        b = sr.subtitle_cue_layers(project, special)
        self.assertEqual(a[0].style.font_family, project.subtitle_track.style.font_family)
        self.assertEqual(b[0].style.font_family, "Poppins")
        self.assertLess(b[0].position_y, a[0].position_y)       # higher on screen
        self.assertGreater(len(b), 1)                            # Bubble pops word by word
        self.assertEqual(b[0]._subtitle_render["engine"], "layout")
        active = sr.active_subtitle_titles(project, int(3.1 * S))
        self.assertEqual(active[0].style.font_family, "Poppins")

    def test_the_look_survives_save_edit_split_merge_and_follow(self) -> None:
        cue = _cue("quatre cinq six", 3.0, look={"position_y_percent": 30.0})
        again = SubtitleCue.from_dict(cue.to_dict())
        self.assertEqual(again.look, {"position_y_percent": 30.0})
        self.assertEqual(cue.edited(text="quatre six").look, cue.look)
        first, second = cue.split_at(int(3.4 * S))
        self.assertEqual((first.look, second.look), (cue.look, cue.look))
        self.assertEqual(SubtitleCue.merged([first, second]).look, cue.look)
        self.assertEqual(SubtitleCue.from_dict({"text": "x", "look": {"bad": 1}}).look, {})

    def test_export_band_contains_a_caption_moved_up(self) -> None:
        cls_app = QApplication.instance() or QApplication([])
        from cuvio.services.subtitle_track_cache import SubtitleTrackVideoCache
        from cuvio.services.title_texture_cache import (
            QtTitleTextureRenderer, SoftEffectsTitleRenderer, TitleTextureCache,
        )

        cache = TitleTextureCache(tempfile.mkdtemp(), SoftEffectsTitleRenderer(QtTitleTextureRenderer()))
        project = _project([_cue("en bas", 1.0), _cue("en haut", 3.0, look={"position_y_percent": 15.0})])
        layers = sr.renderable_subtitle_titles(project)
        _x, y, _w, height = SubtitleTrackVideoCache._estimate_band(project, layers, cache)
        self.assertLessEqual(y, 0.15 * 1920)
        self.assertGreaterEqual(y + height, 0.8 * 1920)
        self.assertIsNotNone(cls_app)


class WindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls.styles_file = os.path.join(tempfile.mkdtemp(), "mes-styles.json")
        os.environ["CUVIO_USER_STYLES"] = cls.styles_file

    def _window(self, cues):
        from cuvio.ui.subtitle_window import SubtitleWindow

        window = SubtitleWindow()
        window.set_project(_project(cues))
        emitted = []
        window.subtitlesChanged.connect(lambda c, label, _m: emitted.append((c, label)))
        return window, emitted

    def test_style_and_position_of_the_selected_caption(self) -> None:
        window, emitted = self._window([_cue("un deux", 1.0), _cue("trois quatre", 3.0)])
        window.table.selectRow(1)
        combo = window.cue_style_combo
        combo.setCurrentIndex(combo.findData("builtin:bubble"))
        window._cue_style_chosen(0)
        cues, label = emitted[-1]
        self.assertEqual(label, "Style d’un sous-titre")
        self.assertEqual(cues[1].look["style_id"], "bubble")
        self.assertEqual(cues[0].look, {})
        window.cue_position_input.setValue(25)
        self.assertEqual(emitted[-1][0][1].look["position_y_percent"], 25.0)
        window.cue_position_input.setValue(window.cue_position_input.minimum())
        self.assertNotIn("position_y_percent", emitted[-1][0][1].look)
        combo.setCurrentIndex(0)
        window._cue_style_chosen(0)
        self.assertEqual(emitted[-1][0][1].look, {})

    def test_find_and_replace_keeps_word_timings(self) -> None:
        window, emitted = self._window([
            _cue("salut la team", 1.0), _cue("ça va la Team", 3.0), _cue("rien", 6.0),
        ])
        window.find_edit.setText("team")
        window._find_next()
        self.assertEqual(window._selected_rows(), [0])
        self.assertIn("2", window.find_status_label.text())
        window.replace_edit.setText("équipe")
        window._replace_all()
        cues, _label = emitted[-1]
        self.assertEqual([c.text for c in cues], ["salut la équipe", "ça va la équipe", "rien"])
        self.assertTrue(all(c.words_match_text() for c in cues[:2]))
        self.assertEqual(cues[1].words[-1].start_us, int(3.75 * S))

    def test_my_styles_are_saved_applied_and_deleted(self) -> None:
        from cuvio.services import user_styles
        from cuvio.ui.subtitle_style_gallery import SubtitleStyleGallery

        project = _project([_cue("un", 1.0)])
        for key, value in subtitle_style_definition("hormozi").track_values().items():
            setattr(project.subtitle_track, key, value)
        project.subtitle_track.clamp()
        project.subtitle_track.style.fill_rgba = (1.0, 0.0, 0.0, 1.0)
        gallery = SubtitleStyleGallery(columns=9, thumbnail_width=100)
        gallery.set_project(project)
        emitted = []
        gallery.trackChangeRequested.connect(emitted.append)
        with mock.patch("PySide6.QtWidgets.QInputDialog.getText", return_value=("Mon rouge", True)):
            gallery._save_user_style()
        self.assertEqual([s["name"] for s in user_styles.load_user_styles()], ["Mon rouge"])
        combo = gallery.user_style_combo
        combo.setCurrentIndex(combo.findData("Mon rouge"))
        gallery._apply_user_style(0)
        values = emitted[-1]
        self.assertEqual(values["style_id"], "hormozi")
        self.assertEqual(values["style"]["fill_rgba"], [1.0, 0.0, 0.0, 1.0])
        # also offered for one caption in the subtitle window
        window, _e = self._window([_cue("un", 1.0)])
        window.table.selectRow(0)
        self.assertGreaterEqual(window.cue_style_combo.findData("user:Mon rouge"), 0)
        gallery._delete_user_style()
        self.assertEqual(user_styles.load_user_styles(), [])


class Int8Tests(unittest.TestCase):
    def test_int8_float16_then_float16_then_cpu(self) -> None:
        from cuvio.services import transcription_service as ts

        calls = []

        def factory(name, device, compute_type, **_kw):
            calls.append((device, compute_type))
            if compute_type == "int8_float16":
                raise RuntimeError("not supported")
            return object()

        fake = types.ModuleType("faster_whisper")
        fake.WhisperModel = factory
        ts._LOADED_MODEL.clear()
        with mock.patch.dict(sys.modules, {"faster_whisper": fake}), \
                mock.patch.object(ts, "transcription_device", return_value=("cuda", "int8_float16")), \
                mock.patch.object(ts, "prepare_cuda_runtime", return_value={}), \
                mock.patch.object(ts, "model_is_downloaded", return_value=True):
            service = ts.TranscriptionService(model_directory=__import__("pathlib").Path(tempfile.mkdtemp()))
            service._load_model()
        ts._LOADED_MODEL.clear()
        self.assertEqual(calls, [("cuda", "int8_float16"), ("cuda", "float16")])
        self.assertEqual(service._device, "cuda")

    def test_fp16_can_be_forced(self) -> None:
        from cuvio.services import transcription_service as ts

        with mock.patch.dict(os.environ, {"CUVIO_TRANSCRIPTION_FP16": "1"}):
            self.assertEqual(ts._gpu_compute_type(), "float16")


if __name__ == "__main__":
    unittest.main()
