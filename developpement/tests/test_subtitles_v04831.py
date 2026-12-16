"""V0.4.8.3.1 — mots par sous-titre, GPU, lecture fluide avec sous-titres."""
from __future__ import annotations

import os
import sys
import time
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from cuvio.core.models import Project, SubtitleCue, SubtitleTrackSettings
from cuvio.services import transcription_service as ts

WORDS = (
    "Salut tout le monde, aujourd'hui on va voir comment monter une vidéo "
    "rapidement. C'est parti pour le tutoriel complet !"
).split()


def _segments():
    words = [
        SimpleNamespace(word=" " + text, start=index * 0.3, end=index * 0.3 + 0.25,
                        probability=0.9)
        for index, text in enumerate(WORDS)
    ]
    return [SimpleNamespace(start=0.0, end=words[-1].end, text=" ".join(WORDS), words=words)]


def _count(cue: SubtitleCue) -> int:
    return sum(1 for w in cue.words if any(ch.isalnum() for ch in w.text))


class WordsPerCaptionTests(unittest.TestCase):
    def test_max_words_is_respected_and_auto_keeps_phrases(self) -> None:
        auto = ts.cues_from_whisper_segments(_segments(), duration_us=20_000_000)
        for limit in (1, 2, 3, 5):
            with self.subTest(limit=limit):
                cues = ts.cues_from_whisper_segments(
                    _segments(), duration_us=20_000_000, max_words=limit
                )
                self.assertTrue(all(1 <= _count(cue) <= limit for cue in cues))
                self.assertEqual(sum(_count(cue) for cue in cues), len(WORDS) - 1)  # « ! » is not a word
                self.assertGreater(len(cues), len(auto))
                # Word timings follow each caption.
                for cue in cues:
                    # V0.4.9.7: a very short caption may start up to
                    # 200 ms before its first word, inside the silence.
                    self.assertLessEqual(cue.start_us, cue.words[0].start_us)
                    self.assertLessEqual(cue.words[0].start_us - cue.start_us, 200_000)
                    self.assertTrue(cue.words_match_text())

    def test_one_line_never_wraps(self) -> None:
        cues = ts.cues_from_whisper_segments(
            _segments(), duration_us=20_000_000, max_lines=1
        )
        self.assertTrue(all("\n" not in cue.text for cue in cues))
        self.assertTrue(all(len(cue.text) <= 54 for cue in cues))

    def test_regroup_reuses_word_timings_and_keeps_manual_captions(self) -> None:
        cues = ts.cues_from_whisper_segments(_segments(), duration_us=20_000_000)
        manual = SubtitleCue(start_us=30_000_000, end_us=31_000_000, text="Texte libre")
        regrouped = ts.regroup_subtitle_cues(
            [*cues, manual], duration_us=40_000_000, max_words=2
        )
        self.assertEqual(regrouped[-1].text, "Texte libre")
        timed = regrouped[:-1]
        self.assertTrue(all(_count(cue) <= 2 for cue in timed))
        self.assertEqual(sum(_count(cue) for cue in timed), len(WORDS) - 1)  # « ! » is not a word
        back = ts.regroup_subtitle_cues(regrouped, duration_us=40_000_000)
        self.assertEqual([c.text for c in back[:-1]], [c.text for c in cues])

    def test_setting_round_trip(self) -> None:
        track = SubtitleTrackSettings(max_words=4, max_lines=1)
        again = SubtitleTrackSettings.from_dict(track.to_dict())
        self.assertEqual((again.max_words, again.max_lines), (4, 1))
        self.assertEqual(SubtitleTrackSettings.from_dict({}).max_words, 0)
        self.assertEqual(SubtitleTrackSettings(max_words=99).max_words, 12)


class RegroupControllerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_regroup_is_one_undo_step(self) -> None:
        from cuvio.controllers.app_controller import AppController

        playback = mock.MagicMock()
        playback.timeline_position_us = 0
        controller = AppController(playback)
        cues = ts.cues_from_whisper_segments(_segments(), duration_us=20_000_000)
        controller.set_subtitles(cues)
        original = [cue.text for cue in controller.project.subtitles]
        self.assertTrue(controller.regroup_subtitles(3, 1))
        self.assertEqual(controller.project.subtitle_track.max_words, 3)
        self.assertTrue(all(_count(c) <= 3 for c in controller.project.subtitles))
        controller.undo()
        self.assertEqual([c.text for c in controller.project.subtitles], original)
        self.assertEqual(controller.project.subtitle_track.max_words, 0)

    def test_window_combo_requests_regroup(self) -> None:
        from cuvio.ui.subtitle_window import SubtitleWindow

        window = SubtitleWindow()
        window.set_project(Project())
        received = []
        window.regroupRequested.connect(lambda w, l: received.append((w, l)))
        window.words_combo.setCurrentIndex(window.words_combo.findData(4))
        self.assertEqual(received[-1], (4, 2))
        project = Project()
        project.subtitle_track.max_words = 6
        window.set_project(project)
        self.assertEqual(window.words_combo.currentData(), 6)
        self.assertEqual(len(received), 1)  # loading a project emits nothing


class GpuRuntimeTests(unittest.TestCase):
    def test_gpu_needs_cuda_libraries(self) -> None:
        fake = SimpleNamespace(get_cuda_device_count=lambda: 1)
        with mock.patch.dict(sys.modules, {"ctranslate2": fake}), \
                mock.patch.object(ts, "_CUDA_DISABLED", False):
            with mock.patch.object(ts, "prepare_cuda_runtime",
                                   return_value={"ready": False, "libraries": {}}):
                self.assertEqual(ts.transcription_device(), ("cpu", "int8"))
            with mock.patch.object(ts, "prepare_cuda_runtime",
                                   return_value={"ready": True, "libraries": {}}):
                self.assertEqual(ts.transcription_device(), ("cuda", "float16"))

    def test_gpu_libraries_live_outside_the_version_folder(self) -> None:
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": "/x/AppData/Local"}):
            self.assertEqual(
                ts.gpu_library_directory().as_posix(),
                "/x/AppData/Local/Cuvio/Runtime/GpuCuda12",
            )
            self.assertEqual(
                ts.default_model_directory().as_posix(),
                "/x/AppData/Local/Cuvio/models/whisper",
            )


class MonitorNeverRendersCaptionsDuringPlayback(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_playback_paint_does_not_render_and_worker_prepares(self) -> None:
        from cuvio.engines.subtitle_render import active_subtitle_titles
        from cuvio.services.title_texture_cache import shared_title_texture_cache
        from cuvio.ui.video_monitor import FrameCanvas

        project = Project()
        project.settings.width, project.settings.height = 640, 360
        project.subtitle_track.burn_in = True
        stamp = str(time.time_ns())
        project.subtitles = [
            SubtitleCue(start_us=i * 1_000_000, end_us=(i + 1) * 1_000_000,
                        text=f"Phrase {i} {stamp}")
            for i in range(8)
        ]
        canvas = FrameCanvas()
        canvas._project = project
        canvas._playing = True
        canvas._position_us = 5_500_000
        layer = active_subtitle_titles(project, 5_500_000)[0]
        cache = shared_title_texture_cache()
        real_descriptor = cache.descriptor
        ui_thread_calls = []

        def spy(title, settings):
            import threading

            if threading.current_thread() is threading.main_thread():
                ui_thread_calls.append(title.id)
            return real_descriptor(title, settings)

        with mock.patch.object(cache, "descriptor", side_effect=spy):
            self.assertIsNone(canvas._title_image(layer))
            deadline = time.monotonic() + 30
            entry = None
            while entry is None and time.monotonic() < deadline:
                time.sleep(0.05)
                entry = canvas._title_image(layer)
            self.assertIsNotNone(entry)
            # The full pass renders every other cue to the disk cache.
            canvas._refresh_full_subtitle_warmup()
            canvas._subtitle_async_signature = ()
            canvas._queue_subtitle_texture_warmup()
            while time.monotonic() < deadline and not all(
                cache.peek(t, project.settings) is not None
                for t in canvas._subtitle_full_layers
            ):
                time.sleep(0.05)
        self.assertEqual(ui_thread_calls, [])
        self.assertTrue(all(
            cache.peek(t, project.settings) is not None
            for t in canvas._subtitle_full_layers
        ))


if __name__ == "__main__":
    unittest.main()
