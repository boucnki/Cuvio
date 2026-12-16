"""V0.10.1 : famille Zooms, effets Punch, lueur, tremblement, repère timeline."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cuvio.core.effect_recipes import RECIPES, recipes_by_family, resolve_moment
from cuvio.core.keyframes import PropertyKeyframe, property_value_at
from cuvio.core.models import TimelineClip

S = 1_000_000


def _ffmpeg_available() -> bool:
    try:
        from cuvio.infrastructure.ffmpeg_tools import FFmpegTools

        return bool(FFmpegTools.locate().ffmpeg)
    except Exception:  # noqa: BLE001
        return bool(shutil.which("ffmpeg"))


class HoldBoundaryTests(unittest.TestCase):
    def test_value_at_a_keyframe_is_that_keyframe(self) -> None:
        # Un saut « maintenu » (zoom brutal) doit valoir sa nouvelle valeur
        # dès son image-clé : avant V0.10.1, l'export restait à 100 %.
        points = [PropertyKeyframe(0, 100.0, "hold"), PropertyKeyframe(S, 135.0, "hold"),
                  PropertyKeyframe(2 * S, 100.0, "hold")]
        self.assertEqual(property_value_at(points, S - 1, fallback=0), 100.0)
        self.assertEqual(property_value_at(points, S, fallback=0), 135.0)
        self.assertEqual(property_value_at(points, 2 * S, fallback=0), 100.0)
        clip = TimelineClip(id="c", media_id="m", timeline_start_us=0, source_in_us=0,
                            source_out_us=3 * S)
        clip.property_keyframes["scale_percent"] = points
        scales = {k.time_us: k.scale_percent for k in clip.transform_keyframes}
        self.assertEqual(scales[S], 135.0)

    def test_smooth_curves_are_unchanged_at_keyframes(self) -> None:
        points = [PropertyKeyframe(0, 0.0, "smooth"), PropertyKeyframe(S, 50.0, "linear"),
                  PropertyKeyframe(2 * S, 10.0, "linear")]
        self.assertEqual(property_value_at(points, S, fallback=0), 50.0)
        self.assertAlmostEqual(property_value_at(points, S // 2, fallback=0), 25.0)


class RecipeCatalogTests(unittest.TestCase):
    def test_families_and_moments(self) -> None:
        families = recipes_by_family()
        self.assertGreaterEqual(len(families["zoom"]), 6)
        self.assertEqual(
            {r.key for r in families["punch"]},
            {"moment_de_verite", "punch_in", "impact", "dun_dun_dun", "photo_souvenir",
             "secousse", "flash_blanc", "zoom_dramatique"},   # V0.17.3
        )
        frame = 33_333
        kw = dict(start=S, end=3 * S, frame=frame, release_us=250_000)
        self.assertEqual(resolve_moment("+0.45", **kw), S + 14 * frame)
        self.assertEqual(resolve_moment("p0.5", **kw), S + 30 * frame)
        self.assertEqual(resolve_moment("avant", **kw), S - frame)
        for recipe in RECIPES.values():
            for point in (*recipe.zoom, *recipe.rotation,
                          *(p for c in recipe.effects for p in c.points)):
                resolve_moment(point.at, **kw)  # aucun moment inconnu


class RecipeApplicationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def _controller(self, folder: str):
        from cuvio.controllers.app_controller import AppController
        from cuvio.core.models.media import MediaAsset

        playback = mock.MagicMock()
        playback.timeline_position_us = 3 * S
        controller = AppController(playback)
        controller.project.media["m"] = MediaAsset.from_dict({
            "id": "m", "source_path": str(Path(folder) / "v.mp4"), "filename": "v.mp4",
            "duration_us": 10 * S, "width": 1920, "height": 1080,
            "fps_numerator": 30, "fps_denominator": 1, "has_video": True, "has_audio": True,
        })
        settings = controller.project.settings
        settings.fps_numerator, settings.fps_denominator = 30, 1
        controller.project.timeline.clips.append(TimelineClip(
            id="c", media_id="m", timeline_start_us=0, source_in_us=0, source_out_us=10 * S))
        controller._attach_project()
        return controller

    def test_every_recipe_applies_and_undoes_in_one_step(self) -> None:
        if not _ffmpeg_available():
            self.skipTest("FFmpeg introuvable")
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(
            os.environ, {"LOCALAPPDATA": folder}
        ):
            for key, recipe in RECIPES.items():
                if recipe.beats or recipe.face_anchor:
                    continue  # testés sur une vraie musique / un vrai visage
                with self.subTest(recipe=key):
                    controller = self._controller(folder)
                    errors: list[str] = []
                    controller.errorOccurred.connect(errors.append)
                    original = controller.project.to_dict()["timeline"]
                    self.assertTrue(controller.apply_effect_recipe(key, ["c"]), errors)
                    timeline = controller.project.timeline
                    sounds = [c for c in timeline.clips if c.track >= 2]
                    self.assertEqual(len(sounds), 1 if recipe.sound else 0)
                    if recipe.freeze:
                        frozen = [c for c in timeline.clips if c.is_freeze_frame]
                        self.assertEqual(len(frozen), 1)
                        self.assertEqual(frozen[0].timeline_start_us, 3 * S)
                        self.assertEqual(
                            [e.kind for e in frozen[0].effects],
                            [curve.kind for curve in recipe.effects])
                    else:
                        clip = timeline.clips[0]
                        self.assertTrue(
                            clip.property_changes_over_time("scale_percent")
                            or clip.effects
                            or clip.property_changes_over_time("volume_db")
                        )
                    controller.undo()
                    self.assertEqual(controller.project.to_dict()["timeline"], original)

    def test_zoom_brutal_jumps_on_its_frame(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            controller = self._controller(folder)
            controller.apply_effect_recipe("zoom_brutal", ["c"])
            clip = controller.project.timeline.clips[0]
            self.assertAlmostEqual(clip.property_value_at("scale_percent", 3 * S - 1), 100.0)
            self.assertAlmostEqual(clip.property_value_at("scale_percent", 3 * S), 135.0)
            self.assertAlmostEqual(clip.property_value_at("scale_percent", 4_200_000), 100.0)

    def test_intensity_scales_zoom(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            controller = self._controller(folder)
            controller.apply_effect_recipe("zoom_brutal", ["c"], intensity="leger")
            clip = controller.project.timeline.clips[0]
            self.assertAlmostEqual(clip.property_value_at("scale_percent", 3 * S), 121.0)


class PanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def test_buttons_emit_shared_settings(self) -> None:
        from cuvio.ui.clip_effects_panel import ClipEffectsPanel

        panel = ClipEffectsPanel()
        self.assertEqual(set(panel.recipe_buttons), set(RECIPES))
        received = []
        panel.recipeRequested.connect(lambda *args: received.append(args))
        panel.recipe_buttons["impact"].click()
        self.assertEqual(received[-1], ("impact", "normal", 0, True, "auto", False, 115.0))
        panel.recipe_intensity.setCurrentIndex(2)
        panel.recipe_duration.setValue(1.5)
        panel.recipe_sound.setChecked(False)
        panel.recipe_buttons["zoom_rebond"].click()
        self.assertEqual(received[-1], ("zoom_rebond", "fort", 1_500_000, False, "auto", False, 115.0))


class ShakeAndGlowTests(unittest.TestCase):
    def test_shake_is_gentle_at_low_amount(self) -> None:
        from cuvio.core.clip_effects import ClipEffect
        from cuvio.engines.clip_effect_filters import SHAKE_CURVE, SHAKE_MAX_MARGIN, apply_clip_effects

        clip = TimelineClip(id="c", media_id="m", timeline_start_us=0, source_in_us=0,
                            source_out_us=2 * S)
        effect = ClipEffect.create("tremblement")
        effect.amount = 4.0
        clip.effects.append(effect)
        chain = apply_clip_effects([], ["null"], clip, out_width=1920, out_height=1080, namespace="t")
        margin = SHAKE_MAX_MARGIN * 0.04 ** SHAKE_CURVE
        self.assertLess(margin * 1080, 0.5)  # moins d'un demi-pixel en 1080p
        self.assertIn("sin(", ",".join(chain))

    def test_glow_keeps_the_original_on_top(self) -> None:
        from cuvio.core.clip_effects import ClipEffect
        from cuvio.engines.clip_effect_filters import apply_clip_effects

        clip = TimelineClip(id="c", media_id="m", timeline_start_us=0, source_in_us=0,
                            source_out_us=2 * S)
        effect = ClipEffect.create("halo")
        clip.effects.append(effect)
        graph: list[str] = []
        chain = apply_clip_effects(graph, ["null"], clip, out_width=640, out_height=360, namespace="g")
        self.assertTrue(chain[0].startswith("[gfx0_hb][gfx0_hg]blend"))


if __name__ == "__main__":
    unittest.main()
