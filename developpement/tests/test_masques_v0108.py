"""V0.10.8 : masques (formes, bord adouci, inversion, ajouter / retirer)."""

from __future__ import annotations

import shutil
import subprocess
import unittest

import numpy as np

from cuvio.core.layers import ClipMask
from cuvio.core.models import TimelineClip
from cuvio.core.models.timeline import Timeline
from cuvio.engines.layer_filters import apply_clip_frame_style
from cuvio.engines.timeline_engine import TimelineEngine

S = 1_000_000


def _ffmpeg() -> str | None:
    try:
        from cuvio.infrastructure.ffmpeg_tools import FFmpegTools

        return FFmpegTools.locate().ffmpeg
    except Exception:  # noqa: BLE001
        return shutil.which("ffmpeg")


def _clip() -> TimelineClip:
    return TimelineClip(id="c", media_id="m", timeline_start_us=0, source_in_us=0,
                        source_out_us=4 * S)


class ModelTests(unittest.TestCase):
    def test_round_trip_and_clamp(self) -> None:
        clip = _clip()
        self.assertNotIn("masks", clip.to_dict())
        mask = ClipMask.create("ellipse", 0.1, 0.2, 0.3, 0.4)
        mask.invert, mask.mode, mask.feather_percent = True, "subtract", 12.0
        clip.masks.append(mask)
        copy = TimelineClip.from_dict(clip.to_dict())
        self.assertEqual(copy.masks, clip.masks)
        self.assertTrue(copy.has_frame_style)
        bad = ClipMask.from_dict({"shape": "étoile", "w": -3, "feather_percent": 900,
                                  "mode": "x"})
        self.assertEqual((bad.shape, bad.w, bad.feather_percent, bad.mode),
                         ("ellipse", 0.01, 50.0, "add"))

    def test_split_keeps_masks(self) -> None:
        timeline = Timeline()
        clip = _clip()
        clip.masks.append(ClipMask.create("rect", 0, 0, 0.5, 0.5))
        timeline.clips.append(clip)
        left, right = TimelineEngine(timeline).split_clip("c", 2 * S)
        self.assertEqual(len(right.masks), 1)
        self.assertIsNot(left.masks[0], right.masks[0])


@unittest.skipUnless(_ffmpeg(), "FFmpeg absent")
class RenderTests(unittest.TestCase):
    W, H = 200, 100

    def _alpha(self, masks) -> np.ndarray:
        clip = _clip()
        clip.masks = masks
        graph: list[str] = []
        chain = apply_clip_frame_style(graph, ["[0:v]format=rgba"], clip,
                                       width=self.W, height=self.H, namespace="m", fps=25)
        graph.append(",".join(chain) + ",format=rgba[vout]")
        result = subprocess.run(
            [_ffmpeg(), "-v", "error", "-f", "lavfi", "-i",
             f"color=c=red:s={self.W}x{self.H}:r=25:d=0.12",
             "-filter_complex", ";".join(graph), "-map", "[vout]",
             "-f", "rawvideo", "-pix_fmt", "rgba", "-"],
            capture_output=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode()[-600:])
        frames = np.frombuffer(result.stdout, np.uint8).reshape(-1, self.H, self.W, 4)
        self.assertEqual(len(frames), 3)
        return frames[-1, ..., 3].astype(float) / 255

    def test_rect_keeps_inside_only(self) -> None:
        mask = ClipMask.create("rect", 0.25, 0.25, 0.5, 0.5)
        mask.feather_percent = 0.0
        a = self._alpha([mask])
        self.assertAlmostEqual(a[50, 100], 1.0, places=2)
        self.assertAlmostEqual(a[5, 5], 0.0, places=2)
        # Bord net à x = 50 (±1 px d'anticrénelage).
        self.assertAlmostEqual(a[50, 48], 0.0, places=2)
        self.assertAlmostEqual(a[50, 52], 1.0, places=2)

    def test_invert_and_feather(self) -> None:
        mask = ClipMask.create("ellipse", 0.25, 0.25, 0.5, 0.5)
        mask.invert, mask.feather_percent = True, 20.0  # 20 px de fondu
        a = self._alpha([mask])
        self.assertAlmostEqual(a[50, 100], 0.0, places=2)
        self.assertAlmostEqual(a[2, 2], 1.0, places=2)
        # Sur le bord : moitié.
        self.assertAlmostEqual(a[50, 50], 0.5, delta=0.06)
        self.assertTrue(0.05 < a[50, 45] < 0.95)

    def test_add_and_subtract_combine_in_order(self) -> None:
        left = ClipMask.create("rect", 0.0, 0.0, 0.5, 1.0)
        right = ClipMask.create("rect", 0.5, 0.0, 0.5, 1.0)
        hole = ClipMask.create("rect", 0.4, 0.4, 0.2, 0.2)
        hole.mode = "subtract"
        for item in (left, right, hole):
            item.feather_percent = 0.0
        a = self._alpha([left, right, hole])
        self.assertAlmostEqual(a[10, 20], 1.0, places=2)
        self.assertAlmostEqual(a[10, 180], 1.0, places=2)
        self.assertAlmostEqual(a[50, 100], 0.0, places=2)

    def test_first_mask_subtract_starts_from_full_image(self) -> None:
        hole = ClipMask.create("ellipse", 0.4, 0.3, 0.2, 0.4)
        hole.mode, hole.feather_percent = "subtract", 0.0
        a = self._alpha([hole])
        self.assertAlmostEqual(a[5, 5], 1.0, places=2)
        self.assertAlmostEqual(a[50, 100], 0.0, places=2)


if __name__ == "__main__":
    unittest.main()
