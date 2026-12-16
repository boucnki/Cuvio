"""V0.8.3: suivi de sujet."""
import math
import subprocess
import tempfile
import unittest
from pathlib import Path

import numpy as np

from cuvio.engines.ai import subject_tracking as st
from cuvio.engines.keyframe_expression import property_keyframe_expression
from cuvio.core.keyframes import PropertyKeyframe


def track():
    samples = tuple(st.SubjectSample(i * 100_000, 0.1 + i * 0.01, 0.2, 0.1, 0.2) for i in range(20))
    return st.SubjectTrack("k", 500_000, samples, lost_after=True, reason="x")


class TrackTests(unittest.TestCase):
    def test_serialization_roundtrip(self):
        t = track()
        back = st.SubjectTrack.from_dict(t.to_dict())
        self.assertEqual(len(back.samples), 20)
        self.assertTrue(back.lost_after)
        self.assertAlmostEqual(back.samples[5].x, t.samples[5].x, 4)

    def test_box_interpolation_and_clamp(self):
        t = track()
        self.assertAlmostEqual(t.box_at(150_000).x, 0.115, 5)
        self.assertEqual(t.box_at(-5).x, t.samples[0].x)
        self.assertEqual(t.box_at(10**9).x, t.samples[-1].x)

    def test_thin_points_keeps_line_ends_and_limit(self):
        line = [(i * 1000, i * 2.0, i * 1.0) for i in range(100)]
        self.assertEqual(len(st.thin_points(line)), 2)
        wavy = [(i * 1000, 50 * math.sin(i / 3), 0.0) for i in range(300)]
        out = st.thin_points(wavy)
        self.assertLessEqual(len(out), st.MAX_KEYFRAMES)
        self.assertEqual(out[0], wavy[0])
        self.assertEqual(out[-1], wavy[-1])


class ExpressionTests(unittest.TestCase):
    def test_balanced_matches_sequential(self):
        kfs = [PropertyKeyframe(i * 250_000, 100 * math.sin(i / 4), "linear") for i in range(60)]
        expr = property_keyframe_expression(kfs)
        for t in (0.0, 0.1, 3.33, 7.7, 14.0, 14.75, 99.0):
            value = _evaluate(expr, t)
            ref = _reference(kfs, t)
            self.assertAlmostEqual(value, ref, 4)

    def test_real_ffmpeg_accepts_many_keyframes(self):
        kfs = [PropertyKeyframe(i * 250_000, 10 * (i % 7)) for i in range(80)]
        expr = property_keyframe_expression(kfs)
        with tempfile.TemporaryDirectory() as folder:
            result = subprocess.run(
                ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=64x64:r=10:d=1",
                 "-vf", f"crop=32:32:'{expr}':0", "-f", "null", "-"], capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr[-300:])


def _reference(kfs, t):
    ordered = sorted(kfs, key=lambda k: k.time_us)
    if t <= ordered[0].time_us / 1e6:
        return ordered[0].value
    for a, b in zip(ordered, ordered[1:]):
        if t < b.time_us / 1e6:
            f = (t - a.time_us / 1e6) / ((b.time_us - a.time_us) / 1e6)
            return a.value + (b.value - a.value) * f
    return ordered[-1].value


def _evaluate(expr, t):
    py = expr.replace("lt(", "_lt(").replace("if(", "_if(").replace("^", "**")
    import re
    py = re.sub(r"\bt\b", repr(t), py)
    return eval(py, {"_lt": lambda a, b: a < b, "_if": lambda c, a, b: a if c else b,
                     "clip": lambda v, lo, hi: min(max(v, lo), hi), "min": min, "max": max,
                     "abs": abs, "pow": pow})


if __name__ == "__main__":
    unittest.main()
