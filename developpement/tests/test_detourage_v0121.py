"""Détourage plus précis et plus rapide (V0.12.1)."""

from __future__ import annotations

import builtins
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cuvio.core.models import TimelineClip

S = 1_000_000


class ModelTests(unittest.TestCase):
    def test_modnet_bundled_with_licence(self) -> None:
        from cuvio.services.segmentation_models import MODNET_FILE, _model_path

        self.assertGreater(_model_path(MODNET_FILE).stat().st_size, 20_000_000)
        self.assertTrue(_model_path("LICENSE_MODNET.txt").is_file())

    def test_input_size_multiple_of_32(self) -> None:
        from cuvio.services.segmentation_models import modnet_input_size

        self.assertEqual(modnet_input_size(960, 540, 288), (512, 288))
        self.assertEqual(modnet_input_size(960, 540, 384), (672, 384))
        self.assertEqual(modnet_input_size(540, 960, 288), (288, 512))

    def test_fallback_to_light_model_without_onnxruntime(self) -> None:
        from cuvio.services import segmentation_models as sm

        real_import = builtins.__import__

        def no_ort(name, *args, **kwargs):
            if name == "onnxruntime":
                raise ImportError("absent")
            return real_import(name, *args, **kwargs)

        with mock.patch.object(builtins, "__import__", no_ort):
            segmenter = sm.open_segmenter(960, 540)
        self.assertIsInstance(segmenter, sm.SelfieSegmenter)
        self.assertIsInstance(sm.open_segmenter(960, 540, fast=True), sm.SelfieSegmenter)

    def test_modnet_runs_on_cpu(self) -> None:
        try:
            import cv2
            import numpy as np
            import onnxruntime  # noqa: F401
        except ImportError:
            self.skipTest("ONNX Runtime absent")
        from cuvio.services.segmentation_models import ModnetSegmenter

        segmenter = ModnetSegmenter(960, 540, allow_gpu=False)
        self.assertEqual(segmenter.device, "cpu")
        rgb = np.zeros((540, 960, 3), np.uint8)
        segmenter.warm_up(cv2, np, rgb)
        mask, low = segmenter.mask(cv2, np, rgb, None)
        self.assertEqual(mask.shape, (540, 960))
        self.assertEqual(low.shape, (288, 512))

    def test_small_stray_blobs_removed(self) -> None:
        import cv2
        import numpy as np

        from cuvio.engines.ai.segmentation import keep_main_subjects

        p = np.zeros((288, 512), np.float32)
        p[60:280, 150:330] = 1.0     # personne
        p[20:30, 450:460] = 1.0      # tache isolée
        cleaned = keep_main_subjects(cv2, np, p)
        self.assertGreater(cleaned[150, 240], 0.99)
        self.assertLess(cleaned[25, 455], 0.01)
        p[60:280, 360:470] = 1.0     # deuxième personne : gardée
        self.assertGreater(keep_main_subjects(cv2, np, p)[150, 400], 0.99)


class ServiceTests(unittest.TestCase):
    def _media(self):
        from cuvio.core.models.media import MediaAsset

        return MediaAsset.from_dict({
            "id": "m", "source_path": __file__, "filename": "v.mp4",
            "duration_us": 9 * S, "width": 3840, "height": 2160, "video_codec": "hevc",
            "fps_numerator": 30, "fps_denominator": 1, "has_video": True,
        })

    def test_fast_and_precise_masks_are_cached_apart(self) -> None:
        from cuvio.services.subject_cutout_service import SubjectCutoutService

        service = SubjectCutoutService(cache_root=Path(tempfile.gettempdir()))
        media = self._media()
        self.assertNotEqual(service.cache_key(media, 0, S), service.cache_key(media, 0, S, True))

    def test_previous_version_masks_still_readable(self) -> None:
        from cuvio.services.subject_cutout_service import SubjectCutoutService

        with tempfile.TemporaryDirectory() as folder:
            service = SubjectCutoutService(cache_root=Path(folder))
            service.mask_path("ab").write_bytes(b"x" * 600)
            service.meta_path("ab").write_text(json.dumps(
                {"cache_version": "cutdeck-detourage-v1", "start_us": 0}), encoding="utf-8")
            self.assertTrue(service.has_analysis("ab"))

    def test_4k_decoded_and_reduced_by_the_card(self) -> None:
        from cuvio.services.hardware_profile import HardwareProfile, set_profile_for_tests
        from cuvio.services.subject_cutout_service import SubjectCutoutService
        from cuvio.services.analysis_source import AnalysisInput

        service = SubjectCutoutService(cache_root=Path(tempfile.gettempdir()))
        media = self._media()
        set_profile_for_tests(HardwareProfile(scale_backend="cuda", scale_codecs=["hevc"]))
        try:
            card = service._card_path(media)  # noqa: SLF001
            self.assertEqual(card[0], "cuda")
            command = service._decode_command(  # noqa: SLF001
                media, AnalysisInput(media.source_path, True, False), 0, S, 960, 540,
                card=card, hardware=False)
            text = " ".join(command)
            self.assertIn("-hwaccel cuda", text)
            self.assertIn("scale_cuda=w=960:h=540", text)
            self.assertIn("format=rgb24,showinfo", text)
            media.rotation = 90
            self.assertIsNone(service._card_path(media))  # noqa: SLF001
        finally:
            set_profile_for_tests(None)


class PanelTests(unittest.TestCase):
    def test_quality_choice_is_sent(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        QApplication.instance() or QApplication([])
        from cuvio.controllers.app_controller import AppController
        from cuvio.core.models.media import MediaAsset
        from cuvio.ui.ai_panel import AIPanelWidget

        playback = mock.MagicMock()
        playback.timeline_position_us = 0
        controller = AppController(playback)
        controller.project.media["m"] = MediaAsset.from_dict({
            "id": "m", "source_path": __file__, "filename": "v.mp4", "duration_us": 9 * S,
            "width": 1920, "height": 1080, "has_video": True})
        controller.project.timeline.clips.append(TimelineClip(
            id="c", media_id="m", timeline_start_us=0, source_in_us=0, source_out_us=3 * S))
        panel = AIPanelWidget()
        panel.set_selection(controller.project, ["c"])
        sent = []
        panel.cutoutAnalysisRequested.connect(lambda *a: sent.append(a))
        panel.cutout_apply.click()
        panel.cutout_quality.setCurrentIndex(panel.cutout_quality.findData("rapide"))
        panel.cutout_apply.click()
        self.assertEqual([item[1]["fast"] for item in sent], [False, True])
        panel.set_cutout_running("c")
        panel._cutout_started -= 10  # noqa: SLF001 - 10 s écoulées
        panel.set_cutout_progress(52)
        self.assertIn("restantes", panel.cutout_status.text())


if __name__ == "__main__":
    unittest.main()
