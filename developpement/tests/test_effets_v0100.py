"""V0.10.0 : pile d'effets par clip, effets combinés, bruitages."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from cuvio.core.clip_effects import EFFECT_CATALOG, ClipEffect
from cuvio.core.keyframes import ANIMATABLE_PROPERTY_LIMITS, PropertyKeyframe
from cuvio.core.models import Project, TimelineClip

S = 1_000_000


def _ffmpeg() -> str | None:
    try:
        from cuvio.infrastructure.ffmpeg_tools import FFmpegTools

        return FFmpegTools.locate().ffmpeg
    except Exception:  # noqa: BLE001
        return shutil.which("ffmpeg")


def _clip(**extra) -> TimelineClip:
    clip = TimelineClip(id="c", media_id="m", timeline_start_us=0, source_in_us=0,
                        source_out_us=2 * S)
    for key, value in extra.items():
        setattr(clip, key, value)
    return clip


class ModelTests(unittest.TestCase):
    def test_effects_round_trip_with_animated_amount(self) -> None:
        clip = _clip()
        effect = ClipEffect.create("vignette")
        clip.effects.append(effect)
        clip.property_keyframes[effect.property_name] = [
            PropertyKeyframe(0, 0.0, "linear"), PropertyKeyframe(S, 100.0, "linear")]
        copy = TimelineClip.from_dict(clip.to_dict())
        self.assertEqual(copy.effects, clip.effects)
        self.assertAlmostEqual(copy.property_value_at(effect.property_name, S // 2), 50.0)
        self.assertIn(effect.property_name, ANIMATABLE_PROPERTY_LIMITS)
        self.assertEqual(ANIMATABLE_PROPERTY_LIMITS[effect.property_name], (0.0, 100.0))
        self.assertNotIn(effect.property_name, list(ANIMATABLE_PROPERTY_LIMITS))

    def test_clip_without_effects_keeps_its_old_json(self) -> None:
        self.assertNotIn("effects", _clip().to_dict())

    def test_keyframes_of_a_missing_effect_are_dropped(self) -> None:
        data = _clip().to_dict()
        data["property_keyframes"]["effect:inconnu"] = [{"time_us": 0, "value": 50}]
        self.assertEqual(TimelineClip.from_dict(data).property_keyframes, {})

    def test_engine_add_move_remove(self) -> None:
        from cuvio.engines.timeline_engine import TimelineEngine

        project = Project()
        project.timeline.clips.append(_clip())
        engine = TimelineEngine(project.timeline)
        first = engine.add_clip_effect("c", "noir_blanc")
        second = engine.add_clip_effect("c", "grain")
        engine.move_clip_effect("c", second.id, -1)
        self.assertEqual([e.kind for e in project.timeline.clips[0].effects], ["grain", "noir_blanc"])
        clip = project.timeline.clips[0]
        clip.property_keyframes[first.property_name] = [PropertyKeyframe(0, 10.0, "linear")]
        engine.remove_clip_effect("c", first.id)
        self.assertNotIn(first.property_name, clip.property_keyframes)
        engine.validate()


class RenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.ffmpeg = _ffmpeg()
        if not cls.ffmpeg:
            raise unittest.SkipTest("FFmpeg introuvable")
        cls.folder = tempfile.TemporaryDirectory()
        cls.source = Path(cls.folder.name) / "mire.mp4"
        subprocess.run(
            [cls.ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=30:d=3",
             "-f", "lavfi", "-i", "sine=f=440:d=3", "-c:v", "libx264", "-preset", "ultrafast",
             "-qp", "0", "-c:a", "aac", str(cls.source)], check=True)
        from cuvio.infrastructure.ffprobe_service import FFprobeService

        cls.media = FFprobeService().probe(cls.source)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.folder.cleanup()

    def _project(self, kind: str, mode: str) -> Project:
        project = Project()
        project.settings.width, project.settings.height = 320, 180
        project.settings.fps_numerator, project.settings.fps_denominator = 30, 1
        project.media[self.media.id] = self.media
        clip = TimelineClip(id="c", media_id=self.media.id, timeline_start_us=0,
                            source_in_us=0, source_out_us=2 * S)
        effect = ClipEffect.create(kind)
        effect.amount = 50.0 if mode == "moitie" else 100.0
        clip.effects.append(effect)
        if mode == "anime":
            clip.property_keyframes[effect.property_name] = [
                PropertyKeyframe(0, 0.0, "linear"), PropertyKeyframe(S, 100.0, "linear")]
        project.timeline.clips.append(clip)
        return project

    def _export_frames(self, project: Project) -> np.ndarray:
        import dataclasses

        from cuvio.engines import export_presets as ep
        from cuvio.engines.export_engine import ExportEngine

        cpu = {"libx264": "libx264", "aac": "aac", "h264_hw": None, "hevc_hw": None}
        settings = dataclasses.replace(
            ep.build_export_settings(project, ep.ExportChoice(), cpu), crf=0, preset="ultrafast")
        output = Path(self.folder.name) / "out.mp4"
        ExportEngine().export(project, output, settings=settings)
        raw = subprocess.run(
            [self.ffmpeg, "-v", "error", "-i", str(output), "-f", "rawvideo",
             "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
        return np.frombuffer(raw, np.uint8).reshape(-1, 180, 320, 3).astype(int)

    def test_every_effect_builds_in_preview_and_export(self) -> None:
        from cuvio.services.live_preview_service import LivePreviewService

        for kind in EFFECT_CATALOG:
            for mode in ("plein", "moitie", "anime"):
                with self.subTest(kind=kind, mode=mode):
                    project = self._project(kind, mode)
                    prepared = LivePreviewService().build_video_command(
                        project, 500_000, hardware_decode=False, pixel_format="rgba")
                    result = subprocess.run(prepared.command, capture_output=True)
                    prepared.filter_script_path.unlink(missing_ok=True)
                    self.assertGreaterEqual(len(result.stdout), prepared.frame_size,
                                            result.stderr[-300:])
                    frames = self._export_frames(project)
                    self.assertGreater(len(frames), 50)

    def test_black_and_white_removes_colour(self) -> None:
        full = self._export_frames(self._project("noir_blanc", "plein"))[30]
        spread = np.abs(full - full.mean(axis=2, keepdims=True)).mean()
        self.assertLess(spread, 3.0)

    def test_animated_flash_rises_over_time(self) -> None:
        frames = self._export_frames(self._project("flash", "anime"))
        brightness = [frames[i].mean() for i in (1, 15, 29)]
        self.assertLess(brightness[0] + 40, brightness[1])
        self.assertGreater(brightness[2], 245)


class RecipeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def test_moment_de_verite_is_one_undo_step(self) -> None:
        if not _ffmpeg():
            self.skipTest("FFmpeg introuvable")
        from cuvio.controllers.app_controller import AppController
        from cuvio.core.models.media import MediaAsset

        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(
            os.environ, {"LOCALAPPDATA": folder}
        ):
            playback = mock.MagicMock()
            playback.timeline_position_us = 3 * S
            controller = AppController(playback)
            media = MediaAsset.from_dict({
                "id": "m", "source_path": str(Path(folder) / "v.mp4"), "filename": "v.mp4",
                "duration_us": 10 * S, "width": 1920, "height": 1080,
                "fps_numerator": 30, "fps_denominator": 1, "has_video": True, "has_audio": True,
            })
            controller.project.media["m"] = media
            settings = controller.project.settings
            settings.fps_numerator, settings.fps_denominator = 30, 1
            controller.project.timeline.clips.append(TimelineClip(
                id="c", media_id="m", timeline_start_us=0, source_in_us=0, source_out_us=10 * S))
            controller._attach_project()
            steps = len(controller.history._undo)
            self.assertTrue(controller.apply_effect_recipe("moment_de_verite", ["c"]))
            clip = controller.project.timeline.clips[0]
            self.assertEqual([e.kind for e in clip.effects], ["noir_blanc", "vignette"])
            scale = clip.keyframes_for("scale_percent")
            self.assertEqual([k.time_us for k in scale], [2_966_667, 3 * S, 5 * S])
            self.assertAlmostEqual(scale[1].value, 118.0)
            sounds = [c for c in controller.project.timeline.clips if c.track >= 2]
            self.assertEqual(len(sounds), 1)
            self.assertEqual(sounds[0].timeline_start_us, 3 * S)
            self.assertEqual(len(controller.history._undo), steps + 1)
            controller.undo()
            restored = controller.project.timeline
            self.assertEqual(restored.clips[0].effects, [])
            self.assertEqual(len(restored.clips), 1)

    def test_every_sound_can_be_generated(self) -> None:
        if not _ffmpeg():
            self.skipTest("FFmpeg introuvable")
        from cuvio.services.sfx_library import SOUNDS, sound_path

        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(
            os.environ, {"LOCALAPPDATA": folder}
        ):
            for key in SOUNDS:
                path = sound_path(key)
                self.assertGreater(path.stat().st_size, 10_000, key)


class PanelAndHistoryTests(unittest.TestCase):
    """V0.10.0.1 : le panneau ne crée pas de modification fantôme."""

    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def test_showing_a_clip_emits_nothing(self) -> None:
        from cuvio.ui.clip_effects_panel import ClipEffectsPanel

        panel = ClipEffectsPanel()
        emitted = []
        for signal in (panel.amountChanged, panel.enabledToggled, panel.moveRequested,
                       panel.removeRequested, panel.addRequested):
            signal.connect(lambda *args: emitted.append(args))
        clip = _clip()
        clip.effects = [ClipEffect.create("noir_blanc"), ClipEffect.create("grain")]
        panel.set_clip(clip, 0)
        panel.set_clip(None, 0)
        panel.set_clip(clip, 0)
        self.assertEqual(emitted, [])
        rows = list(panel._rows.values())
        self.assertEqual([(r.up.isEnabled(), r.down.isEnabled()) for r in rows],
                         [(False, True), (True, False)])
        rows[0].enabled.click()
        self.assertEqual(emitted, [(clip.effects[0].id, False)])

    def test_no_op_edits_leave_no_undo_step(self) -> None:
        from cuvio.controllers.app_controller import AppController

        playback = mock.MagicMock()
        playback.timeline_position_us = 0
        controller = AppController(playback)
        controller.project.timeline.clips.append(_clip())
        controller._attach_project()
        controller.add_clip_effect(["c"], "noir_blanc")
        effect = controller.project.timeline.clips[0].effects[0]
        steps = len(controller.history._undo)
        controller.update_clip_effect("c", effect.id, enabled=True)
        controller.update_clip_effect("c", effect.id, amount=effect.amount)
        controller.move_clip_effect("c", effect.id, -1)
        controller.move_clip_effect("c", effect.id, 1)
        self.assertEqual(len(controller.history._undo), steps)
        controller.undo()
        self.assertEqual(controller.project.timeline.clips[0].effects, [])


if __name__ == "__main__":
    unittest.main()
