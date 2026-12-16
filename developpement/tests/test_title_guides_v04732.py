from __future__ import annotations

import unittest

from cuvio.core.title_guides import snap_title_position


class TitleGuidesV04732Tests(unittest.TestCase):
    def test_center_snap(self) -> None:
        result = snap_title_position(
            5.0,
            -4.0,
            item_width=400.0,
            item_height=100.0,
            sequence_width=1920.0,
            sequence_height=1080.0,
            threshold_x=10.0,
            threshold_y=10.0,
        )
        self.assertEqual((result.position_x, result.position_y), (0.0, 0.0))
        self.assertEqual((result.guide_x, result.guide_y), (0.0, 0.0))

    def test_title_safe_edge_snap(self) -> None:
        # Right edge of a 400 px title aligns to the 80 % title-safe guide.
        target = 1920.0 * 0.4 - 200.0
        result = snap_title_position(
            target + 3.0,
            200.0,
            item_width=400.0,
            item_height=100.0,
            sequence_width=1920.0,
            sequence_height=1080.0,
            threshold_x=5.0,
            threshold_y=5.0,
        )
        self.assertEqual(result.position_x, target)
        self.assertEqual(result.guide_x, 1920.0 * 0.4)
        self.assertIsNone(result.guide_y)

    def test_outside_threshold_is_unchanged(self) -> None:
        result = snap_title_position(
            123.0,
            -77.0,
            item_width=300.0,
            item_height=80.0,
            sequence_width=1080.0,
            sequence_height=1920.0,
            threshold_x=4.0,
            threshold_y=4.0,
        )
        self.assertEqual((result.position_x, result.position_y), (123.0, -77.0))
        self.assertIsNone(result.guide_x)
        self.assertIsNone(result.guide_y)


if __name__ == "__main__":
    unittest.main()
