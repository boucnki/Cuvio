from __future__ import annotations

import unittest

from cuvio.services.media_library import normalized_sequence_rate


class SequenceRateNormalizationTests(unittest.TestCase):
    def test_phone_average_is_snapped_to_30(self) -> None:
        self.assertEqual(normalized_sequence_rate(58_500_000, 1_946_723), (30, 1))

    def test_ntsc_rates_keep_their_canonical_rational(self) -> None:
        self.assertEqual(normalized_sequence_rate(29_970, 1_000), (30_000, 1_001))
        self.assertEqual(normalized_sequence_rate(59_940, 1_000), (60_000, 1_001))

    def test_unusual_rate_is_not_silently_changed(self) -> None:
        self.assertEqual(normalized_sequence_rate(37, 1), (37, 1))


if __name__ == "__main__":
    unittest.main()
