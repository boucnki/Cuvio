"""V0.13.3.1 : couleur automatique visible, effets combinés visibles dans
« Effets du clip »."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from cuvio.core.models import TimelineClip  # noqa: E402
from cuvio.core.models.media import MediaAsset  # noqa: E402

S = 1_000_000


def _app():
    return QApplication.instance() or QApplication([])


def _flat_warm_frame(width: int = 192, height: int = 108) -> np.ndarray:
    """Image « vlog en intérieur » : noirs levés, blancs ternes, mur gris
    jauni par la lampe, visage et pull colorés."""

    y, x = np.mgrid[0:height, 0:width] / np.array([height, width])[:, None, None]
    wall = 0.08 + 0.9 * x                       # dégradé gris du mur
    image = np.stack([wall + 0.05, wall, wall - 0.06], axis=-1)
    image[(y < 0.25) & (x > 0.55) & (x < 0.85)] = [0.03, 0.025, 0.02]   # cheveux
    face = (x - 0.7) ** 2 + (y - 0.45) ** 2 < 0.04
    image[face] = [0.78, 0.55, 0.45]
    sweater = y > 0.75
    image[sweater] = np.stack([0.30 + 0.2 * x[sweater], 0.42 + 0.0 * x[sweater],
                               0.55 + 0.0 * x[sweater]], axis=-1)
    # Contraste écrasé : 8 % à 84 %.
    image = 0.08 + np.clip(image, 0, 1) * 0.76
    return np.clip(image, 0, 1).astype(np.float32)


def _luma(rgb):
    return rgb[..., 0] * 0.2126 + rgb[..., 1] * 0.7152 + rgb[..., 2] * 0.0722


class AutoColorTests(unittest.TestCase):
    def test_flat_warm_image_gets_a_real_correction(self) -> None:
        from cuvio.services.auto_color_service import analyze_rgb_frames, simulate_color

        frame = _flat_warm_frame()
        data = (frame * 255).round().astype(np.uint8).tobytes() * 5
        result = analyze_rgb_frames(data, width=192, height=108)
        values = result.values()
        self.assertGreater(values["contrast_percent"], 10.0)
        corrected = simulate_color(frame, values)
        low, high = np.percentile(_luma(corrected), [1, 99])
        self.assertLess(low, 0.07)
        self.assertGreater(high, 0.92)
        wall = (slice(5, 60), slice(10, 80))
        before = frame[wall].reshape(-1, 3).mean(axis=0)
        after = corrected[wall].reshape(-1, 3).mean(axis=0)
        self.assertLess(abs(after[0] - after[2]), abs(before[0] - before[2]) * 0.8)

    def test_well_exposed_neutral_image_is_left_almost_alone(self) -> None:
        from cuvio.services.auto_color_service import analyze_rgb_frames

        ramp = np.linspace(0.03, 0.96, 192, dtype=np.float32)
        frame = np.repeat(np.repeat(ramp[None, :, None], 108, axis=0), 3, axis=2)
        result = analyze_rgb_frames((frame * 255).round().astype(np.uint8).tobytes() * 5,
                                    width=192, height=108).values()
        self.assertLess(abs(result["contrast_percent"]), 6.0)
        self.assertLess(abs(result["exposure_ev"]), 0.2)
        self.assertLess(abs(result["temperature_percent"]), 2.0)

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg absent")
    def test_simulation_matches_the_real_render(self) -> None:
        """La simulation numpy suit le vrai filtre ``eq`` de Cuvio."""

        from types import SimpleNamespace

        from cuvio.engines.visual_effects import color_filters
        from cuvio.services.auto_color_service import simulate_color

        folder = Path(tempfile.mkdtemp(prefix="cuvio-couleur-"))
        try:
            frame = (_flat_warm_frame(160, 90) * 255).round().astype(np.uint8)
            raw = folder / "f.rgb"
            raw.write_bytes(frame.tobytes())
            video = folder / "f.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
                            "-s", "160x90", "-i", str(raw), "-vf",
                            "scale=out_color_matrix=bt709:out_range=tv",
                            "-c:v", "libx264", "-qp", "0", "-pix_fmt", "yuv444p",
                            "-color_range", "tv", "-colorspace", "bt709", str(video)],
                           check=True)

            def decode(filters: str) -> np.ndarray:
                out = subprocess.run(
                    ["ffmpeg", "-v", "error", "-i", str(video), "-vf",
                     filters + "scale=in_color_matrix=bt709:in_range=tv,format=rgb24",
                     "-frames:v", "1", "-f", "rawvideo", "pipe:1"],
                    capture_output=True, check=True).stdout
                return np.frombuffer(out, np.uint8).reshape(90, 160, 3) / 255.0

            values = {"exposure_ev": 0.4, "contrast_percent": 18.0, "shadows_percent": 10.0,
                      "saturation_percent": 100.0, "vibrance_percent": 15.0,
                      "temperature_percent": -8.0, "tint_percent": 3.0}
            clip = SimpleNamespace(color_correction_enabled=True,
                                   keyframes_for=lambda _name: [], **{
                                       name: values.get(name, default) for name, default in (
                                           ("exposure_ev", 0.0), ("contrast_percent", 0.0),
                                           ("highlights_percent", 0.0), ("shadows_percent", 0.0),
                                           ("whites_percent", 0.0), ("blacks_percent", 0.0),
                                           ("saturation_percent", 100.0),
                                           ("vibrance_percent", 0.0),
                                           ("temperature_percent", 0.0), ("tint_percent", 0.0),
                                           ("fade_percent", 0.0))})
            source = decode("")
            rendered = decode(color_filters(clip)[0] + ",")
            simulated = simulate_color(source, values)
            self.assertLess(float(np.abs(rendered - simulated).mean()), 0.02)
            self.assertGreater(float(np.abs(rendered - source).mean()), 0.03)
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def test_default_intensity_is_80(self) -> None:
        from cuvio.ui.clip_inspector_widget import ClipInspectorWidget

        _app()
        widget = ClipInspectorWidget()
        self.assertEqual(widget.color_auto_intensity_input.value(), 80.0)


class RecipeVisibilityTests(unittest.TestCase):
    def _controller(self):
        from cuvio.controllers.app_controller import AppController

        _app()
        playback = mock.MagicMock()
        playback.timeline_position_us = 2 * S
        controller = AppController(playback)
        project = controller.project
        project.media["m"] = MediaAsset.from_dict({
            "id": "m", "source_path": __file__, "filename": "v.mp4", "duration_us": 20 * S,
            "width": 1920, "height": 1080, "fps_numerator": 30, "fps_denominator": 1,
            "has_video": True, "has_audio": True})
        project.timeline.clips.append(TimelineClip(
            id="v", media_id="m", timeline_start_us=0, source_in_us=0, source_out_us=8 * S))
        return controller

    def test_punch_in_is_listed_and_can_be_removed(self) -> None:
        from cuvio.core.effect_recipes import RECIPES
        from cuvio.ui.clip_effects_panel import ClipEffectsPanel

        controller = self._controller()
        key = next(k for k, r in RECIPES.items()
                   if r.zoom and not r.effects and not r.beats and not r.freeze
                   and not r.face_anchor and not r.censor)
        self.assertTrue(controller.apply_effect_recipe(key, ["v"], with_sound=False))
        clip = controller.project.timeline.clips[0]
        self.assertEqual(clip.applied_recipes, [RECIPES[key].label])
        self.assertEqual(clip.effects, [])
        panel = ClipEffectsPanel()
        panel.set_clip(clip, 2 * S)
        self.assertTrue(panel.hint.isHidden())               # plus « Aucun effet »
        self.assertIn("zoom", panel._motion_rows)  # noqa: SLF001
        self.assertIn(RECIPES[key].label, panel.recipes_label.text())
        removed = []
        panel.animationRemoveRequested.connect(removed.append)
        panel._motion_rows["zoom"].findChildren(type(panel.add_button))[0].click()  # noqa: SLF001
        self.assertEqual(removed, ["zoom"])
        self.assertTrue(controller.remove_clip_animation("v", "zoom"))
        clip = controller.project.timeline.clips[0]
        self.assertFalse(clip.property_changes_over_time("scale_percent"))
        self.assertEqual(clip.applied_recipes, [])
        # Sauvegarde et un seul Ctrl+Z.
        controller.undo()
        clip = controller.project.timeline.clips[0]
        self.assertTrue(clip.property_changes_over_time("scale_percent"))
        self.assertEqual(TimelineClip.from_dict(clip.to_dict()).applied_recipes,
                         [RECIPES[key].label])


if __name__ == "__main__":
    unittest.main()
