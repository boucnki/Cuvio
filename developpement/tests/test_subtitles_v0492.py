"""V0.4.9.2 — corrections après le diagnostic du 5/10."""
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
from cuvio.services import transcription_service as ts


def _controller(duration_us: int = 10_000_000):
    from cuvio.controllers.app_controller import AppController

    playback = mock.MagicMock()
    playback.timeline_position_us = 0
    controller = AppController(playback)
    patcher = mock.patch.object(
        type(controller.project.timeline), "duration_us",
        new_callable=mock.PropertyMock, return_value=duration_us,
    )
    patcher.start()
    return controller, patcher


def _cues() -> list[SubtitleCue]:
    return [
        SubtitleCue(start, start + 900_000, f"Phrase {index}",
                    words=[SubtitleWord("Phrase", start, start + 400_000),
                           SubtitleWord(str(index), start + 400_000, start + 900_000)])
        for index, start in enumerate((1_000_000, 6_000_000, 12_000_000, 20_000_000))
    ]


class RepairTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_remove_outside_timeline_is_one_undo_step(self) -> None:
        controller, patcher = _controller(10_000_000)
        self.addCleanup(patcher.stop)
        controller.set_subtitles(_cues())
        self.assertEqual(len(controller.subtitles_outside_timeline()), 2)
        self.assertEqual(controller.remove_subtitles_outside_timeline(), 2)
        self.assertEqual([c.text for c in controller.project.subtitles], ["Phrase 0", "Phrase 1"])
        controller.undo()
        self.assertEqual(len(controller.project.subtitles), 4)
        self.assertEqual(controller.remove_subtitles_outside_timeline(), 2)
        self.assertEqual(controller.remove_subtitles_outside_timeline(), 0)

    def test_shift_moves_words_and_drops_what_falls_before_zero(self) -> None:
        controller, patcher = _controller()
        self.addCleanup(patcher.stop)
        controller.set_subtitles(_cues())
        self.assertTrue(controller.shift_subtitles(-5_500_000))
        cues = controller.project.subtitles
        self.assertEqual(len(cues), 3)  # the first one ended before 0
        self.assertEqual((cues[0].start_us, cues[0].end_us), (500_000, 1_400_000))
        self.assertEqual(cues[0].words[0].start_us, 500_000)
        self.assertTrue(all(c.words_match_text() for c in cues))
        controller.undo()
        self.assertEqual(controller.project.subtitles[0].start_us, 1_000_000)
        self.assertFalse(controller.shift_subtitles(0))

    def test_window_shows_repair_buttons(self) -> None:
        from cuvio.ui.subtitle_window import SubtitleWindow

        controller, patcher = _controller(10_000_000)
        self.addCleanup(patcher.stop)
        controller.set_subtitles(_cues())
        window = SubtitleWindow()
        window.set_project(controller.project)
        self.assertFalse(window.remove_outside_button.isHidden())
        self.assertIn("2", window.remove_outside_button.text())
        self.assertIn("après la fin du montage", window.stale_label.text())
        received = []
        window.shiftRequested.connect(received.append)
        with mock.patch("cuvio.ui.subtitle_window.QInputDialog.getDouble",
                        return_value=(-5.5, True)):
            window.shift_button.click()
        self.assertEqual(received, [-5_500_000])

    def test_regroup_without_timed_captions_only_stores_the_setting(self) -> None:
        controller, patcher = _controller()
        self.addCleanup(patcher.stop)
        with mock.patch("cuvio.controllers.app_controller.diagnostic_log") as log:
            self.assertTrue(controller.regroup_subtitles(4, 2))
        self.assertEqual(controller.project.subtitle_track.max_words, 4)
        self.assertNotIn("subtitles_regrouped", [c.args[0] for c in log.call_args_list])

    def test_transcription_log_says_synced(self) -> None:
        controller, patcher = _controller()
        self.addCleanup(patcher.stop)
        with mock.patch("cuvio.controllers.app_controller.diagnostic_log") as log:
            controller.set_subtitles(_cues(), source_timeline_signature="abc")
        call = next(c for c in log.call_args_list if c.args[0] == "subtitle_project_updated")
        self.assertTrue(call.kwargs["timeline_synced"])


class ExportHintTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_hidden_track_is_explained(self) -> None:
        from cuvio.ui.export_dialog import ExportDialog

        project = Project()
        project.subtitles = _cues()
        project.subtitle_track.burn_in = True
        project.subtitle_track.visible = False
        dialog = ExportDialog(mock.MagicMock(), project, Path(tempfile.gettempdir()) / "x.mp4")
        self.assertFalse(dialog.burn_checkbox.isChecked())
        self.assertIn("piste masquée", dialog.subtitle_hint.text())
        self.assertFalse(dialog.subtitle_hint.isHidden())
        project.subtitle_track.visible = True
        dialog = ExportDialog(mock.MagicMock(), project, Path(tempfile.gettempdir()) / "x.mp4")
        self.assertTrue(dialog.subtitle_hint.isHidden())


class DiagnosticTests(unittest.TestCase):
    def test_displayed_words_and_outside_captions(self) -> None:
        from cuvio.services import diagnostic_service as ds

        source = Path(ds.__file__).read_text(encoding="utf-8")
        self.assertIn("HORS TIMELINE", source)
        self.assertIn("mot(s)", source)


class GpuBatchTests(unittest.TestCase):
    def test_gpu_uses_batches_from_twenty_seconds(self) -> None:
        seen = []

        class Model:
            def transcribe(self, _path, **options):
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
        original = service._decode

        def spy(model, path, options, batched, device):
            seen.append((batched, device))
            return original(model, path, options, False, device)

        project = Project()
        with mock.patch.object(type(project.timeline), "duration_us",
                               new_callable=mock.PropertyMock, return_value=30_000_000), \
                mock.patch.object(service, "_decode", side_effect=spy):
            service.transcribe_project(project, language="fr")
            service._device = "cuda"
            with mock.patch.object(ts.TranscriptionService, "_load_model",
                                   lambda self_: Model()):
                service.transcribe_project(project, language="fr")
        self.assertEqual(seen[0], (False, "cpu"))   # CPU: still from 90 s
        self.assertEqual(seen[1], (True, "cuda"))   # GPU: batches from 20 s
        self.assertEqual(ts.GPU_BATCH_SIZE, 8)


if __name__ == "__main__":
    unittest.main()
