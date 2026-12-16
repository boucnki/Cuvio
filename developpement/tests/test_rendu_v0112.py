"""4K et rendu d'aperçu (V0.11.2)."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

try:
    from PySide6.QtWidgets import QApplication
except ModuleNotFoundError as exc:  # pragma: no cover
    raise unittest.SkipTest("PySide6 n’est pas installé") from exc

import numpy as np

from cuvio.core.models import Project, TimelineClip
from cuvio.core.timecode import frame_start_us
from cuvio.services.live_preview_service import (
    HEAVY_DECODER_THREADS,
    LivePreviewService,
    gpu_scale_eligible,
    gpu_scaled_inputs_script,
)
from cuvio.services.render_cache import (
    RenderCache,
    file_output_command,
    frames_per_segment,
    segment_at,
    segment_index_at,
    segment_signature,
)

S = 1_000_000


class SegmentGridTests(unittest.TestCase):
    def test_segments_cover_timeline_on_frame_grid(self) -> None:
        self.assertEqual(frames_per_segment(30, 1), 60)
        first = segment_at(0, 5 * S, 30, 1)
        last = segment_at(2, 5 * S, 30, 1)
        self.assertEqual((first.first_frame, first.frame_count), (0, 60))
        self.assertEqual((last.first_frame, last.frame_count), (120, 30))
        self.assertIsNone(segment_at(3, 5 * S, 30, 1))
        self.assertEqual(segment_index_at(frame_start_us(119, 30, 1), 30, 1), 1)
        self.assertEqual(segment_index_at(frame_start_us(120, 30, 1), 30, 1), 2)

    def test_file_output_command_replaces_raw_pipe(self) -> None:
        command = ["ffmpeg", "-i", "x", "-map", "[vout]", "-an", "-fps_mode", "passthrough",
                   "-pix_fmt", "rgba", "-f", "rawvideo", "pipe:1"]
        result = file_output_command(command, ["-c:v", "libx264rgb"], 60, Path("o.mkv"))
        self.assertNotIn("rawvideo", result)
        self.assertNotIn("pipe:1", result)
        self.assertEqual(result[-5:], ["libx264rgb", "-frames:v", "60", "-y", "o.mkv"])

    def test_cache_budget_removes_oldest(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            cache = RenderCache(root=Path(folder), budget_bytes=2_500)
            for index, name in enumerate("abc"):
                path = cache.path(name)
                path.write_bytes(bytes(1_000))
                import os

                os.utime(path, (1000 + index, 1000 + index))
            self.assertEqual(cache.trim(), 1)
            self.assertFalse(cache.has("a"))
            self.assertTrue(cache.has("c"))


class GpuScriptTests(unittest.TestCase):
    def test_inputs_are_reduced_on_the_card_before_the_graph(self) -> None:
        from cuvio.services.hardware_profile import scale_chain

        script = "[0:v:0]split=2[a][b];\n[1:v:0]trim=start=0[c];\n[2:v:0]null[d]"
        chain = scale_chain("cuda", 960, 540)
        result = gpu_scaled_inputs_script(script, {0: chain, 2: chain})
        self.assertIn("[0:v:0]scale_cuda=w=960:h=540", result)
        self.assertIn("hwdownload,format=yuv420p[gpu0];", result)
        self.assertIn("[gpu0]split=2", result)
        self.assertIn("[1:v:0]trim", result)  # entrée non GPU inchangée
        self.assertIn("[gpu2]null", result)
        self.assertEqual(result.count("[0:v:0]"), 1)

    def test_eligibility(self) -> None:
        from cuvio.core.models import MediaAsset

        media = MediaAsset(id="m", source_path="x.mp4", filename="x.mp4", duration_us=S,
                           width=3840, height=2160, fps_numerator=30, video_codec="hevc",
                           color_transfer="bt709", color_primaries="bt709")
        clip = TimelineClip(id="c", media_id="m", timeline_start_us=0, source_in_us=0,
                            source_out_us=S)
        eligible = gpu_scale_eligible(media, [clip], codecs=("h264", "hevc"))
        self.assertTrue(eligible)
        clip.stabilize_mode = "douce"
        self.assertFalse(gpu_scale_eligible(media, [clip], codecs=("h264", "hevc")))
        clip.stabilize_mode = ""
        media.rotation = 90  # V0.13.2 : téléphone tourné : tourné après la réduction
        self.assertTrue(gpu_scale_eligible(media, [clip], codecs=("h264", "hevc")))
        media.rotation = 45  # rotation inhabituelle : voie habituelle
        self.assertFalse(gpu_scale_eligible(media, [clip], codecs=("h264", "hevc")))
        media.rotation = 0
        media.video_codec = "av1"  # non validé par le test de la carte
        self.assertFalse(gpu_scale_eligible(media, [clip], codecs=("h264", "hevc")))


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg absent")
class RenderCacheEngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls.folder = tempfile.TemporaryDirectory()
        cls.source = Path(cls.folder.name) / "mire4k.mp4"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
             "testsrc2=s=1920x1080:r=30:d=6", "-c:v", "libx264", "-preset", "ultrafast",
             "-g", "30", "-pix_fmt", "yuv420p", str(cls.source)],
            check=True,
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls.folder.cleanup()

    def _project(self) -> Project:
        from cuvio.engines.timeline_engine import TimelineEngine
        from cuvio.infrastructure.ffprobe_service import FFprobeService

        media = FFprobeService().probe(self.source)
        project = Project()
        project.settings.width, project.settings.height = 1920, 1080
        project.settings.fps_numerator, project.settings.fps_denominator = 30, 1
        project.media[media.id] = media
        project.timeline.clips.append(TimelineClip(
            id="a", media_id=media.id, timeline_start_us=0, source_in_us=0,
            source_out_us=3 * S))
        project.timeline.clips.append(TimelineClip(
            id="b", media_id=media.id, timeline_start_us=3 * S, source_in_us=3 * S,
            source_out_us=6 * S))
        TimelineEngine(project.timeline).add_clip_effect("a", "vignette")
        return project

    def test_heavy_original_gets_more_decoder_threads(self) -> None:
        service = LivePreviewService()
        prepared = service.build_video_command(
            self._project(), 0, hardware_decode=False, end_us=S, pixel_format="rgba",
            prepare_package_bridges=False, use_cached_package_bridges=True,
        )
        command = prepared.command
        first_input = command.index("-i")
        threads = [command[i + 1] for i in range(first_input) if command[i] == "-threads"]
        self.assertEqual(threads[-1], str(HEAVY_DECODER_THREADS))
        prepared.filter_script_path.unlink(missing_ok=True)

    def test_edit_only_changes_touched_segments(self) -> None:
        service = LivePreviewService()
        project = self._project()
        before = [segment_signature(service, project, segment_at(i, project.timeline.duration_us,
                                                                30, 1), {}) for i in range(3)]
        project.timeline.clips[1].effects.clear()
        from cuvio.engines.timeline_engine import TimelineEngine

        TimelineEngine(project.timeline).add_clip_effect("b", "noir_blanc")
        after = [segment_signature(service, project, segment_at(i, project.timeline.duration_us,
                                                               30, 1), {}) for i in range(3)]
        self.assertEqual(before[0], after[0])  # 0-2 s : clip a, inchangé
        self.assertNotEqual(before[2], after[2])  # 4-6 s : clip b modifié

    def test_rendered_segments_match_live_frames(self) -> None:
        from cuvio.infrastructure.live_playback_backend import (
            ProcessRegistry,
            RenderSegmentsWorker,
        )

        service = LivePreviewService()
        project = self._project()
        with tempfile.TemporaryDirectory() as folder:
            cache = RenderCache(root=Path(folder))
            planned: dict[int, str] = {}
            worker = RenderSegmentsWorker(
                service, project, "g", [0, 1, 2], cache, ProcessRegistry(),
                threading.Event(),
            )
            worker.signals.planned.connect(lambda g, i, s: planned.__setitem__(i, s))
            worker.run()
            self.app.processEvents()
            self.assertEqual(sorted(planned), [0, 1, 2])
            # Images du morceau 1 (2 à 4 s) relues comme à la lecture.
            path = cache.path(planned[1])
            raw = subprocess.run(
                ["ffmpeg", "-v", "error", "-i", str(path), "-f", "rawvideo",
                 "-pix_fmt", "rgba", "pipe:1"], capture_output=True, check=True,
            ).stdout
            settings = service.preview_settings(project)
            size = settings.width * settings.height * 4
            self.assertEqual(len(raw), 60 * size)
            cached = np.frombuffer(raw, np.uint8).reshape(60, settings.height, settings.width, 4)
            prepared = service.build_video_command(
                project, 2 * S, hardware_decode=False, end_us=4 * S, pixel_format="rgba",
                prepare_package_bridges=False, use_cached_package_bridges=True,
            )
            live = subprocess.run(prepared.command, capture_output=True, check=True).stdout
            prepared.filter_script_path.unlink(missing_ok=True)
            live_frames = np.frombuffer(live, np.uint8)[: 60 * size].reshape(
                60, settings.height, settings.width, 4)
            for index in (0, 29, 30, 59):  # 29/30 : coupe à 3 s
                diff = np.abs(cached[index, ..., :3].astype(int) - live_frames[index, ..., :3])
                self.assertLess(float(diff.mean()), 1.5, index)

    def test_playback_reads_rendered_segments(self) -> None:
        from cuvio.infrastructure.live_playback_backend import LivePlaybackEngine

        engine = LivePlaybackEngine()
        engine._proxy_pool.start = lambda worker: None  # noqa: SLF001
        with tempfile.TemporaryDirectory() as folder:
            engine._render_cache = RenderCache(root=Path(folder))  # noqa: SLF001
            engine.RENDER_IDLE_MS = 50
            project = self._project()
            engine.set_project(project)
            engine._proxy_pending.clear()  # noqa: SLF001 - pas de proxy ici
            engine._schedule_render_cache()  # noqa: SLF001
            end = time.monotonic() + 120
            while time.monotonic() < end and (
                len(engine._render_stats) < 3 or engine._render_worker is not None  # noqa: SLF001
            ):
                self.app.processEvents()
                time.sleep(0.01)
            self.assertEqual(len(engine._render_stats), 3)  # noqa: SLF001
            run = engine._cached_run(frame_start_us(45, 30, 1))  # noqa: SLF001
            self.assertEqual([item[1:] for item in run], [(0, 60), (60, 60), (120, 60)])
            # Une modification ne fait recalculer que les morceaux touchés.
            from cuvio.engines.timeline_engine import TimelineEngine

            TimelineEngine(project.timeline).add_clip_effect("b", "noir_blanc")
            engine.refresh_timeline()
            self.assertEqual(engine._cached_run(0), [])  # noqa: SLF001 - plan à refaire
            engine._proxy_pending.clear()  # noqa: SLF001
            end = time.monotonic() + 120
            while time.monotonic() < end and len(engine._cached_run(0)) < 3:  # noqa: SLF001
                self.app.processEvents()
                time.sleep(0.01)
            self.assertEqual(len(engine._cached_run(0)), 3)  # noqa: SLF001
            # 3 premiers + 2 refaits (2-4 s et 4-6 s touchent le clip b).
            self.assertEqual(len(engine._render_stats), 5)  # noqa: SLF001
            engine.shutdown()


if __name__ == "__main__":
    unittest.main()
