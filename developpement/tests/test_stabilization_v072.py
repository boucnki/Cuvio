"""V0.7.2: stabilisation on real-like footage (background estimate, no rotation)."""
import unittest

import numpy as np

from cuvio.engines.ai import stabilization as st
from cuvio.services import stabilization_service as ss


def analysis(dx, dy, step=33_333):
    n = len(dx)
    return st.MotionAnalysis(640, 360, tuple(step * (i + 1) for i in range(n)),
                             tuple(dx), tuple(dy), tuple([0.01] * n))


class V072Tests(unittest.TestCase):
    def test_modes_and_no_rotation(self):
        self.assertIn("maximale", st.STABILIZE_MODES)
        a = analysis([1.0, -1.0] * 40, [4.0, -4.0] * 40)
        plan = st.stabilization_plan(a, "forte", 1.3)
        self.assertFalse(plan.uses_rotation)

    def test_reduction_is_honest(self):
        shaky = analysis([1.0, -1.0] * 40, [3.0, -3.0] * 40)
        z = st.automatic_zoom(shaky, "forte")
        self.assertGreater(st.estimated_reduction(shaky, "forte", z), 0.7)
        # Shake far bigger than the crop can hide: low promise, not a high one.
        huge = analysis([0.0] * 120, [float(v) for v in 20 * np.sin(np.arange(120) / 3.0)])
        low = st.estimated_reduction(huge, "douce", st.automatic_zoom(huge, "douce"))
        self.assertLess(low, 0.5)
        big = st.estimated_reduction(huge, "maximale", st.automatic_zoom(huge, "maximale"))
        self.assertGreater(big, low)

    def test_estimate_follows_background_not_subject(self):
        import cv2
        rng = np.random.default_rng(3)
        base = (rng.random((360, 640)) * 255).astype(np.uint8)
        base = cv2.GaussianBlur(base, (0, 0), 2)
        subject = (rng.random((200, 220)) * 255).astype(np.uint8)

        def frame(bg_dx, subj_dx):
            M = np.float32([[1, 0, bg_dx], [0, 1, 0]])
            img = cv2.warpAffine(base, M, (640, 360), borderMode=cv2.BORDER_REFLECT)
            x = 210 + subj_dx
            img[80:280, x:x + 220] = subject
            return img

        a, b = frame(0, 0), frame(3, -12)
        dx, dy, _ = ss._frame_motion(cv2, np, a, b, np.array([320.0, 180.0], np.float32))
        self.assertAlmostEqual(dx, 3.0, delta=0.6)
        self.assertAlmostEqual(dy, 0.0, delta=0.6)


if __name__ == "__main__":
    unittest.main()
