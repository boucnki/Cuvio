"""V0.10.4 : pack Pro (fond flou, looks, fuite de lumière, Ken Burns, zoom sur
le visage, flou de mouvement, censure)."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cuvio.core.clip_effects import EFFECT_CATALOG, EFFECT_GROUPS, ClipEffect
from cuvio.core.models import TimelineClip
from cuvio.services.face_point import FaceBox

S = 1_000_000


def _ffmpeg() -> str | None:
    try:
        from cuvio.infrastructure.ffmpeg_tools import FFmpegTools

        return FFmpegTools.locate().ffmpeg
    except Exception:  # noqa: BLE001
        return shutil.which("ffmpeg")


class CatalogTests(unittest.TestCase):
    def test_groups_and_params(self) -> None:
        self.assertTrue(all(spec.group in EFFECT_GROUPS for spec in EFFECT_CATALOG.values()))
        for kind in ("fond_flou", "look_cine", "look_pastel", "fuite_lumiere",
                     "flou_mouvement", "censure_zone", "zoom_point"):
            self.assertIn(kind, EFFECT_CATALOG)
        self.assertFalse(EFFECT_CATALOG["fond_flou"].animatable)
        effect = ClipEffect.create("censure_zone")
        effect.params = {"x": 0.1, "y": 0.2, "w": 0.3, "h": 0.4}
        self.assertEqual(ClipEffect.from_dict(effect.to_dict()), effect)
        self.assertNotIn("params", ClipEffect.create("flou").to_dict())


class PanelMenuTests(unittest.TestCase):
    def test_submenus_survive_and_add_effects(self) -> None:
        import gc

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        QApplication.instance() or QApplication([])
        from cuvio.ui.clip_effects_panel import ClipEffectsPanel

        panel = ClipEffectsPanel()
        gc.collect()
        groups = panel.add_button.menu().actions()
        self.assertEqual([a.text() for a in groups], list(EFFECT_GROUPS))
        received = []
        panel.addRequested.connect(received.append)
        looks = groups[1].menu()
        self.assertIsNotNone(looks)
        looks.actions()[2].trigger()
        self.assertEqual(received, ["look_cine"])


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

    def controller(self, clips, position_us: int = S):
        """clips : liste de (début s, fin s, id du média)."""

        from cuvio.controllers.app_controller import AppController
        from cuvio.core.models.media import MediaAsset

        playback = mock.MagicMock()
        playback.timeline_position_us = position_us
        controller = AppController(playback)
        common = {"source_path": str(Path(self.folder.name) / "x.mp4"), "duration_us": 60 * S,
                  "fps_numerator": 30, "fps_denominator": 1, "has_video": True,
                  "has_audio": True}
        controller.project.media["h"] = MediaAsset.from_dict(
            {"id": "h", "filename": "h.mp4", "width": 1920, "height": 1080, **common})
        controller.project.media["v"] = MediaAsset.from_dict(
            {"id": "v", "filename": "v.mp4", "width": 1080, "height": 1920, **common})
        controller.project.media["p"] = MediaAsset.from_dict(
            {"id": "p", "filename": "p.jpg", "width": 4000, "height": 3000,
             "media_kind": "image", **{**common, "has_audio": False}})
        settings = controller.project.settings
        settings.width, settings.height = 1920, 1080
        settings.fps_numerator, settings.fps_denominator = 30, 1
        for index, (start, end, media) in enumerate(clips):
            controller.project.timeline.clips.append(TimelineClip(
                id=f"c{index}", media_id=media, timeline_start_us=int(start * S),
                source_in_us=0, source_out_us=int((end - start) * S)))
        controller._attach_project()
        return controller


class QuickActionTests(_Base):
    def test_background_blur_only_where_bars(self) -> None:
        c = self.controller([(0, 2, "h"), (2, 4, "v"), (4, 6, "v")])
        c.add_clip_effect(["c2"], "noir_blanc")
        self.assertTrue(c.apply_background_blur())
        kinds = [[e.kind for e in clip.effects] for clip in c.project.timeline.clips]
        self.assertEqual(kinds, [[], ["fond_flou"], ["fond_flou", "noir_blanc"]])
        self.assertFalse(c.apply_background_blur())  # déjà fait partout
        c.undo()
        self.assertEqual([[e.kind for e in clip.effects] for clip in c.project.timeline.clips],
                         [[], [], ["noir_blanc"]])

    def test_ken_burns_on_photos_alternates(self) -> None:
        c = self.controller([(0, 3, "p"), (3, 6, "p"), (6, 8, "h")])
        if not c.project.media["p"].is_image:
            self.skipTest("média image non reconnu")
        self.assertTrue(c.apply_ken_burns_to_photos())
        first, second, video = c.project.timeline.clips
        self.assertEqual(video.effects, [])
        # V0.10.5 : zoom vers un point dont le centre glisse (pas de bord noir).
        e1, e2 = first.effects[0], second.effects[0]
        self.assertEqual((e1.kind, e2.kind), ("zoom_point", "zoom_point"))
        self.assertGreater(e1.params["cx"], 0.5)
        self.assertLess(e2.params["cx"], 0.5)
        points = first.keyframes_for(e1.property_name)
        self.assertEqual((points[0].time_us, points[-1].time_us), (0, first.duration_us))
        self.assertAlmostEqual(points[-1].value, 44.0)


class FaceTests(_Base):
    def test_zoom_on_face_uses_the_face_centre(self) -> None:
        c = self.controller([(0, 6, "h")])
        with mock.patch.object(type(c), "_face_at", return_value=FaceBox(0.2, 0.1, 0.1, 0.2)):
            self.assertTrue(c.apply_effect_recipe("zoom_visage", ["c0"], with_sound=False))
        effect = c.project.timeline.clips[0].effects[0]
        self.assertEqual(effect.kind, "zoom_point")
        self.assertAlmostEqual(effect.params["cx"], 0.25)
        self.assertAlmostEqual(effect.params["cy"], 0.2)

    def test_zoom_on_face_without_face_is_refused(self) -> None:
        c = self.controller([(0, 6, "h")])
        errors: list[str] = []
        c.errorOccurred.connect(errors.append)
        with mock.patch.object(type(c), "_face_at", return_value=None):
            self.assertFalse(c.apply_effect_recipe("zoom_visage", ["c0"]))
        self.assertIn("visage", errors[-1])
        self.assertEqual(c.project.timeline.clips[0].effects, [])

    def test_censor_bips_mutes_and_hides_the_face(self) -> None:
        c = self.controller([(0, 6, "h")])
        with mock.patch.object(type(c), "_face_at", return_value=FaceBox(0.4, 0.2, 0.1, 0.2)):
            self.assertTrue(c.apply_effect_recipe("censure", ["c0"], duration_us=700_000))
        clip = c.project.timeline.clips[0]
        bip = [cl for cl in c.project.timeline.clips if cl.id != "c0"][0]
        self.assertEqual((bip.timeline_start_us, bip.duration_us), (S, 700_000))
        self.assertAlmostEqual(clip.property_value_at("volume_db", 1_300_000), -60.0)
        self.assertAlmostEqual(clip.property_value_at("volume_db", 2 * S), 0.0)
        zone = clip.effects[0]
        self.assertEqual(zone.kind, "censure_zone")
        self.assertAlmostEqual(clip.property_value_at(zone.property_name, 1_300_000), 100.0)
        self.assertAlmostEqual(clip.property_value_at(zone.property_name, 2 * S), 0.0)
        self.assertLess(zone.params["x"], 0.4)  # zone agrandie autour du visage

    def test_censor_without_face_is_audio_only(self) -> None:
        c = self.controller([(0, 6, "h")])
        with mock.patch.object(type(c), "_face_at", return_value=None):
            self.assertTrue(c.apply_effect_recipe("censure", ["c0"]))
        self.assertEqual(c.project.timeline.clips[0].effects, [])


class MotionBlurTests(_Base):
    def test_blur_follows_the_fast_zoom(self) -> None:
        c = self.controller([(0, 6, "h")])
        self.assertTrue(c.apply_effect_recipe("zoom_brutal", ["c0"], motion_blur=True))
        clip = c.project.timeline.clips[0]
        blur = next(e for e in clip.effects if e.kind == "flou_mouvement")
        value = lambda t: clip.property_value_at(blur.property_name, t)  # noqa: E731
        self.assertAlmostEqual(value(S), 100.0)           # saut d'entrée
        self.assertAlmostEqual(value(1_600_000), 0.0)     # plan tenu : net
        self.assertAlmostEqual(value(2_200_000), 100.0)   # saut de sortie
        c.undo()
        self.assertEqual(c.project.timeline.clips[0].effects, [])

    def test_slow_zoom_gets_no_blur(self) -> None:
        c = self.controller([(0, 6, "h")])
        self.assertTrue(c.apply_effect_recipe("zoom_progressif", ["c0"], motion_blur=True))
        self.assertEqual(c.project.timeline.clips[0].effects, [])


if __name__ == "__main__":
    unittest.main()
