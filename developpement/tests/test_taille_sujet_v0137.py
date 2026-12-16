"""V0.13.7 : taille de tous les sous-titres au glisser, sujet détouré sélectionnable."""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

from cuvio.core.models import MediaAsset, Project, SubtitleCue, TimelineClip
from cuvio.core.subtitle_styles import subtitle_style_definition
from cuvio.engines.timeline_engine import TimelineEngine
from cuvio.infrastructure.ffmpeg_tools import FFmpegTools
from cuvio.services import subject_bounds
from cuvio.ui.video_monitor import FrameCanvas

S = 1_000_000


def _mouse(kind, point, button=Qt.MouseButton.LeftButton, buttons=Qt.MouseButton.LeftButton):
    return QMouseEvent(kind, point, point, button, buttons, Qt.KeyboardModifier.NoModifier)


def _drag(canvas: FrameCanvas, start: QPointF, end: QPointF) -> None:
    canvas.mousePressEvent(_mouse(QEvent.Type.MouseButtonPress, start))
    canvas.mouseMoveEvent(_mouse(QEvent.Type.MouseMove, end, Qt.MouseButton.NoButton))
    canvas.mouseReleaseEvent(
        _mouse(QEvent.Type.MouseButtonRelease, end, Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton)
    )


class SubtitleSizeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def _project(self) -> Project:
        project = Project()
        project.settings.width, project.settings.height = 1920, 1080
        project.subtitle_track.burn_in = True
        for key, value in subtitle_style_definition("clean").track_values().items():
            setattr(project.subtitle_track, key, value)
        project.subtitle_track.clamp()
        project.subtitles = [
            SubtitleCue(0, 2 * S, "Bonjour tout le monde"),
            SubtitleCue(2 * S, 4 * S, "Voici le deuxième"),
            SubtitleCue(4 * S, 6 * S, "Et celui-ci a sa taille",
                        look={"style": {"font_size_px": 40.0}}),
        ]
        return project

    def test_corner_handle_changes_every_subtitle(self) -> None:
        project = self._project()
        before = project.subtitle_track.style.font_size_px
        canvas = FrameCanvas()
        canvas.resize(960, 540)
        canvas.set_frame(bytes(480 * 270 * 3), 480, 270)
        canvas.set_context(project, None, S, title_id=None)
        canvas._subtitle_id = project.subtitles[0].id
        geometry = canvas._overlay_geometry()
        self.assertIsNotNone(geometry)
        self.assertEqual(geometry["kind"], "subtitle")
        corner = geometry["corners"][2]
        self.assertEqual(canvas._hit_handle(corner, geometry), "bottom_right")
        center = geometry["center"]
        end = QPointF(center.x() + (corner.x() - center.x()) * 1.5,
                      center.y() + (corner.y() - center.y()) * 1.5)
        commits: list[dict] = []
        canvas.subtitlePositionCommitted.connect(lambda _i, values: commits.append(values))
        _drag(canvas, corner, end)
        self.assertTrue(commits)
        size = commits[-1]["font_size_px"]
        self.assertAlmostEqual(size / before, 1.5, delta=0.08)

    def test_size_is_bounded_like_the_size_field(self) -> None:
        project = self._project()
        canvas = FrameCanvas()
        canvas.set_context(project, None, S, title_id=None)
        reference = float(subtitle_style_definition("clean").style.get("font_size_px", 60))
        self.assertAlmostEqual(canvas._subtitle_size_after_drag(5000.0), reference * 2.5)
        self.assertAlmostEqual(canvas._subtitle_size_after_drag(1.0), reference * 0.4)

    def test_controller_applies_to_all_and_scales_own_sizes(self) -> None:
        from cuvio.controllers.app_controller import AppController

        controller = AppController.__new__(AppController)
        controller.project = self._project()
        controller._direct_edit_clip_id = "subtitle:x"
        before = controller.project.subtitle_track.style.font_size_px
        controller._apply_direct_subtitle_position({"font_size_px": before * 1.5})
        self.assertAlmostEqual(controller.project.subtitle_track.style.font_size_px, before * 1.5)
        own = controller.project.subtitles[2].look["style"]["font_size_px"]
        self.assertAlmostEqual(own, 60.0, places=1)  # 40 × 1,5
        self.assertNotIn("style", controller.project.subtitles[0].look or {})


def _have_ffmpeg() -> str | None:
    try:
        path = FFmpegTools.locate().ffmpeg
    except Exception:  # noqa: BLE001
        path = ""
    return path or shutil.which("ffmpeg")


@unittest.skipUnless(_have_ffmpeg(), "FFmpeg est requis")
class DetouredSubjectTests(unittest.TestCase):
    """Fond vert 320 x 180 ; sujet = rectangle de 80 x 100 px décentré à droite."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls.directory = Path(tempfile.mkdtemp())
        cls.video = cls.directory / "fond_vert.mp4"
        ffmpeg = _have_ffmpeg()
        command = [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=0x00b140:s=320x180:r=10:d=2",
            "-vf", "drawbox=x=200:y=40:w=80:h=100:color=0xc89678:t=fill",
            "-pix_fmt", "yuv420p", "-c:v", "libx264", "-crf", "12", str(cls.video),
        ]
        subprocess.run(command, check=True)

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.directory, ignore_errors=True)

    def _project(self, chroma: bool) -> tuple[Project, TimelineClip, MediaAsset]:
        project = Project()
        project.settings.width, project.settings.height = 1920, 1080
        media = MediaAsset(id="m", source_path=str(self.video), filename="fond_vert.mp4",
                           duration_us=2 * S, width=320, height=180, fps_numerator=10, has_video=True)
        project.media["m"] = media
        clip = TimelineClip(id="c", media_id="m", timeline_start_us=0, source_in_us=0,
                            source_out_us=2 * S)
        clip.chroma_enabled = chroma
        project.timeline.clips.append(clip)
        return project, clip, media

    def test_bounds_surround_the_subject(self) -> None:
        _project, clip, media = self._project(True)
        left, top, right, bottom = subject_bounds.compute_bounds(
            clip, str(self.video), 320, 180)
        self.assertAlmostEqual(left, 200 / 320, delta=0.03)
        self.assertAlmostEqual(right, 280 / 320, delta=0.03)
        self.assertAlmostEqual(top, 40 / 180, delta=0.04)
        self.assertAlmostEqual(bottom, 140 / 180, delta=0.04)

    def test_crop_remaps_the_box(self) -> None:
        _project, clip, _media = self._project(True)
        clip.crop_left_percent = 50.0
        box = subject_bounds.crop_to_clip((0.625, 0.22, 0.875, 0.78), clip)
        self.assertAlmostEqual(box[0], 0.25)
        self.assertAlmostEqual(box[2], 0.75)
        clip.crop_left_percent = 90.0
        self.assertIsNone(subject_bounds.crop_to_clip((0.625, 0.22, 0.875, 0.78), clip))

    def _computed_canvas(self, chroma: bool):
        project, clip, media = self._project(chroma)
        if chroma:
            key = subject_bounds.bounds_key(clip, media)
            subject_bounds._CACHE[key] = subject_bounds.compute_bounds(
                clip, str(self.video), 320, 180)
        canvas = FrameCanvas()
        canvas.resize(960, 540)
        canvas.set_frame(bytes(480 * 270 * 3), 480, 270)
        canvas.set_context(project, clip.id, S)
        return canvas, project, clip

    def test_selection_box_is_the_subject_not_the_frame(self) -> None:
        plain, _p, _c = self._computed_canvas(False)
        keyed, _p, _c = self._computed_canvas(True)
        full = plain._overlay_geometry()
        box = keyed._overlay_geometry()
        self.assertIsNotNone(full)
        self.assertIsNotNone(box)
        self.assertLess(box["polygon"].boundingRect().width(),
                        full["polygon"].boundingRect().width() * 0.4)
        # Le sujet est à droite du centre.
        self.assertGreater(box["pivot"].x(), box["center"].x() + 20)
        self.assertEqual(plain._overlay_geometry()["pivot"], plain._overlay_geometry()["center"])

    def test_scaling_by_a_corner_keeps_the_subject_in_place(self) -> None:
        canvas, project, clip = self._computed_canvas(True)
        geometry = canvas._overlay_geometry()
        pivot_before = QPointF(geometry["pivot"])
        corner = geometry["corners"][2]
        end = QPointF(pivot_before.x() + (corner.x() - pivot_before.x()) * 1.8,
                      pivot_before.y() + (corner.y() - pivot_before.y()) * 1.8)
        commits: list[dict] = []
        canvas.transformCommitted.connect(lambda _i, values: commits.append(values))
        _drag(canvas, corner, end)
        self.assertTrue(commits)
        values = commits[-1]
        self.assertAlmostEqual(values["scale_percent"], 180.0, delta=8.0)
        clip.scale_percent = values["scale_percent"]
        clip.position_x = values["position_x"]
        clip.position_y = values["position_y"]
        pivot_after = canvas._overlay_geometry()["pivot"]
        self.assertAlmostEqual(pivot_after.x(), pivot_before.x(), delta=1.5)
        self.assertAlmostEqual(pivot_after.y(), pivot_before.y(), delta=1.5)

    def test_without_green_screen_scaling_is_unchanged(self) -> None:
        canvas, project, clip = self._computed_canvas(False)
        geometry = canvas._overlay_geometry()
        corner = geometry["corners"][2]
        center = geometry["center"]
        end = QPointF(center.x() + (corner.x() - center.x()) * 1.5,
                      center.y() + (corner.y() - center.y()) * 1.5)
        commits: list[dict] = []
        canvas.transformCommitted.connect(lambda _i, values: commits.append(values))
        _drag(canvas, corner, end)
        self.assertNotIn("position_x", commits[-1])
        self.assertAlmostEqual(commits[-1]["scale_percent"], 150.0, delta=6.0)


if __name__ == "__main__":
    unittest.main()
