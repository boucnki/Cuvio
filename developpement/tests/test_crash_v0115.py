"""Plantage de la V0.11.4 (lecture depuis le rendu, Inverser) — V0.11.5."""

from __future__ import annotations

import os
import threading
import unittest
from pathlib import Path
from unittest import mock

S = 1_000_000


def _app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


class WorkerCrashTests(unittest.TestCase):
    def test_video_worker_never_lets_an_exception_escape(self) -> None:
        _app()
        from cuvio.infrastructure.live_playback_backend import LiveVideoWorker

        session = mock.MagicMock()
        session.start_us = 0
        session.generation = 7
        session.stop_event = threading.Event()
        worker = LiveVideoWorker(mock.MagicMock(), mock.MagicMock(), session, 0, S)
        finished, errors = [], []
        worker.signals.finished.connect(finished.append)
        worker.signals.error.connect(lambda g, m: errors.append(m))
        with mock.patch.object(worker, "_run_with_sources",
                               side_effect=PermissionError("[WinError 32] fichier utilisé")):
            worker.run()  # ne lève rien
        self.assertEqual(finished, [7])
        self.assertIn("WinError 32", errors[0])

    def test_cached_playback_list_file_is_closed_before_ffmpeg(self) -> None:
        """Le descripteur de mkstemp est fermé (Windows refusait la suppression)."""

        import inspect

        from cuvio.infrastructure.live_playback_backend import LiveVideoWorker

        source = inspect.getsource(LiveVideoWorker._run_cached)
        self.assertIn("os.close(handle)", source)
        self.assertNotIn("mkstemp(prefix=\"cuvio-rendu-\", suffix=\".txt\")[1]", source)


class ReverseLoadTests(unittest.TestCase):
    def test_reverse_pauses_render_cache_and_mutes_reversed_sound(self) -> None:
        _app()
        from cuvio.controllers.app_controller import AppController
        from cuvio.core.models import TimelineClip
        from cuvio.core.models.media import MediaAsset

        playback = mock.MagicMock()
        playback.timeline_position_us = 0
        controller = AppController(playback)
        media = MediaAsset.from_dict({
            "id": "m", "source_path": "/tmp/v.mp4", "filename": "v.mp4",
            "duration_us": 20 * S, "width": 1920, "height": 1080,
            "fps_numerator": 25, "fps_denominator": 1, "has_video": True, "has_audio": True,
        })
        controller.project.media["m"] = media
        controller.project.timeline.clips.append(TimelineClip(
            id="c", media_id="m", timeline_start_us=0, source_in_us=2 * S,
            source_out_us=5 * S))
        controller._attach_project()  # noqa: SLF001

        captured = {}

        def fake_job(media, start, end, on_done):
            captured["done"] = on_done

        reversed_media = MediaAsset.from_dict({
            "id": "r", "source_path": "/tmp/r.mp4", "filename": "r.mp4",
            "duration_us": 4 * S, "width": 1920, "height": 1080,
            "fps_numerator": 25, "fps_denominator": 1, "has_video": True, "has_audio": True,
        })
        with mock.patch.object(controller, "_reverse_job", fake_job), \
                mock.patch.object(controller, "_import_reversed", return_value=reversed_media):
            controller.project.media["r"] = reversed_media
            self.assertTrue(controller.reverse_clips(["c"]))
            captured["done"]("/tmp/r.mp4", "")
        clip = controller.project.timeline.clips[0]
        self.assertEqual(clip.media_id, "r")
        self.assertTrue(clip.muted)

    def test_engine_background_busy_blocks_render_cache(self) -> None:
        _app()
        from cuvio.infrastructure.live_playback_backend import LivePlaybackEngine

        engine = LivePlaybackEngine()
        engine.set_background_busy(True)
        self.assertTrue(engine._background_busy)  # noqa: SLF001
        self.assertFalse(engine._render_timer.isActive())  # noqa: SLF001
        engine.set_background_busy(False)
        self.assertFalse(engine._background_busy)  # noqa: SLF001
        engine.shutdown()

    def test_4k_reverse_runs_one_chunk_at_a_time(self) -> None:
        import inspect

        from cuvio.services import reverse_service

        source = inspect.getsource(reverse_service.render_reversed)
        self.assertIn("workers = 1 if media.width * media.height >= 3840 * 2160 else 2", source)
        self.assertIn("BELOW_NORMAL", source)


if __name__ == "__main__":
    unittest.main()
