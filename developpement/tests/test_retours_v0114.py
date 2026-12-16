"""Retours du gros test V0.11 (V0.11.4)."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from cuvio.core.models import Project, TimelineClip
from cuvio.services.hardware_profile import HardwareProfile, set_profile_for_tests

S = 1_000_000


def _app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


class RecipeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _app()

    def _controller(self, folder: str):
        from cuvio.controllers.app_controller import AppController
        from cuvio.core.models.media import MediaAsset

        playback = mock.MagicMock()
        playback.timeline_position_us = 3 * S
        controller = AppController(playback)
        controller.project.media["m"] = MediaAsset.from_dict({
            "id": "m", "source_path": str(Path(folder) / "v.mp4"), "filename": "v.mp4",
            "duration_us": 20 * S, "width": 1920, "height": 1080,
            "fps_numerator": 30, "fps_denominator": 1, "has_video": True, "has_audio": True,
        })
        settings = controller.project.settings
        settings.fps_numerator, settings.fps_denominator = 30, 1
        controller.project.timeline.clips.append(TimelineClip(
            id="c", media_id="m", timeline_start_us=0, source_in_us=0, source_out_us=12 * S))
        controller._attach_project()
        return controller

    def test_black_and_white_covers_the_whole_clip(self) -> None:
        from cuvio.core.effect_recipes import RECIPES

        self.assertEqual(RECIPES["noir_et_blanc"].family, "ambiance")
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.dict(os.environ, {"LOCALAPPDATA": folder}):
            controller = self._controller(folder)
            self.assertTrue(controller.apply_effect_recipe("noir_et_blanc", ["c"]))
            clip = controller.project.timeline.clips[0]
            self.assertEqual([effect.kind for effect in clip.effects], ["noir_blanc"])
            self.assertFalse(clip.property_changes_over_time("scale_percent"))

    def test_zoom_on_whole_clip(self) -> None:
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.dict(os.environ, {"LOCALAPPDATA": folder}):
            controller = self._controller(folder)
            # « Tout le clip » coché : portée « clips », durée 0.
            self.assertTrue(controller.apply_effect_recipe(
                "zoom_progressif", ["c"], duration_us=0, scope="clips"))
            keyframes = controller.project.timeline.clips[0].keyframes_for("scale_percent")
            times = [k.time_us for k in keyframes]
            self.assertEqual(times[0], 0)
            self.assertGreaterEqual(times[-1], 12 * S - 40_000)  # jusqu'à la fin du clip
            self.assertGreater(keyframes[-1].value, keyframes[0].value)

    def test_panel_whole_clip_checkbox(self) -> None:
        from cuvio.ui.clip_effects_panel import ClipEffectsPanel

        panel = ClipEffectsPanel()
        received = []
        panel.recipeRequested.connect(lambda *args: received.append(args))
        panel.recipe_duration.setValue(2.0)
        panel._emit_recipe("zoom_progressif")  # noqa: SLF001
        panel.recipe_whole_clip.setChecked(True)
        self.assertFalse(panel.recipe_duration.isEnabled())
        panel._emit_recipe("zoom_progressif")  # noqa: SLF001
        self.assertEqual((received[0][2], received[0][4]), (2_000_000, "auto"))
        self.assertEqual((received[1][2], received[1][4]), (0, "clips"))


class OverlayTests(unittest.TestCase):
    def test_loading_overlay_has_no_stutter_warning(self) -> None:
        _app()
        from cuvio.ui.video_monitor import VideoMonitor

        monitor = VideoMonitor()
        monitor.set_proxy_progress(7.0)
        monitor._update_loading_text()  # noqa: SLF001
        self.assertEqual(monitor._loading_label.text(), "Chargement de la lecture…")  # noqa: SLF001
        self.assertTrue(monitor.proxy_progress.isVisibleTo(monitor))


class ReverseTests(unittest.TestCase):
    def test_long_clip_length_and_cancel_helpers(self) -> None:
        _app()
        from cuvio.controllers.app_controller import AppController
        from cuvio.core.models.media import MediaAsset

        playback = mock.MagicMock()
        playback.timeline_position_us = 0
        controller = AppController(playback)
        controller.project.media["m"] = MediaAsset.from_dict({
            "id": "m", "source_path": "/tmp/v.mp4", "filename": "v.mp4",
            "duration_us": 1000 * S, "width": 3840, "height": 2160,
            "fps_numerator": 25, "fps_denominator": 1, "has_video": True,
        })
        controller.project.timeline.clips.append(TimelineClip(
            id="c", media_id="m", timeline_start_us=0, source_in_us=120 * S,
            source_out_us=1022 * S))
        self.assertEqual(controller.reverse_length_us(["c"]), 903 * S)
        self.assertFalse(controller.reverse_in_progress())
        job = mock.MagicMock()
        controller._reverse_jobs = [job]  # noqa: SLF001
        self.assertTrue(controller.reverse_in_progress())
        controller.cancel_reverse_jobs()
        job.stop.set.assert_called_once()

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg absent")
    def test_parallel_chunks_keep_order(self) -> None:
        import numpy as np

        from cuvio.infrastructure.ffprobe_service import FFprobeService
        from cuvio.services.reverse_service import render_reversed

        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "mire.mp4"
            subprocess.run(
                ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                 "testsrc2=s=320x180:r=25:d=7", "-c:v", "libx264", "-preset", "ultrafast",
                 "-pix_fmt", "yuv420p", str(source)], check=True)
            media = FFprobeService().probe(source)
            result = render_reversed(media, 0, 7 * S, Path(folder) / "inverse.mp4")

            def frames(path):
                raw = subprocess.run(
                    ["ffmpeg", "-v", "error", "-i", str(path), "-vf", "scale=64:36",
                     "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                    capture_output=True, check=True).stdout
                return np.frombuffer(raw, np.uint8).reshape(-1, 36, 64).astype(int)

            original, reversed_frames = frames(source), frames(result)
            self.assertEqual(len(original), len(reversed_frames))
            for index in (0, 40, 87, 174):  # à travers les morceaux de 2 s
                diff = np.abs(original[-1 - index] - reversed_frames[index]).mean()
                self.assertLess(float(diff), 3.0, index)


@unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg absent")
class CardFallbackTests(unittest.TestCase):
    """Le PC dit « carte » mais la carte refuse (ici : pas de carte du tout)."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _app()
        cls.folder = tempfile.TemporaryDirectory()
        cls.source = Path(cls.folder.name) / "mire.mp4"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
             "testsrc2=s=1920x1080:r=30:d=3", "-c:v", "libx264", "-preset", "ultrafast",
             "-pix_fmt", "yuv420p", str(cls.source)], check=True)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.folder.cleanup()
        set_profile_for_tests(None)

    def tearDown(self) -> None:
        from cuvio.services.live_preview_service import LivePreviewService

        LivePreviewService.gpu_scale_disabled = False
        set_profile_for_tests(None)

    def _project(self) -> Project:
        from cuvio.infrastructure.ffprobe_service import FFprobeService

        media = FFprobeService().probe(self.source)
        project = Project()
        project.settings.width, project.settings.height = 1920, 1080
        project.settings.fps_numerator, project.settings.fps_denominator = 30, 1
        project.media[media.id] = media
        project.timeline.clips.append(TimelineClip(
            id="a", media_id=media.id, timeline_start_us=0, source_in_us=0, source_out_us=3 * S))
        return project

    def test_still_frame_retries_without_card_and_no_proxy_while_card_reads(self) -> None:
        from cuvio.infrastructure.live_playback_backend import LivePlaybackEngine

        set_profile_for_tests(HardwareProfile(
            scale_backend="cuda", scale_codecs=["h264", "hevc"], cpu_threads=8))
        engine = LivePlaybackEngine()
        started = []
        engine._proxy_pool.start = started.append  # noqa: SLF001
        shown = []
        engine.frameReady.connect(lambda *args: shown.append(args))
        engine.set_project(self._project())
        self.assertEqual(started, [])  # la « carte » lit l'original : pas de proxy
        end = time.monotonic() + 30
        while time.monotonic() < end and not shown:
            self.app.processEvents()
            time.sleep(0.01)
        self.assertTrue(shown)  # image obtenue malgré le refus de la carte
        engine.shutdown()

    def test_render_cache_ignores_proxies(self) -> None:
        from cuvio.services.live_preview_service import LivePreviewService
        from cuvio.services.render_cache import segment_at, segment_signature

        service = LivePreviewService()
        project = self._project()
        segment = segment_at(0, project.timeline.duration_us, 30, 1)
        media_id = next(iter(project.media))
        self.assertEqual(
            segment_signature(service, project, segment, {}),
            segment_signature(service, project, segment, {media_id: "/proxy.mp4"}),
        )


if __name__ == "__main__":
    unittest.main()
