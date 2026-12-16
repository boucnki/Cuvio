"""V0.6.1 — export queue, several formats at once, image of the playhead."""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication

from cuvio.core.models import MediaAsset, Project, TimelineClip
from cuvio.engines import export_presets as ep

APP = QApplication.instance() or QApplication([])
CPU = {name: name for name in ("libx264", "libx265", "prores_ks", "dnxhd", "gif",
                               "libmp3lame", "aac", "pcm_s16le")}
CPU.update(h264_hw=None, hevc_hw=None)


def project(source="/nonexistent.mp4", width=320, height=180, seconds=3) -> Project:
    p = Project()
    p.settings.width, p.settings.height = width, height
    p.settings.fps_numerator, p.settings.fps_denominator = 30, 1
    p.media = {"m": MediaAsset(
        id="m", source_path=str(source), filename="src.mp4",
        duration_us=seconds * 1_000_000, width=width, height=height,
        fps_numerator=30, fps_denominator=1, video_codec="h264", has_audio=True)}
    p.timeline.clips = [TimelineClip(id="c", media_id="m", timeline_start_us=0,
                                     source_in_us=0, source_out_us=seconds * 1_000_000,
                                     track=0)]
    return p


class NamesAndFrameTests(unittest.TestCase):
    def test_extra_names_never_collide(self):
        main = Path("/x/Film.mp4")
        taken = {str(main).lower()}
        first = ep.extra_output_path(main, "vertical", "mp4", taken)
        self.assertEqual(first.name, "Film - 9x16.mp4")
        taken.add(str(first).lower())
        self.assertEqual(ep.extra_output_path(main, "vertical", "mp4", taken).name,
                         "Film - 9x16 (2).mp4")
        self.assertEqual(ep.extra_output_path(main, "mp3", "mp3", taken).name,
                         "Film - Audio.mp3")

    def test_frame_settings(self):
        p = project()
        settings = ep.frame_export_settings(p, 2_999_000, "jpg")
        self.assertEqual((settings.video_codec, settings.container, settings.video_encoder),
                         ("image", "jpg", "mjpeg"))
        self.assertTrue(settings.video_only)
        self.assertLessEqual(settings.range_end_us, p.timeline.duration_us)
        self.assertGreaterEqual(settings.range_end_us - settings.range_start_us, 100_000)
        self.assertIn("-frames:v", ep.video_encoder_arguments(settings))
        png = ep.frame_export_settings(p, 0)
        self.assertEqual((png.range_start_us, png.video_encoder), (0, "png"))


class DialogJobsTests(unittest.TestCase):
    def test_main_and_extra_formats(self):
        from cuvio.ui.export_dialog import ExportDialog
        from unittest import mock

        with tempfile.TemporaryDirectory() as directory:
            dialog = ExportDialog(mock.MagicMock(), project(), Path(directory) / "Film.mp4")
            dialog._encoders = CPU
            dialog.extra_actions["vertical"].setChecked(True)
            dialog.extra_actions["mp3"].setChecked(True)
            dialog.extra_actions["project"].setChecked(True)  # same as main: ignored
            self.assertEqual(dialog.extra_presets(), ["vertical", "mp3"])
            jobs = dialog.build_jobs()
            self.assertEqual([Path(job.output).name for job in jobs],
                             ["Film.mp4", "Film - 9x16.mp4", "Film - Audio.mp3"])
            self.assertEqual(jobs[1].settings.final_height, 1920)
            self.assertEqual(jobs[2].settings.video_codec, "none")
            self.assertIn("(2)", dialog.extras_button.text())


def _wait_idle(queue, timeout_ms=120_000) -> list:
    loop = QEventLoop()
    result: list = []
    queue.queueIdle.connect(lambda ids: (result.extend(ids), loop.quit()))
    QTimer.singleShot(timeout_ms, loop.quit)
    loop.exec()
    return result


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg requis")
class QueueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = Path(tempfile.mkdtemp(prefix="cutdeck_v061_"))
        cls.source = cls.directory / "src.mp4"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
             "testsrc2=s=320x180:r=30:d=3", "-f", "lavfi", "-i", "sine=f=440:d=3",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
             str(cls.source)], check=True)

    def _queue(self):
        from cuvio.engines.export_engine import ExportEngine
        from cuvio.services.export_queue import ExportQueue

        return ExportQueue(ExportEngine)

    def test_jobs_run_one_after_the_other_on_a_frozen_copy(self):
        from cuvio.services.export_queue import DONE, ExportJob

        queue = self._queue()
        p = project(self.source)
        outputs = []
        for key, name in (("project", "a.mp4"), ("vertical", "b.mp4"), ("mp3", "c.mp3")):
            settings = ep.build_export_settings(p, ep.ExportChoice(preset=key), CPU)
            output = self.directory / name
            outputs.append(output)
            queue.add(ExportJob(label=key, output=output, settings=settings, project=p))
        frame = ep.frame_export_settings(p, 1_000_000)
        queue.add(ExportJob(label="image", output=self.directory / "d.png",
                            settings=frame, project=p))
        # Editing after the jobs were added does not change them.
        p.timeline.clips.clear()
        self.assertEqual(queue.running.label, "project")
        finished = _wait_idle(queue)
        self.assertEqual(len(finished), 4)
        self.assertTrue(all(job.status == DONE for job in queue.jobs), [j.error for j in queue.jobs])
        for output in outputs + [self.directory / "d.png"]:
            self.assertTrue(output.is_file() and output.stat().st_size > 1000, output)
        queue.clear_finished()
        self.assertEqual(queue.jobs, [])

    def test_cancel_waiting_and_running(self):
        from cuvio.services.export_queue import CANCELLED, ExportJob

        queue = self._queue()
        p = project(self.source)
        settings = ep.build_export_settings(p, ep.ExportChoice(preset="prores"), CPU)
        first = queue.add(ExportJob("1", self.directory / "x1.mov", settings, p))
        second = queue.add(ExportJob("2", self.directory / "x2.mov", settings, p))
        queue.cancel(second.id)
        self.assertEqual(second.status, CANCELLED)
        queue.cancel(first.id)
        _wait_idle(queue)
        self.assertEqual(first.status, CANCELLED)
        self.assertFalse((self.directory / "x2.mov").exists())
        queue.retry(second.id)
        _wait_idle(queue)
        self.assertTrue((self.directory / "x2.mov").is_file())


class QueueWindowTests(unittest.TestCase):
    def test_window_lists_jobs(self):
        from cuvio.services.export_queue import ExportJob, ExportQueue, FAILED
        from cuvio.ui.export_queue_window import ExportQueueWindow

        queue = ExportQueue(lambda: None)
        queue._start_next = lambda: None  # keep the job waiting
        p = project()
        job = queue.add(ExportJob("YouTube", Path("/x/a.mp4"),
                                  ep.build_export_settings(p, ep.ExportChoice(), CPU), p))
        window = ExportQueueWindow(queue)
        row = window.rows[job.id]
        self.assertFalse(row.cancel_button.isHidden())
        job.status, job.error = FAILED, "boom"
        queue.jobChanged.emit(job.id)
        self.assertFalse(row.retry_button.isHidden())
        self.assertFalse(row.details_button.isHidden())
        queue.remove(job.id)
        self.assertNotIn(job.id, window.rows)


if __name__ == "__main__":
    unittest.main()
