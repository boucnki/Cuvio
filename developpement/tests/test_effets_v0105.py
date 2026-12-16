"""V0.10.5 : effets posés selon le clip sélectionné, voix sous l'eau, proxy
GPU, musique jamais zoomée."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cuvio.core.clip_effects import ClipEffect
from cuvio.core.models import TimelineClip
from cuvio.engines.clip_effect_filters import (
    active_effects,
    apply_clip_effects,
    clip_audio_filters,
)

S = 1_000_000


def _ffmpeg() -> str | None:
    try:
        from cuvio.infrastructure.ffmpeg_tools import FFmpegTools

        return FFmpegTools.locate().ffmpeg
    except Exception:  # noqa: BLE001
        return shutil.which("ffmpeg")


class _Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])
        if not _ffmpeg():
            raise unittest.SkipTest("FFmpeg introuvable")
        cls.folder = tempfile.TemporaryDirectory()
        cls.env = mock.patch.dict(os.environ, {"LOCALAPPDATA": cls.folder.name})
        cls.env.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.env.stop()
        cls.folder.cleanup()

    def controller(self, clips, position_us: int):
        from cuvio.controllers.app_controller import AppController
        from cuvio.core.models.media import MediaAsset

        playback = mock.MagicMock()
        playback.timeline_position_us = position_us
        controller = AppController(playback)
        controller.project.media["m"] = MediaAsset.from_dict({
            "id": "m", "source_path": str(Path(self.folder.name) / "v.mp4"),
            "filename": "v.mp4", "duration_us": 60 * S, "width": 1920, "height": 1080,
            "fps_numerator": 30, "fps_denominator": 1, "has_video": True, "has_audio": True,
        })
        settings = controller.project.settings
        settings.fps_numerator, settings.fps_denominator = 30, 1
        for index, (start, end) in enumerate(clips):
            controller.project.timeline.clips.append(TimelineClip(
                id=f"c{index}", media_id="m", timeline_start_us=int(start * S),
                source_in_us=int(start * S), source_out_us=int(end * S)))
        controller._attach_project()
        return controller


class AutomaticPlacementTests(_Base):
    def test_ambiance_covers_only_the_selected_clip(self) -> None:
        c = self.controller([(0, 2), (2, 4), (4, 6)], int(2.5 * S))
        self.assertTrue(c.apply_effect_recipe("vhs", ["c1"], with_sound=False))
        clips = {cl.id: cl for cl in c.project.timeline.clips}
        self.assertEqual(clips["c0"].effects, [])
        self.assertEqual(clips["c2"].effects, [])
        vhs = clips["c1"].effects[0]
        # Du début à la fin du clip, quelle que soit la tête de lecture.
        self.assertAlmostEqual(clips["c1"].property_value_at(vhs.property_name, 2 * S), 100.0)
        self.assertAlmostEqual(clips["c1"].property_value_at(vhs.property_name, 3_900_000), 100.0)

    def test_ambiance_without_selection_uses_the_clip_under_the_playhead(self) -> None:
        c = self.controller([(0, 2), (2, 4), (4, 6)], int(4.5 * S))
        self.assertTrue(c.apply_effect_recipe("cinema", []))
        self.assertEqual([len(cl.effects) for cl in c.project.timeline.clips], [0, 0, 2])

    def test_punctual_effect_at_playhead_stays_in_selected_clip(self) -> None:
        c = self.controller([(0, 2), (2, 6)], int(1.5 * S))
        self.assertTrue(c.apply_effect_recipe("moment_de_verite", ["c0"], with_sound=False))
        clips = {cl.id: cl for cl in c.project.timeline.clips}
        self.assertTrue(clips["c0"].effects)
        self.assertEqual(clips["c1"].effects, [])

    def test_punctual_effect_starts_selected_clip_when_playhead_elsewhere(self) -> None:
        c = self.controller([(0, 2), (2, 6)], int(0.5 * S))
        self.assertTrue(c.apply_effect_recipe("zoom_brutal", ["c1"]))
        clip = next(cl for cl in c.project.timeline.clips if cl.id == "c1")
        self.assertAlmostEqual(clip.property_value_at("scale_percent", 2 * S), 135.0)
        self.assertEqual(
            next(cl for cl in c.project.timeline.clips if cl.id == "c0").property_keyframes, {})


class UnderwaterVoiceTests(_Base):
    def test_voice_filter_is_audio_only(self) -> None:
        clip = TimelineClip(id="c", media_id="m", timeline_start_us=0, source_in_us=0,
                            source_out_us=2 * S)
        clip.effects = [ClipEffect.create("voix_sous_leau")]
        self.assertEqual(active_effects(clip), [])
        chain = apply_clip_effects([], ["null"], clip, out_width=640, out_height=360,
                                   namespace="t")
        self.assertEqual(chain, ["null"])
        audio = clip_audio_filters(clip)
        self.assertTrue(audio.startswith(",highpass"))
        self.assertIn("lowpass=f=500", audio)
        clip.effects[0].enabled = False
        self.assertEqual(clip_audio_filters(clip), "")

    def test_underwater_recipe_changes_voice_and_adds_bubbles(self) -> None:
        c = self.controller([(0, 6)], 2 * S)
        self.assertTrue(c.apply_effect_recipe("sous_leau", ["c0"]))
        clip = c.project.timeline.clips[0]
        self.assertIn("voix_sous_leau", [e.kind for e in clip.effects])
        self.assertEqual(len(c.project.timeline.clips), 2)  # + bulles

    def test_filters_run_in_ffmpeg(self) -> None:
        import subprocess

        clip = TimelineClip(id="c", media_id="m", timeline_start_us=0, source_in_us=0,
                            source_out_us=2 * S)
        clip.effects = [ClipEffect.create("voix_sous_leau")]
        chain = "aformat=sample_fmts=fltp:channel_layouts=stereo" + clip_audio_filters(clip)
        result = subprocess.run(
            [_ffmpeg(), "-v", "error", "-f", "lavfi", "-i", "sine=f=1500:d=1",
             "-af", chain, "-f", "null", "-"], capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr[-300:])


class ProxyCommandTests(unittest.TestCase):
    def test_gpu_paths_and_fallback(self) -> None:
        from cuvio.core.models.media import MediaAsset
        from cuvio.services.preview_proxy_service import PreviewProxyService

        # V0.11.3 : la voie carte dépend du profil mesuré du PC (ici : NVIDIA).
        from cuvio.services.hardware_profile import HardwareProfile, set_profile_for_tests

        set_profile_for_tests(HardwareProfile(scale_backend="cuda", scale_codecs=["h264", "hevc"]))
        self.addCleanup(set_profile_for_tests, None)
        with tempfile.TemporaryDirectory() as folder:
            service = PreviewProxyService(cache_root=Path(folder)) \
                if "cache_root" in PreviewProxyService.__init__.__code__.co_varnames \
                else PreviewProxyService()
            media = MediaAsset.from_dict({
                "id": "m", "source_path": str(Path(folder) / "v.mp4"), "filename": "v.mp4",
                "duration_us": 10 * S, "width": 3840, "height": 2160,
                "fps_numerator": 30, "fps_denominator": 1, "has_video": True,
            })
            with mock.patch.object(service, "_hardware_h264_encoder", return_value="h264_nvenc"):
                full = service.build_command(media, hardware_decode=True, full_gpu=True).command
                cuda = service.build_command(media, hardware_decode=True, cuda_decode=True).command
            self.assertIn("scale_cuda", " ".join(full))
            self.assertIn("cuda", full[full.index("-hwaccel_output_format") + 1])
            self.assertEqual(cuda[cuda.index("-hwaccel") + 1], "cuda")
            self.assertNotIn("-hwaccel_output_format", cuda)
            with mock.patch.object(service, "_hardware_h264_encoder", return_value=None):
                # V0.11.3 : sans encodeur matériel, la carte réduit quand même
                # l'image et le processeur encode le petit proxy.
                fallback = " ".join(
                    service.build_command(media, hardware_decode=True, full_gpu=True).command)
            self.assertIn("scale_cuda", fallback)
            self.assertIn("libx264", fallback)


if __name__ == "__main__":
    unittest.main()


class RangeProxyTests(unittest.TestCase):
    """V0.10.6 : proxy des seuls passages utilisés, à leurs temps d'origine."""

    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])
        cls.ffmpeg = _ffmpeg()
        if not cls.ffmpeg:
            raise unittest.SkipTest("FFmpeg introuvable")
        import subprocess

        cls.folder = tempfile.TemporaryDirectory()
        cls.source = Path(cls.folder.name) / "long.mp4"
        subprocess.run([cls.ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i",
                        "testsrc2=s=1280x720:r=30:d=100", "-c:v", "libx264", "-preset",
                        "ultrafast", "-g", "60", str(cls.source)], check=True)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.folder.cleanup()

    def _frame(self, path: Path, t: float):
        import subprocess

        import numpy as np

        raw = subprocess.run(
            [self.ffmpeg, "-v", "error", "-ss", f"{t}", "-i", str(path), "-frames:v", "1",
             "-vf", "scale=320:180", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
            capture_output=True).stdout
        return np.frombuffer(raw, np.uint8).astype(int)

    def test_plan_and_frames_keep_their_time(self) -> None:
        import subprocess

        from cuvio.infrastructure.ffprobe_service import FFprobeService
        from cuvio.services.preview_proxy_service import PreviewProxyService

        media = FFprobeService().probe(self.source)
        service = PreviewProxyService(cache_root=Path(self.folder.name) / "cache")
        ranges = service.plan_ranges(media, [(12 * S, 18 * S), (61 * S, 66 * S)])
        self.assertEqual(ranges, [(10 * S, 20 * S), (55 * S, 70 * S)])
        # Presque tout le fichier utilisé : proxy complet.
        self.assertIsNone(service.plan_ranges(media, [(0, 90 * S)]))
        prepared = service.build_command(media, hardware_decode=False, ranges=ranges)
        result = subprocess.run(prepared.command, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr[-300:])
        prepared.temporary.replace(prepared.destination)
        service.register_range_proxy(media, 30, 1, ranges, prepared.destination)
        for t in (11.0, 19.5, 56.3, 69.0):
            diff = abs(self._frame(self.source, t) - self._frame(prepared.destination, t)).mean()
            self.assertLess(diff, 2.0, t)
        self.assertEqual(
            service.cached_range_proxy(media, 30, 1, [(13 * S, 17 * S)]), prepared.destination)
        self.assertIsNone(service.cached_range_proxy(media, 30, 1, [(30 * S, 31 * S)]))
        self.assertIsNone(service.cached_proxy(media, 30, 1))  # analyses : jamais partiel

    def test_engine_prepares_only_used_ranges_and_follows_edits(self) -> None:
        from cuvio.core.models import Project
        from cuvio.infrastructure.ffprobe_service import FFprobeService
        from cuvio.infrastructure.live_playback_backend import LivePlaybackEngine
        from cuvio.services.preview_proxy_service import PreviewProxyService

        media = FFprobeService().probe(self.source)
        service = PreviewProxyService(cache_root=Path(self.folder.name) / "cache2")
        engine = LivePlaybackEngine(proxy_service=service)
        started = []
        engine._proxy_pool.start = started.append  # noqa: SLF001 - pas de thread
        project = Project()
        project.settings.fps_numerator, project.settings.fps_denominator = 30, 1
        project.media[media.id] = media
        project.timeline.clips.append(TimelineClip(
            id="c", media_id=media.id, timeline_start_us=0,
            source_in_us=30 * S, source_out_us=40 * S))
        engine.set_project(project)
        self.assertEqual(len(started), 1)
        worker = started[0]
        self.assertEqual(worker.ranges, [(25 * S, 45 * S)])
        worker.run()
        self.app.processEvents()
        self.assertIn(media.id, engine._proxy_paths)
        self.assertIn(".ranges.", engine._proxy_paths[media.id])
        # Le clip est rallongé au-delà du passage préparé : proxy abandonné,
        # nouveau passage demandé.
        project.timeline.clips[0].source_out_us = 60 * S
        engine.refresh_timeline()
        self.assertNotIn(media.id, engine._proxy_paths)
        self.assertEqual(started[-1].ranges, [(25 * S, 65 * S)])
        engine.shutdown() if hasattr(engine, "shutdown") else None


class ZoomPercentTests(_Base):
    def test_alternating_zoom_uses_the_chosen_percent(self) -> None:
        c = self.controller([(0, 1), (1, 2), (2, 3)], 500_000)
        self.assertTrue(c.apply_alternating_zoom(percent=130))
        self.assertEqual([cl.scale_percent for cl in c.project.timeline.clips],
                         [100.0, 130.0, 100.0])

    def test_panel_sends_the_percent(self) -> None:
        from cuvio.ui.clip_effects_panel import ClipEffectsPanel

        panel = ClipEffectsPanel()
        received = []
        panel.alternateZoomRequested.connect(lambda *a: received.append(a))
        panel.alternate_zoom_percent.setCurrentIndex(5)
        panel.alternate_zoom_button.click()
        self.assertEqual(received, [("normal", 135.0)])
