"""Performance contracts of the live preview graph (V0.4.7.4).

The checks are structural (deterministic on any machine): they guarantee that
the expensive per-frame work removed in V0.4.7.4 does not come back.
Measured on the reference 2-core machine with a 12 Mpx photo + title:
Plein 1920x1080 25 -> 220 i/s, Auto 305 -> 2 900 i/s, 1st image 250 -> 65 ms.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from cuvio.core.keyframes import PropertyKeyframe
from cuvio.core.models import Project
from cuvio.core.models.media import MediaAsset
from cuvio.engines.export_engine import ExportEngine, export_profiles
from cuvio.engines.render_plan import overlay_filter, rgb_overlay_graph
from cuvio.engines.timeline_engine import TimelineEngine
from cuvio.infrastructure.ffmpeg_tools import FFmpegTools
from cuvio.services.live_preview_service import LivePreviewService
from cuvio.services.still_preview_cache import StillPreviewCache


def _photo(path: str = "/media/photo.jpg") -> MediaAsset:
    return MediaAsset(
        id="photo", source_path=path, filename="photo.jpg",
        duration_us=3_600_000_000, width=4032, height=3024, fps_numerator=30,
        media_kind="image",
    )


def _project(media: MediaAsset, *, title: bool = True) -> tuple[Project, object]:
    project = Project()
    project.settings.fps_numerator = 30
    project.media[media.id] = media
    engine = TimelineEngine(project.timeline)
    clip = engine.insert_media(media, 0, clip_duration_us=3_000_000)
    if title:
        engine.insert_title("Titre", 0, 3_000_000)
    return project, clip


def _clip_line(graph: str) -> str:
    return next(line for line in graph.split(";\n") if "loop=" in line)


class StillImageGraphTests(unittest.TestCase):
    def setUp(self) -> None:
        self.service = LivePreviewService()

    def graph(self, project: Project, divisor: int | None = 1) -> str:
        self.service.set_resolution_divisor(divisor)
        return self.service._build_video_filter_script(
            project, self.service.preview_settings(project)
        )

    def test_static_still_is_fully_prepared_before_loop(self) -> None:
        project, clip = _project(_photo())
        clip.scale_percent = 80.0
        clip.rotation_degrees = 5.0
        clip.opacity_percent = 70.0
        line = _clip_line(self.graph(project))
        head, _, tail = line.partition("loop=")
        self.assertIn("force_original_aspect_ratio=decrease", head)
        self.assertIn("rotate=", head)
        self.assertIn("colorchannelmixer=aa=", head)
        for per_frame in ("scale=", "rotate=", "colorchannelmixer", "zoompan"):
            self.assertNotIn(per_frame, tail, per_frame)

    def test_animated_still_keeps_per_frame_processing(self) -> None:
        project, clip = _project(_photo())
        clip.property_keyframes["rotation_degrees"] = [
            PropertyKeyframe(0, 0.0), PropertyKeyframe(2_000_000, 20.0),
        ]
        line = _clip_line(self.graph(project))
        _, _, tail = line.partition("loop=")
        self.assertIn("rotate=", tail)

    def test_preview_overlays_blend_in_rgb(self) -> None:
        project, _ = _project(_photo())
        graph = self.graph(project, None)
        overlays = [line for line in graph.split(";\n") if "]overlay" in line]
        self.assertTrue(overlays)
        for line in overlays:
            self.assertIn("overlay=format=rgb", line)
        self.assertIn("format=rgba[vbase]", graph)

    def test_export_still_is_prepared_before_loop(self) -> None:
        project, clip = _project(_photo(), title=False)
        clip.scale_percent = 120.0
        engine = ExportEngine()
        graph = engine._build_filter_script(project, export_profiles(project)[0])
        line = _clip_line(graph)
        head, _, tail = line.partition("loop=")
        self.assertIn("force_original_aspect_ratio=decrease", head)
        self.assertNotIn("scale=", tail)


class OverlayExpressionTests(unittest.TestCase):
    def test_constant_position_is_evaluated_once(self) -> None:
        self.assertIn("eval=init", overlay_filter("a", "b", "c", "12.000", "-4.5"))

    def test_animated_position_is_evaluated_per_frame(self) -> None:
        self.assertIn("eval=frame", overlay_filter("a", "b", "c", "if(lt(t,1),0,5)", "0"))
        self.assertIn("eval=frame", overlay_filter("a", "b", "c", "0", "n*2"))

    def test_rgb_rewrite_keeps_explicit_formats(self) -> None:
        graph = "[a][b]overlay=x=0[c];\n[c][d]overlay[e];\n[e][f]overlay=format=yuv444:x=0[g]"
        rewritten = rgb_overlay_graph(graph)
        self.assertIn("[a][b]overlay=format=rgb:x=0[c]", rewritten)
        self.assertIn("[c][d]overlay=format=rgb[e]", rewritten)
        self.assertIn("overlay=format=yuv444:x=0[g]", rewritten)


@unittest.skipUnless(FFmpegTools.locate().ffmpeg, "FFmpeg requis")
class StillPreviewCacheTests(unittest.TestCase):
    def test_cached_copy_has_exact_size_and_is_reused(self) -> None:
        ffmpeg = FFmpegTools.locate().ffmpeg
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "photo.png"
            subprocess.run(
                [ffmpeg, "-loglevel", "error", "-f", "lavfi", "-i",
                 "testsrc2=s=1600x1200", "-frames:v", "1", str(source)],
                check=True,
            )
            media = _photo(str(source))
            media.width, media.height = 1600, 1200
            cache = StillPreviewCache(ffmpeg, Path(directory) / "cache")
            first = cache.scaled_source(media, 640, 480)
            self.assertIsNotNone(first)
            probe = subprocess.run(
                [ffmpeg, "-hide_banner", "-i", str(first)],
                capture_output=True, text=True,
            ).stderr
            self.assertIn("640x480", probe)
            mtime = first.stat().st_mtime_ns
            self.assertEqual(cache.scaled_source(media, 640, 480), first)
            self.assertEqual(first.stat().st_mtime_ns, mtime)
            # Same size as the source: no copy needed.
            self.assertIsNone(cache.scaled_source(media, 1600, 1200))

    def test_missing_source_falls_back(self) -> None:
        cache = StillPreviewCache(FFmpegTools.locate().ffmpeg, Path(tempfile.gettempdir()) / "cd-none")
        self.assertIsNone(cache.scaled_source(_photo("/nope/absent.jpg"), 640, 480))


@unittest.skipUnless(
    os.environ.get("QT_QPA_PLATFORM") == "offscreen" or os.name == "nt",
    "Interface Qt hors écran requise",
)
class MonitorTextureTests(unittest.TestCase):
    def test_title_textures_are_premultiplied_for_fast_drawing(self) -> None:
        from PySide6.QtGui import QImage
        from PySide6.QtWidgets import QApplication

        from cuvio.ui.video_monitor import FrameCanvas

        QApplication.instance() or QApplication([])
        project = Project()
        TimelineEngine(project.timeline).insert_title("Titre", 0, 2_000_000)
        canvas = FrameCanvas()
        canvas.set_context(project, None, 0)
        loaded = canvas._title_image(project.timeline.title_clips[0])
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded[0].format(), QImage.Format.Format_ARGB32_Premultiplied)


if __name__ == "__main__":
    unittest.main()
