"""Lecture régulière (V0.11.0) : cadence calée sur l'horloge."""

from __future__ import annotations

import importlib.util
import sys
import threading
import unittest
from pathlib import Path

try:
    from cuvio.infrastructure.live_playback_backend import (
        SharedAudioClock,
        VideoFrame,
        VideoFrameBuffer,
    )
except ModuleNotFoundError as exc:  # pragma: no cover
    if exc.name != "PySide6":
        raise
    raise unittest.SkipTest("PySide6 n’est pas installé") from exc

from cuvio.core.frame_pacer import SequentialFramePacer
from cuvio.infrastructure.windows_timer import TimerResolution
from cuvio.services.diagnostic_service import _regularity_text

P = 33_333  # une image à 30 i/s, en µs
ROOT = Path(__file__).resolve().parents[2]


def _buffer(count: int = 10) -> VideoFrameBuffer:
    buffer = VideoFrameBuffer(capacity=100)
    stop = threading.Event()
    for index in range(count):
        buffer.put(VideoFrame(b"", 1, 1, index * P), stop)
    return buffer


class TakePacedTests(unittest.TestCase):
    def test_not_due_yet_is_early_not_a_miss(self) -> None:
        buffer = _buffer()
        frame, state = buffer.take_paced(-10_000, 2_000, P // 4)
        self.assertIsNone(frame)
        self.assertEqual(state, "early")
        self.assertEqual(buffer.depth, 10)

    def test_timer_late_by_one_windows_tick_does_not_skip(self) -> None:
        buffer = _buffer()
        # Réveil pour l'image 0 avec 16 ms de retard (palier Windows) : sous
        # V0.10.10.1 l'image 1 était déjà « due » (marge d'une demi-image) et
        # l'image 0 était perdue.
        frame, state = buffer.take_paced(16_000, 2_000, P // 4)
        self.assertEqual(state, "frame")
        self.assertEqual(frame.position_us, 0)
        self.assertEqual(buffer.skipped_total, 0)

    def test_skips_only_when_next_image_is_clearly_late(self) -> None:
        buffer = _buffer()
        frame, _ = buffer.take_paced(P + P // 4 + 1, 2_000, P // 4)
        self.assertEqual(frame.position_us, P)
        self.assertEqual(buffer.skipped_total, 1)

    def test_empty(self) -> None:
        frame, state = VideoFrameBuffer().take_paced(0, 2_000, P // 4)
        self.assertEqual((frame, state), (None, "empty"))


class PacerTests(unittest.TestCase):
    def test_wake_delay_follows_clock_and_is_split(self) -> None:
        pacer = SequentialFramePacer(30, 1)
        self.assertEqual(pacer.wake_delay(P, P), 0.0)
        self.assertAlmostEqual(pacer.wake_delay(P, P - 12_000), 0.010, places=6)
        # Longue attente découpée en tranches de 15 ms (minuterie précise).
        self.assertAlmostEqual(pacer.wake_delay(P, 0), 0.015, places=6)
        self.assertLessEqual(pacer.wake_delay(None, 0), 0.004)

    def test_lateness_statistics(self) -> None:
        pacer = SequentialFramePacer(30, 1)
        pacer.frame_presented(0, 4_000)
        pacer.frame_presented(P, P + 20_000)
        self.assertEqual(pacer.presented, 2)
        self.assertEqual(pacer.late_rebases, 1)
        self.assertAlmostEqual(pacer.mean_lateness_ms, 12.0)


class SmoothClockTests(unittest.TestCase):
    def _rates_after(self, observed_us: int) -> list[float]:
        clock = SharedAudioClock()
        clock.start(0, monotonic=0.0)
        clock.sample(observed_us, monotonic=0.5)
        rates = []
        previous = clock.presentation_sample(monotonic=0.5)
        for step in range(1, 40):
            now = 0.5 + step * 0.005
            value = clock.presentation_sample(monotonic=now)
            rates.append((value - previous) / 5_000)
            previous = value
        return rates

    def test_correction_never_stops_the_clock(self) -> None:
        # L'audio est 60 ms en retard : avant, l'horloge s'arrêtait 15 ms.
        rates = self._rates_after(440_000)
        self.assertGreaterEqual(min(rates), 0.87)
        self.assertLess(min(rates), 1.0)

    def test_correction_never_jumps_ahead(self) -> None:
        rates = self._rates_after(560_000)
        self.assertLessEqual(max(rates), 1.13)
        self.assertGreater(max(rates), 1.0)

    def test_correction_is_complete_after_slew(self) -> None:
        clock = SharedAudioClock()
        clock.start(0, monotonic=0.0)
        clock.sample(560_000, monotonic=0.5)
        self.assertEqual(clock.presentation_sample(monotonic=0.5 + 0.160), 675_000)


class CadenceBenchTests(unittest.TestCase):
    """Banc ``developpement/dev/banc_cadence.py`` : ancienne vs nouvelle boucle."""

    @classmethod
    def setUpClass(cls) -> None:
        path = ROOT / "developpement" / "dev" / "banc_cadence.py"
        spec = importlib.util.spec_from_file_location("banc_cadence", path)
        cls.bench = importlib.util.module_from_spec(spec)
        sys.modules["banc_cadence"] = cls.bench
        spec.loader.exec_module(cls.bench)

    def _run(self, tick_ms: float, *, new: bool, fps: int = 30) -> dict:
        scenario = self.bench.Scenario("t", fps=fps, timer_tick_ms=tick_ms, seconds=20.0)
        return self.bench.simulate(scenario, new=new)

    def test_windows_timer_no_lost_image_and_fewer_jolts(self) -> None:
        old = self._run(15.625, new=False)
        new = self._run(15.625, new=True)
        self.assertGreater(old["images_sautees"], 3)
        self.assertLessEqual(new["images_sautees"], 1)
        self.assertLess(new["a_coups_par_minute"], old["a_coups_par_minute"] * 0.75)
        self.assertGreaterEqual(new["images_par_seconde"], 29.9)

    def test_precise_timer_is_regular_and_in_sync(self) -> None:
        new = self._run(1.0, new=True)
        self.assertEqual(new["images_sautees"], 0)
        self.assertLess(new["a_coups_par_minute"], 25)
        self.assertLess(abs(new["decalage_son_image_moyen_ms"]), 10)
        self.assertLess(new["decalage_son_image_p95_ms"], 20)


class DiagnosticTests(unittest.TestCase):
    def test_regularity_text(self) -> None:
        text = _regularity_text({
            "elapsed_ms": 10_300, "first_frame_ms": 300, "presented": 299,
            "presentation_gaps": 1, "held_frames": 2, "mean_lateness_ms": 1.25,
            "timer_1ms": True,
        })
        self.assertIn("à-coups=3 (18/min)", text)
        self.assertIn("images/s≈29.9", text)
        self.assertIn("minuterie 1 ms=oui", text)
        self.assertEqual(_regularity_text({"presented": 3}), "")

    def test_timer_resolution_is_harmless_outside_windows(self) -> None:
        timer = TimerResolution(1)
        timer.available = False
        self.assertFalse(timer.acquire())
        timer.release()
        self.assertFalse(timer.active)


if __name__ == "__main__":
    unittest.main()
