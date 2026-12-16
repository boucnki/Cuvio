"""V0.4.9.0 — animations de mouvement des sous-titres (entrée / sortie)."""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from cuvio.core.models import Project, SubtitleCue, SubtitleTrackSettings, SubtitleWord
from cuvio.core.subtitle_styles import SUBTITLE_STYLES, subtitle_style_definition
from cuvio.engines import subtitle_render as sr
from cuvio.services.subtitle_track_cache import animated_windows, layer_values


def _project(style_id="kinetic_blur", fps=(30, 1), size=(360, 640), effect=None,
             entry=None, exit_=None) -> Project:
    project = Project()
    project.settings.width, project.settings.height = size
    project.settings.fps_numerator, project.settings.fps_denominator = fps
    definition = subtitle_style_definition(style_id)
    for key, value in definition.track_values().items():
        setattr(project.subtitle_track, key, value)
    project.subtitle_track.style = definition.title_style()
    project.subtitle_track.burn_in = True
    if effect is not None:
        project.subtitle_track.word_effect = effect
    if entry is not None:
        project.subtitle_track.entry_animation = entry
    if exit_ is not None:
        project.subtitle_track.exit_animation = exit_
    project.subtitle_track.clamp()
    words = ["Salut", "tout", "le", "monde"]
    project.subtitles = [SubtitleCue(
        0, 1_600_000, " ".join(words),
        words=[SubtitleWord(w, i * 300_000, (i + 1) * 300_000) for i, w in enumerate(words)],
    )]
    return project


class MotionModelTests(unittest.TestCase):
    def test_settings_round_trip_and_validation(self) -> None:
        track = SubtitleTrackSettings(entry_animation="pop", exit_animation="fade_out",
                                      animation_speed_percent=150)
        again = SubtitleTrackSettings.from_dict(track.to_dict())
        self.assertEqual((again.entry_animation, again.exit_animation,
                          again.animation_speed_percent), ("pop", "fade_out", 150))
        self.assertEqual(SubtitleTrackSettings(entry_animation="typewriter").entry_animation, "none")
        self.assertEqual(SubtitleTrackSettings(exit_animation="nope").exit_animation, "none")
        self.assertEqual(SubtitleTrackSettings(animation_speed_percent=9999).animation_speed_percent, 400)
        self.assertEqual(SubtitleTrackSettings.from_dict({}).entry_animation, "none")

    def test_styles_bring_their_motion(self) -> None:
        motions = {d.style_id: d.track_values()["entry_animation"] for d in SUBTITLE_STYLES}
        self.assertEqual(motions["spin"], "spin_in")
        self.assertEqual(motions["arch"], "bounce_in")
        self.assertEqual(motions["karaoke"], "none")
        self.assertGreaterEqual(sum(value != "none" for value in motions.values()), 12)

    def test_word_states_share_the_caption_clock(self) -> None:
        project = _project("spin", effect="karaoke")
        layers = sr.renderable_subtitle_titles(project)
        self.assertEqual(len(layers), 4)
        self.assertTrue(all(l.animation.entry.effect_id == "spin_in" for l in layers))
        self.assertEqual(layers[0]._animation_preview_offset_frames, 0)
        self.assertEqual(layers[1]._animation_preview_offset_frames, 9)  # 0.3 s at 30 i/s
        self.assertEqual({l._animation_preview_source_frames for l in layers}, {48})
        # The rotation does not restart on the second word.
        second = layers[1]
        values = layer_values(second, project, second.timeline_start_us)
        continued = layer_values(layers[0], project, second.timeline_start_us)
        self.assertAlmostEqual(values["rotation_degrees"], continued["rotation_degrees"], places=6)
        first = layer_values(layers[0], project, 0)
        self.assertGreater(abs(first["rotation_degrees"]), abs(values["rotation_degrees"]))

    def test_duration_follows_seconds_and_speed(self) -> None:
        for fps in ((30, 1), (60, 1)):
            project = _project("speed_italic", fps=fps)
            layer, = sr.renderable_subtitle_titles(project)
            frames = layer.animation.entry.duration_frames
            seconds = frames * fps[1] / fps[0]
            project.subtitle_track.animation_speed_percent = 50
            slower, = sr.renderable_subtitle_titles(project)
            self.assertAlmostEqual(
                slower.animation.entry.duration_frames * fps[1] / fps[0], seconds * 3.2, delta=0.06
            )

    def test_entry_and_exit_windows(self) -> None:
        project = _project("block", exit_="fade_out")
        layer, = sr.renderable_subtitle_titles(project)
        windows = animated_windows(layer, project)
        self.assertEqual(windows[0][0], 0)
        self.assertEqual(windows[-1][1], 1_600_000)
        middle = layer_values(layer, project, 800_000)
        self.assertEqual(middle["opacity_percent"], 100.0)
        self.assertLess(layer_values(layer, project, 0)["opacity_percent"], 50.0)
        self.assertLess(layer_values(layer, project, 1_580_000)["opacity_percent"], 50.0)

    def test_no_motion_keeps_static_layers(self) -> None:
        project = _project("karaoke", effect="none")
        layer, = sr.renderable_subtitle_titles(project)
        self.assertIsNone(layer.animation.entry)
        self.assertEqual(animated_windows(layer, project), [])


@unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg requis")
class MotionExportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def _export(self, project: Project):
        import numpy as np

        from cuvio.core.models import MediaAsset, TimelineClip
        from cuvio.engines.export_engine import ExportEngine, ExportSettings
        from cuvio.infrastructure.ffmpeg_tools import FFmpegTools
        from cuvio.services.title_texture_cache import (
            QtTitleTextureRenderer, SoftEffectsTitleRenderer, TitleTextureCache,
        )

        directory = Path(tempfile.mkdtemp())
        fps = (project.settings.fps_numerator, project.settings.fps_denominator)
        source = directory / "black.mp4"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
             f"color=c=black:s=360x640:r={fps[0]}/{fps[1]}:d=1.6", "-c:v", "libx264",
             "-pix_fmt", "yuv420p", str(source)],
            check=True,
        )
        project.media = {"m": MediaAsset(
            id="m", source_path=str(source), filename=source.name, duration_us=1_600_000,
            width=360, height=640, fps_numerator=fps[0], fps_denominator=fps[1],
            video_codec="h264", has_audio=False,
        )}
        project.timeline.clips = [TimelineClip(
            id="c", media_id="m", timeline_start_us=0, source_in_us=0,
            source_out_us=1_600_000, track=0,
        )]
        cache = TitleTextureCache(directory / "tex", SoftEffectsTitleRenderer(QtTitleTextureRenderer()))
        engine = ExportEngine(FFmpegTools.locate(), cache)
        engine.subtitle_track_cache.root = directory / "tracks"
        settings = ExportSettings(
            key="t", label="t", description="", width=360, height=640,
            fps_numerator=fps[0], fps_denominator=fps[1], audio_sample_rate=48_000,
            preset="ultrafast", crf=12,
        )
        output = directory / "out.mp4"
        engine.export(project, output, settings=settings)
        raw = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", str(output), "-f", "rawvideo", "-pix_fmt", "gray", "-"],
            capture_output=True, check=True,
        ).stdout
        frames = np.frombuffer(raw, np.uint8).reshape(-1, 640, 360)
        return engine, frames

    def test_whip_moves_like_the_player(self) -> None:
        import numpy as np

        project = _project("kinetic_blur", effect="none")
        engine, frames = self._export(project)
        layer, = sr.renderable_subtitle_titles(project)
        band = engine.subtitle_track_cache.band_for(engine._subtitle_track_video)
        self.assertLess(band["height"], 640 * 0.6)
        end_frame = layer.animation.entry.duration_frames
        centers = []
        for index in range(0, end_frame + 4):
            ys, xs = np.nonzero(frames[index] > 90)
            values = layer_values(layer, project, round(index * 1_000_000 / 30))
            if not len(xs):
                continue
            ink_center = (xs.min() + xs.max()) / 2
            expected = 180 + values["position_x"]
            if values["opacity_percent"] > 60 and values["directional_blur_px"] < 2:
                self.assertLessEqual(abs(ink_center - expected), 6, (index, ink_center, expected))
            centers.append(ink_center)
        self.assertGreater(len(set(round(c) for c in centers)), 3)  # it really moved
        # After the entry: static and centred.
        ys, xs = np.nonzero(frames[end_frame + 6] > 90)
        self.assertLessEqual(abs((xs.min() + xs.max()) / 2 - 180), 3)

    def test_spin_and_karaoke_together(self) -> None:
        import numpy as np

        project = _project("spin", effect="karaoke")
        engine, frames = self._export(project)
        band = engine.subtitle_track_cache.band_for(engine._subtitle_track_video)
        self.assertIsNotNone(band)
        early = frames[6] > 40
        settled = frames[20] > 90
        self.assertTrue(early.any() and settled.any())
        self.assertFalse(np.array_equal(early, settled))
        self.assertGreater(int(np.abs(frames[20].astype(int) - frames[40]).max()), 30)  # pill moved


class GalleryMotionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_controls_follow_the_track(self) -> None:
        from unittest import mock

        from cuvio.controllers.app_controller import AppController
        from cuvio.ui.subtitle_style_gallery import SubtitleStyleGallery

        playback = mock.MagicMock()
        playback.timeline_position_us = 0
        controller = AppController(playback)
        gallery = SubtitleStyleGallery()
        gallery.trackChangeRequested.connect(controller.set_subtitle_track_settings)
        gallery.set_project(controller.project)
        gallery._buttons["spin"].click()
        gallery.set_project(controller.project)
        self.assertEqual(gallery.entry_combo.currentData(), "spin_in")
        gallery.exit_combo.setCurrentIndex(gallery.exit_combo.findData("zoom_out"))
        gallery.speed_input.setValue(200)
        track = controller.project.subtitle_track
        self.assertEqual((track.exit_animation, track.animation_speed_percent), ("zoom_out", 200))
        controller.undo()
        self.assertEqual(controller.project.subtitle_track.animation_speed_percent, 100)


if __name__ == "__main__":
    unittest.main()
