"""Tête de lecture (V0.11.1) : images en mémoire, rafale, glissement."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

try:
    from PySide6.QtWidgets import QApplication
except ModuleNotFoundError as exc:  # pragma: no cover
    raise unittest.SkipTest("PySide6 n’est pas installé") from exc

from cuvio.core.audio_output_policy import audio_output_candidate_specs
from cuvio.core.frame_memory import FrameMemory, render_signature
from cuvio.core.timecode import frame_start_us
from cuvio.services.diagnostic_service import _seek_summary_lines

S = 1_000_000


def fs(index: int) -> int:
    return frame_start_us(index, 30, 1)


class FrameMemoryTests(unittest.TestCase):
    def test_budget_drops_oldest_first(self) -> None:
        memory = FrameMemory(budget_bytes=300)
        for index in range(4):
            memory.put("sig", index, bytes(100), 10, 10)
        self.assertEqual(len(memory), 3)
        self.assertIsNone(memory.get("sig", 0))
        self.assertIsNotNone(memory.get("sig", 3))
        memory.get("sig", 1)  # récemment utilisée : reste
        memory.put("sig", 9, bytes(100), 10, 10)
        self.assertTrue(memory.contains("sig", 1))
        self.assertFalse(memory.contains("sig", 2))
        self.assertLessEqual(memory.size_bytes, 300)

    def test_other_signature_is_a_miss(self) -> None:
        memory = FrameMemory()
        memory.put("a", 0, b"x", 1, 1)
        self.assertIsNone(memory.get("b", 0))
        self.assertEqual((memory.hits, memory.misses), (0, 1))

    def test_signature_is_stable_and_sensitive(self) -> None:
        a = render_signature({"x": 1, "y": [1, 2]}, [480, 270])
        self.assertEqual(a, render_signature({"y": [1, 2], "x": 1}, [480, 270]))
        self.assertNotEqual(a, render_signature({"x": 2, "y": [1, 2]}, [480, 270]))
        self.assertNotEqual(a, render_signature({"x": 1, "y": [1, 2]}, [960, 540]))


class AudioFormatTests(unittest.TestCase):
    def test_native_stereo_format_first(self) -> None:
        specs = audio_output_candidate_specs(48_000, 48_000, 2, "f32")
        self.assertEqual(specs[0], (48_000, 2, "f32"))
        specs = audio_output_candidate_specs(48_000, 44_100, 2, "f32")
        self.assertEqual(specs[0], (44_100, 2, "f32"))

    def test_multichannel_device_still_prefers_stereo(self) -> None:
        specs = audio_output_candidate_specs(48_000, 96_000, 8, "f32")
        self.assertEqual(specs[0], (48_000, 2, "s16"))


class SeekSummaryTests(unittest.TestCase):
    def test_lines(self) -> None:
        events = [
            {"event": "seek_frame_ready", "data": {"latency_ms": v, "cached": c}}
            for v, c in ((300, False), (1, True), (2, True), (250, False))
        ] + [{"event": "frame_burst_done", "data": {"frames": 30}}]
        lines = _seek_summary_lines(events)
        self.assertIn("sauts=4", lines[0])
        self.assertIn("déjà en mémoire=2", lines[0])
        self.assertIn("images=30", lines[1])
        self.assertEqual(_seek_summary_lines([]), [])


@unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg absent")
class EngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls.folder = tempfile.TemporaryDirectory()
        cls.source = Path(cls.folder.name) / "mire.mp4"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
             "testsrc2=s=640x360:r=30:d=6", "-c:v", "libx264", "-preset", "ultrafast",
             "-g", "30", "-pix_fmt", "yuv420p", str(cls.source)],
            check=True,
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls.folder.cleanup()

    def setUp(self) -> None:
        from cuvio.core.models import Project, TimelineClip
        from cuvio.infrastructure.ffprobe_service import FFprobeService
        from cuvio.infrastructure.live_playback_backend import LivePlaybackEngine

        media = FFprobeService().probe(self.source)
        project = Project()
        project.settings.width, project.settings.height = 640, 360
        project.settings.fps_numerator, project.settings.fps_denominator = 30, 1
        project.media[media.id] = media
        project.timeline.clips.append(TimelineClip(
            id="a", media_id=media.id, timeline_start_us=0, source_in_us=0,
            source_out_us=3 * S))
        project.timeline.clips.append(TimelineClip(
            id="b", media_id=media.id, timeline_start_us=3 * S, source_in_us=4 * S,
            source_out_us=6 * S))
        self.project = project
        self.engine = LivePlaybackEngine()
        self.engine._proxy_pool.start = lambda worker: None  # noqa: SLF001
        self.engine.statusMessage.connect(lambda message: None)
        self.shown: list[tuple[int, bytes]] = []
        self.engine.frameReady.connect(
            lambda data, w, h, token: self.shown.append(
                (self.engine.timeline_position_us, bytes(data)))
        )
        self.logged: list[dict] = []
        import cuvio.infrastructure.live_playback_backend as backend

        self._original_log = backend.diagnostic_log

        def log(event, **data):
            if event == "seek_frame_ready":
                self.logged.append(data)
            return self._original_log(event, **data)

        backend.diagnostic_log = log
        self.engine.set_project(project)
        self.assertTrue(self._wait(lambda: self.shown))

    def tearDown(self) -> None:
        import cuvio.infrastructure.live_playback_backend as backend

        backend.diagnostic_log = self._original_log
        self.engine.shutdown()

    def _wait(self, condition, seconds: float = 30.0) -> bool:
        end = time.monotonic() + seconds
        while time.monotonic() < end and not condition():
            self.app.processEvents()
            time.sleep(0.003)
        return bool(condition())

    def _seek(self, position: int) -> bytes:
        count = len(self.shown)
        self.engine.seek_timeline(position)
        self.assertTrue(self._wait(
            lambda: any(p == position for p, _ in self.shown[count:])))
        return next(data for p, data in self.shown[count:] if p == position)

    def _burst_idle(self) -> bool:
        engine = self.engine
        time.sleep(0.05)
        self._wait(lambda: engine._burst_timer.isActive() or engine._burst_worker, 2)  # noqa: SLF001
        return self._wait(
            lambda: engine._burst_worker is None and not engine._burst_timer.isActive())  # noqa: SLF001

    def test_return_to_a_position_is_instant(self) -> None:
        first = self._seek(fs(40))
        self._seek(fs(120))
        self.assertFalse(self.logged[-1]["cached"])
        again = self._seek(fs(40))
        self.assertTrue(self.logged[-1]["cached"])
        self.assertLess(self.logged[-1]["latency_ms"], 50)
        self.assertEqual(first, again)

    def test_burst_frames_equal_single_frames_across_a_cut(self) -> None:
        # Coupe à 3 s (image 90) : la rafale autour de 88 la traverse.
        self._seek(fs(88))
        self.assertTrue(self._burst_idle())
        signature = self.engine._render_signature(self.project.to_dict())  # noqa: SLF001
        memory = self.engine._frame_memory  # noqa: SLF001
        for index in (80, 89, 90, 91, 105):
            self.assertTrue(memory.contains(signature, fs(index)), index)
        burst = {i: memory.get(signature, fs(i)).data for i in (89, 90, 91)}
        memory.clear()
        for index, data in burst.items():
            self.assertEqual(self._seek(fs(index)), data, index)
            self.assertFalse(self.logged[-1]["cached"])

    def test_effects_use_image_by_image_preparation_identical_to_stills(self) -> None:
        from cuvio.engines.timeline_engine import TimelineEngine

        TimelineEngine(self.project.timeline).add_clip_effect("a", "vhs")
        self.engine.refresh_timeline()
        self._seek(fs(30))
        self.assertTrue(self._burst_idle())
        self.assertEqual(self.engine._last_burst_mode, "image par image")  # noqa: SLF001
        signature = self.engine._render_signature(self.project.to_dict())  # noqa: SLF001
        memory = self.engine._frame_memory  # noqa: SLF001
        prepared = {i: memory.get(signature, fs(i)).data for i in (29, 31, 32, 36)}
        memory.clear()
        for index, data in prepared.items():
            self.assertEqual(self._seek(fs(index)), data, index)
            self.assertFalse(self.logged[-1]["cached"])

    def test_frame_steps_after_burst_are_served_from_memory(self) -> None:
        self._seek(fs(30))
        self.assertTrue(self._burst_idle())
        for index in range(31, 40):
            self._seek(fs(index))
            self.assertTrue(self.logged[-1]["cached"], index)
        for index in range(29, 24, -1):
            self._seek(fs(index))
            self.assertTrue(self.logged[-1]["cached"], index)

    def test_edit_invalidates_memory(self) -> None:
        before = self._seek(fs(20))
        self._seek(fs(60))
        self.project.timeline.clips[0].source_in_us = S  # le clip commence 1 s plus loin
        self.project.timeline.clips[0].source_out_us = 4 * S
        self.engine.refresh_timeline()
        count = len(self.shown)
        self.engine.seek_timeline(fs(20))
        self.assertTrue(self._wait(lambda: any(p == fs(20) for p, _ in self.shown[count:])))
        after = next(d for p, d in self.shown[count:] if p == fs(20))
        self.assertNotEqual(before, after)

    def test_scrub_shows_images_while_dragging_and_ends_on_target(self) -> None:
        count = len(self.shown)
        for step in range(40):
            self.engine.scrub_timeline(fs(10 + 3 * step))
            end = time.monotonic() + 0.03
            while time.monotonic() < end:
                self.app.processEvents()
                time.sleep(0.003)
        target = fs(10 + 3 * 39)
        self.assertTrue(self._wait(lambda: self.shown[-1][0] == target))
        during = len(self.shown) - count
        self.assertGreaterEqual(during, 3)
        self.assertEqual(self.engine.timeline_position_us, target)

    def test_scrub_is_ignored_while_playing(self) -> None:
        self.engine._play_requested = True  # noqa: SLF001
        position = self.engine.timeline_position_us
        self.engine.scrub_timeline(fs(100))
        self.assertEqual(self.engine.timeline_position_us, position)
        self.engine._play_requested = False  # noqa: SLF001


if __name__ == "__main__":
    unittest.main()
