"""Détourage de personne (V0.12.0)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cuvio.core.models import TimelineClip

S = 1_000_000


def _app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


class SlotTests(unittest.TestCase):
    def test_slots_follow_real_frame_times(self) -> None:
        from cuvio.engines.ai.segmentation import fill_slots, slot_of, slot_rate

        self.assertEqual(slot_rate(30), 60)
        self.assertEqual(slot_rate(29.97), 60)
        self.assertEqual(slot_rate(120), 120)
        self.assertEqual(slot_rate(0), 60)
        # Cadence variable (téléphone ~30,05 i/s) : chaque image garde sa case,
        # même après une minute (pas de dérive).
        times = [i / 30.05 for i in range(1803)]
        slots = fill_slots(times, 60)
        for index in (0, 1, 900, 1802):
            self.assertEqual(slots[slot_of(times[index], 60)], index)

    def test_model_and_mask_sizes(self) -> None:
        from cuvio.engines.ai.segmentation import mask_size, model_for

        self.assertEqual(model_for(1920, 1080)[0], "selfie_segmentation_landscape.tflite")
        self.assertEqual(model_for(1080, 1920)[0], "selfie_segmentation.tflite")
        self.assertEqual(mask_size(3840, 2160), (960, 540))
        self.assertEqual(mask_size(1080, 1920), (540, 960))
        self.assertEqual(mask_size(640, 360), (640, 360))

    def test_models_are_bundled_with_licence(self) -> None:
        from cuvio.services.subject_cutout_service import model_path

        for name in ("selfie_segmentation.tflite", "selfie_segmentation_landscape.tflite",
                     "LICENSE_SELFIE_SEGMENTATION.txt"):
            self.assertTrue(model_path(name).is_file(), name)


class ClipModelTests(unittest.TestCase):
    def test_round_trip_and_clamp(self) -> None:
        clip = TimelineClip(id="c", media_id="m", timeline_start_us=0, source_in_us=0,
                            source_out_us=S)
        self.assertNotIn("subject_mode", clip.to_dict())
        clip.subject_mode, clip.subject_key = "flou", "ab12"
        clip.subject_blur, clip.subject_softness = 140.0, -3.0
        clip.subject_color = "#ABCDEF"
        clip.clamp_layer()
        again = TimelineClip.from_dict(clip.to_dict())
        self.assertEqual((again.subject_mode, again.subject_key), ("flou", "ab12"))
        self.assertEqual((again.subject_blur, again.subject_softness), (100.0, 0.0))
        bad = TimelineClip.from_dict({**clip.to_dict(), "subject_mode": "nimporte"})
        self.assertEqual(bad.subject_mode, "")

    def test_transparent_keeps_alpha_and_no_grouping(self) -> None:
        from cuvio.core.models.media import MediaAsset
        from cuvio.engines.layer_filters import clip_keeps_alpha

        media = MediaAsset.from_dict({"id": "m", "source_path": "/v.mp4", "filename": "v.mp4",
                                      "duration_us": 9 * S, "width": 640, "height": 360,
                                      "has_video": True})
        clip = TimelineClip(id="c", media_id="m", timeline_start_us=0, source_in_us=0,
                            source_out_us=S, subject_mode="transparent", subject_key="ab")
        self.assertTrue(clip_keeps_alpha(clip, media))
        clip.subject_mode = "flou"
        self.assertFalse(clip_keeps_alpha(clip, media))


@unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg absent")
class SyncTests(unittest.TestCase):
    """Le masque de la case k doit tomber sur l'image de la source au même temps."""

    def test_mask_follows_source_time_after_seek(self) -> None:
        import numpy as np

        from cuvio.services.subject_cutout_service import SubjectCutoutService

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            service = SubjectCutoutService(cache_root=root)
            key = "ab" * 20
            rate, width, height = 60, 320, 180
            # Masque de la case k : une bande blanche verticale en x = k.
            frames = []
            for k in range(6 * rate):
                frame = np.zeros((height, width), np.uint8)
                x = (k * 3) % (width - 8)
                frame[:, x:x + 6] = 255
                frames.append(frame.tobytes())
            subprocess.run(
                ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "gray",
                 "-s", f"{width}x{height}", "-r", str(rate), "-i", "-",
                 "-c:v", "libx264", "-preset", "veryfast", "-crf", "1", "-g", str(rate),
                 "-pix_fmt", "yuvj420p", str(service.mask_path(key))],
                input=b"".join(frames), check=True)
            service.meta_path(key).write_text(json.dumps({
                "cache_version": "cutdeck-detourage-v1", "start_us": 500_000,
                "end_us": 6_500_000, "rate": rate, "width": width, "height": height,
                "frames": 180, "slots": len(frames), "subject_percent": 2.0,
            }), encoding="utf-8")
            clip = TimelineClip(id="c", media_id="m", timeline_start_us=0,
                                source_in_us=2 * S, source_out_us=4 * S,
                                subject_mode="transparent", subject_key=key,
                                subject_softness=0.0)
            media = mock.MagicMock(is_image=False)
            seek_us = 2_400_000
            graph: list[str] = []
            head = service.cutout_head(graph, "[0:v]", clip, media,
                                       seek_start_us=seek_us, name="t")
            graph.append(f"{head}alphaextract,format=gray[o]")
            raw = subprocess.run(
                ["ffmpeg", "-v", "error", "-ss", f"{seek_us / S:.6f}", "-f", "lavfi",
                 "-i", "testsrc2=s=640x360:r=30:d=7",
                 "-filter_complex", ";".join(graph), "-map", "[o]", "-frames:v", "12",
                 "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                capture_output=True, check=True).stdout
            alpha = np.frombuffer(raw, np.uint8).reshape(-1, 360, 640)
            self.assertEqual(len(alpha), 12)
            for index, image in enumerate(alpha):
                source_time = seek_us / S + index / 30
                slot = round((source_time - 0.5) * rate)
                expected = ((slot * 3) % (width - 8)) * 2 + 6  # centre de la bande, x2
                found = float(np.nonzero(image[180] > 127)[0].mean())
                self.assertLess(abs(found - expected), 3.0, (index, found, expected))


def _person_video(folder: Path) -> Path | None:
    try:
        import skimage.data

        photo = Path(skimage.data.__file__).parent / "astronaut.png"
    except Exception:  # noqa: BLE001
        return None
    if not photo.exists() or not shutil.which("ffmpeg"):
        return None
    path = folder / "personne.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=2",
         "-loop", "1", "-i", str(photo), "-filter_complex",
         "[1:v]scale=220:220,format=rgba[p];[0:v][p]overlay=x='60+t*80':y=140:shortest=1,"
         "format=yuv420p", "-c:v", "libx264", "-preset", "ultrafast", str(path)], check=True)
    return path


class AnalysisTests(unittest.TestCase):
    def test_real_person_is_cut_out(self) -> None:
        try:
            import cv2  # noqa: F401
        except ImportError:
            self.skipTest("OpenCV absent")
        from cuvio.infrastructure.ffprobe_service import FFprobeService
        from cuvio.services.subject_cutout_service import SubjectCutoutService

        with tempfile.TemporaryDirectory() as folder:
            video = _person_video(Path(folder))
            if video is None:
                self.skipTest("photo de test absente")
            media = FFprobeService().probe(video)
            service = SubjectCutoutService(cache_root=Path(folder) / "cache")
            clip = TimelineClip(id="c", media_id=media.id, timeline_start_us=0,
                                source_in_us=0, source_out_us=2 * S)
            progress: list[int] = []
            key, meta = service.analyze(media, clip, progress=progress.append)
            self.assertTrue(service.mask_path(key).is_file())
            self.assertEqual(meta["frames"], 60)
            self.assertEqual(meta["rate"], 60)
            self.assertGreaterEqual(meta["slots"], 118)
            # La personne fait ~20 % de l'image ; le fond (mire) n'est pas gardé.
            self.assertGreater(meta["subject_percent"], 8.0)
            self.assertLess(meta["subject_percent"], 40.0)
            self.assertEqual(progress[-1], 100)
            # Deuxième demande : servie par le cache.
            self.assertEqual(service.analyze(media, clip)[0], key)


class ControllerTests(unittest.TestCase):
    def _controller(self):
        from cuvio.controllers.app_controller import AppController
        from cuvio.core.models.media import MediaAsset

        playback = mock.MagicMock()
        playback.timeline_position_us = 0
        controller = AppController(playback)
        controller.project.media["m"] = MediaAsset.from_dict({
            "id": "m", "source_path": "/tmp/v.mp4", "filename": "v.mp4",
            "duration_us": 9 * S, "width": 1920, "height": 1080,
            "fps_numerator": 30, "fps_denominator": 1, "has_video": True,
        })
        controller.project.timeline.clips.append(TimelineClip(
            id="c", media_id="m", timeline_start_us=0, source_in_us=0, source_out_us=3 * S))
        controller._attach_project()  # noqa: SLF001
        return controller

    def test_apply_change_remove_and_undo(self) -> None:
        _app()
        controller = self._controller()
        clip = lambda: controller.project.timeline.clips[0]  # noqa: E731
        self.assertFalse(controller.set_subject_cutout("c", {"subject_mode": "flou"}))
        self.assertTrue(controller.set_subject_cutout(
            "c", {"subject_mode": "flou", "subject_blur": 70.0}, key="abc"))
        self.assertEqual((clip().subject_mode, clip().subject_key, clip().subject_blur),
                         ("flou", "abc", 70.0))
        self.assertTrue(controller.set_subject_cutout("c", {"subject_mode": "couleur"}))
        self.assertTrue(controller.set_subject_cutout("c", {"subject_mode": ""}))
        self.assertEqual(clip().subject_key, "abc")  # masques gardés pour la suite
        controller.undo()
        self.assertEqual(clip().subject_mode, "couleur")

    def test_panel_values_and_states(self) -> None:
        _app()
        from cuvio.ui.ai_panel import AIPanelWidget as AIPanel

        controller = self._controller()
        controller.project.media["m"].source_path = __file__  # « en ligne »
        panel = AIPanel()
        panel.set_selection(controller.project, ["c"])
        self.assertTrue(panel.cutout_apply.isEnabled())
        self.assertTrue(panel.cutout_remove.isHidden())
        requests = []
        panel.cutoutAnalysisRequested.connect(lambda *a: requests.append(a))
        panel.cutout_mode.setCurrentIndex(panel.cutout_mode.findData("transparent"))
        panel.cutout_apply.click()
        self.assertEqual(requests[0][0], "c")
        self.assertEqual(requests[0][1]["subject_mode"], "transparent")
        controller.set_subject_cutout("c", {"subject_mode": "couleur"}, key="abc")
        panel.set_selection(controller.project, ["c"])
        self.assertEqual(panel.cutout_mode.currentData(), "couleur")
        self.assertFalse(panel.cutout_remove.isHidden())
        self.assertTrue(panel.cutout_apply.isHidden())
        changes = []
        panel.cutoutChangeRequested.connect(lambda *a: changes.append(a))
        panel.cutout_mode.setCurrentIndex(panel.cutout_mode.findData("flou"))
        self.assertEqual(changes[-1], ("c", {"subject_mode": "flou"}))


if __name__ == "__main__":
    unittest.main()
