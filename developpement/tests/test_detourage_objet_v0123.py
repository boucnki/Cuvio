"""Détourage d'un objet ou d'une zone choisis au rectangle (V0.12.3)."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cuvio.core.models import TimelineClip

S = 1_000_000


class CropTests(unittest.TestCase):
    def test_crop_around_box_with_margin_and_minimum(self) -> None:
        from cuvio.services.segmentation_models import object_crop

        self.assertEqual(object_crop((400, 200, 100, 100), 960, 540), (370, 170, 530, 330))
        left, top, right, bottom = object_crop((5, 5, 10, 10), 960, 540)
        self.assertEqual((left, top), (0, 0))
        self.assertGreaterEqual(right - left, 48)
        self.assertEqual(object_crop((900, 500, 100, 100), 960, 540)[2:], (960, 540))


class SamTests(unittest.TestCase):
    def test_models_bundled_with_licence(self) -> None:
        from cuvio.services.segmentation_models import (
            SAM_DECODER_FILE, SAM_ENCODER_FILE, _model_path)

        self.assertGreater(_model_path(SAM_ENCODER_FILE).stat().st_size, 20_000_000)
        self.assertGreater(_model_path(SAM_DECODER_FILE).stat().st_size, 10_000_000)
        self.assertTrue(_model_path("LICENSE_SAM.txt").is_file())

    def test_box_object_is_cut_and_follows_the_box(self) -> None:
        try:
            import cv2
            import numpy as np
            import onnxruntime  # noqa: F401
        except ImportError:
            self.skipTest("ONNX Runtime absent")
        from cuvio.services.segmentation_models import SamObjectSegmenter

        image = np.full((270, 480, 3), 40, np.uint8)
        cv2.circle(image, (240, 135), 50, (230, 200, 30), -1)        # l'objet
        cv2.rectangle(image, (20, 20), (90, 90), (230, 200, 30), -1)  # même couleur, hors cadre
        box = (180 / 480, 75 / 270, 120 / 480, 120 / 270)
        segmenter = SamObjectSegmenter(480, 270, lambda _t: box, allow_gpu=False)
        segmenter.warm_up(cv2, np, image)
        mask, probability = segmenter.mask(cv2, np, image, None, time_us=0)
        self.assertEqual(mask.shape, (270, 480))
        self.assertGreater(mask[135, 240], 200)   # centre de l'objet
        self.assertLess(mask[55, 55], 30)         # autre forme, hors du rectangle
        self.assertLess(mask[135, 400], 30)       # fond
        # Image sautée (processeur) : masque décalé comme le rectangle.
        segmenter.box_at = lambda _t: (box[0] + 20 / 480, box[1], box[2], box[3])
        segmenter.stride, segmenter._count = 2, 1  # noqa: SLF001
        moved, _ = segmenter.mask(cv2, np, image, probability, time_us=1)
        self.assertGreater(moved[135, 260], 200)


class ServiceTests(unittest.TestCase):
    def test_object_masks_cached_by_rectangle(self) -> None:
        from cuvio.core.models.media import MediaAsset
        from cuvio.services.subject_cutout_service import SubjectCutoutService

        media = MediaAsset.from_dict({"id": "m", "source_path": __file__, "filename": "v.mp4",
                                      "duration_us": 9 * S, "width": 640, "height": 360,
                                      "has_video": True})
        service = SubjectCutoutService(cache_root=Path(tempfile.gettempdir()))
        a = service.cache_key(media, 0, S, target={"rect": (0.1, 0.1, 0.2, 0.2), "ref_us": 0})
        b = service.cache_key(media, 0, S, target={"rect": (0.3, 0.1, 0.2, 0.2), "ref_us": 0})
        self.assertNotEqual(a, b)
        self.assertNotEqual(a, service.cache_key(media, 0, S))


class PanelTests(unittest.TestCase):
    def test_object_choice_sent_with_request(self) -> None:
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
        panel.cutout_target.setCurrentIndex(panel.cutout_target.findData("objet"))
        self.assertIn("Dessiner", panel.cutout_apply.text())
        panel.cutout_apply.click()
        self.assertEqual(sent[-1][1]["target"], "objet")
        panel.set_cutout_drawing()
        self.assertIn("rectangle", panel.cutout_status.text())


if __name__ == "__main__":
    unittest.main()
