"""V0.9.2 : courbes d'animation et un Ctrl+Z par glissement."""

from __future__ import annotations

import shutil
import subprocess
import unittest

import numpy as np

from cuvio.core.keyframes import (
    INTERPOLATION_CHOICES,
    INTERPOLATION_MODES,
    PropertyKeyframe,
    canonical_interpolation,
    interpolation_factor,
    parse_interpolation,
)
from cuvio.engines.keyframe_expression import interpolation_factor_expression
from cuvio.services.undo_manager import UndoManager


def _ffmpeg() -> str | None:
    try:
        from cuvio.infrastructure.ffmpeg_tools import FFmpegTools

        return FFmpegTools.locate().ffmpeg
    except Exception:  # noqa: BLE001
        return shutil.which("ffmpeg")


class CurveModelTests(unittest.TestCase):
    def test_modes_and_strength_parse(self) -> None:
        self.assertEqual(parse_interpolation("ease_in:90"), ("ease_in", 90))
        self.assertEqual(parse_interpolation("ease_out"), ("ease_out", 50))
        self.assertEqual(canonical_interpolation("EASE_IN:50"), "ease_in")
        self.assertEqual(canonical_interpolation("bidon"), "smooth")
        self.assertIn("ease_in_out:10", INTERPOLATION_MODES)
        self.assertNotIn("linear:10", INTERPOLATION_MODES)
        for _label, mode in INTERPOLATION_CHOICES:
            self.assertIn(mode, INTERPOLATION_MODES)

    def test_curves_shape(self) -> None:
        # accélère : en retard sur la ligne droite ; ralentit : en avance.
        self.assertLess(interpolation_factor("ease_in", 0.5), 0.5)
        self.assertGreater(interpolation_factor("ease_out", 0.5), 0.5)
        self.assertAlmostEqual(interpolation_factor("ease_in_out", 0.5), 0.5)
        self.assertLess(interpolation_factor("ease_in:90", 0.5), interpolation_factor("ease_in:25", 0.5))
        for mode in ("ease_in", "ease_out:90", "ease_in_out:5"):
            self.assertEqual(interpolation_factor(mode, 0.0), 0.0)
            self.assertAlmostEqual(interpolation_factor(mode, 1.0), 1.0)

    def test_strength_survives_save_and_copies(self) -> None:
        keyframe = PropertyKeyframe(0, 10.0, "ease_out:90")
        restored = PropertyKeyframe.from_dict(keyframe.to_dict(), "position_x")
        self.assertEqual(restored.interpolation, "ease_out:90")

    def test_ffmpeg_expressions_match_python(self) -> None:
        ffmpeg = _ffmpeg()
        if not ffmpeg:
            self.skipTest("FFmpeg introuvable")
        for comma_free in (False, True):
            for mode in ("smooth", "linear", "ease_in", "ease_out:20", "ease_in_out:90"):
                expression = interpolation_factor_expression(mode, "(X/99)", comma_free=comma_free)
                if comma_free:
                    self.assertNotIn(",", expression)
                raw = subprocess.run(
                    [ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=black:s=100x1:d=0.04",
                     "-vf", f"format=gray,geq=lum='200*({expression})'", "-frames:v", "1",
                     "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
                got = np.frombuffer(raw, np.uint8).astype(float)
                expected = np.array([200 * interpolation_factor(mode, x / 99) for x in range(100)])
                self.assertLessEqual(float(np.abs(got - expected).max()), 1.01, mode)


class UndoMergeTests(unittest.TestCase):
    def test_a_drag_is_one_undo_step(self) -> None:
        history = UndoManager()
        for step in range(8):
            history.record("Modification du titre", {"v": step}, {"v": step + 1},
                           merge_key="t", holding=True, now=step * 0.5)
        self.assertEqual(len(history._undo), 1)
        label, before = history.undo()
        self.assertEqual(before, {"v": 0})

    def test_late_commit_after_release_still_merges(self) -> None:
        history = UndoManager()
        history.record("x", {"v": 0}, {"v": 1}, merge_key="t", holding=True, now=0.0)
        history.record("x", {"v": 1}, {"v": 2}, merge_key="t", holding=False, now=0.4)
        self.assertEqual(len(history._undo), 1)

    def test_separate_clicks_stay_separate(self) -> None:
        history = UndoManager()
        history.record("x", {"v": 0}, {"v": 1}, merge_key="t", holding=False, now=0.0)
        history.record("x", {"v": 1}, {"v": 2}, merge_key="t", holding=False, now=0.3)
        self.assertEqual(len(history._undo), 2)

    def test_other_actions_are_never_merged(self) -> None:
        history = UndoManager()
        history.record("Coupe", {"v": 0}, {"v": 1}, holding=True, now=0.0)
        history.record("Coupe", {"v": 1}, {"v": 2}, holding=True, now=0.1)
        self.assertEqual(len(history._undo), 2)

    def test_drag_back_to_start_leaves_no_step(self) -> None:
        history = UndoManager()
        history.record("x", {"v": 0}, {"v": 1}, merge_key="t", holding=True, now=0.0)
        history.record("x", {"v": 1}, {"v": 0}, merge_key="t", holding=True, now=0.2)
        self.assertEqual(len(history._undo), 0)


if __name__ == "__main__":
    unittest.main()
