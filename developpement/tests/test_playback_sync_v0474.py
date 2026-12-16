"""Lip-sync regression tests (V0.4.7.4).

Qt 6.8 on Windows reports ``QAudioSink.processedUSecs()`` as the amount of
PCM written into the WASAPI buffer, not the amount heard.  The presentation
clock must be steered by the *audible* position, otherwise the picture runs
ahead of the sound by up to the sink buffer (250 ms in Cuvio).
"""
from __future__ import annotations

import unittest

try:
    from cuvio.infrastructure.live_playback_backend import (
        SharedAudioClock,
        audible_audio_position_us,
    )
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    raise unittest.SkipTest("PySide6 n’est pas installé dans cet environnement") from exc

RATE = 48_000
BYTES_PER_SECOND = RATE * 2 * 2  # stereo s16
BUFFER_BYTES = BYTES_PER_SECOND // 4  # Cuvio's 250 ms sink buffer


class FakeWasapiSink:
    """Pull-mode sink: refills the device buffer in large chunks like Qt."""

    def __init__(self) -> None:
        self.written_us = 0
        self.played_us = 0

    def advance(self, played_us: int) -> None:
        self.played_us = played_us
        buffered = self.written_us - self.played_us
        capacity_us = BUFFER_BYTES * 1_000_000 // BYTES_PER_SECOND
        # Qt refills only when the buffer is half empty -> coarse steps.
        if buffered <= capacity_us // 2:
            self.written_us = self.played_us + capacity_us

    def processedUSecs(self) -> int:
        return self.written_us

    def bufferSize(self) -> int:
        return BUFFER_BYTES

    def bytesFree(self) -> int:
        queued_us = self.written_us - self.played_us
        return BUFFER_BYTES - queued_us * BYTES_PER_SECOND // 1_000_000


class BrokenSink:
    def processedUSecs(self) -> int:
        raise RuntimeError("device lost")


class AudiblePositionTests(unittest.TestCase):
    def test_queued_audio_is_subtracted(self) -> None:
        sink = FakeWasapiSink()
        sink.advance(1_000_000)
        self.assertEqual(sink.processedUSecs(), 1_250_000)
        self.assertEqual(
            audible_audio_position_us(sink, bytes_per_second=BYTES_PER_SECOND),
            1_000_000,
        )

    def test_manual_output_latency_is_applied(self) -> None:
        sink = FakeWasapiSink()
        sink.advance(1_000_000)
        self.assertEqual(
            audible_audio_position_us(
                sink, bytes_per_second=BYTES_PER_SECOND, output_latency_us=40_000
            ),
            960_000,
        )

    def test_never_negative_and_falls_back_on_device_error(self) -> None:
        sink = FakeWasapiSink()
        sink.advance(0)
        self.assertEqual(
            audible_audio_position_us(
                sink, bytes_per_second=BYTES_PER_SECOND, output_latency_us=90_000
            ),
            0,
        )
        self.assertEqual(
            audible_audio_position_us(
                BrokenSink(), bytes_per_second=BYTES_PER_SECOND, fallback_us=1234
            ),
            1234,
        )

    def test_inconsistent_free_space_is_clamped(self) -> None:
        class Odd(FakeWasapiSink):
            def bytesFree(self) -> int:
                return BUFFER_BYTES * 3  # larger than the buffer

        sink = Odd()
        sink.advance(500_000)
        self.assertEqual(
            audible_audio_position_us(sink, bytes_per_second=BYTES_PER_SECOND),
            sink.processedUSecs(),
        )


class ClockSteeringTests(unittest.TestCase):
    def _simulate(self, *, compensate: bool, seconds: float = 6.0) -> list[int]:
        """Return |video clock - heard audio| (µs) sampled after warm-up."""
        sink = FakeWasapiSink()
        clock = SharedAudioClock()
        clock.start(0, monotonic=0.0)
        errors: list[int] = []
        step = 0.160
        now = 0.0
        while now < seconds:
            now += step
            heard_us = round(now * 1_000_000)
            sink.advance(heard_us)
            observed = (
                audible_audio_position_us(sink, bytes_per_second=BYTES_PER_SECOND)
                if compensate
                else sink.processedUSecs()
            )
            position = clock.sample(observed, monotonic=now)
            if now > 2.0:
                errors.append(abs(position - heard_us))
        return errors

    def test_compensated_clock_stays_lip_synced(self) -> None:
        errors = self._simulate(compensate=True)
        self.assertLess(max(errors), 25_000)  # < 1 frame at 30-40 fps

    def test_uncompensated_clock_reproduces_the_old_offset(self) -> None:
        errors = self._simulate(compensate=False)
        # Documents the V0.4.7.3.2 bug: the picture led the sound.
        self.assertGreater(sum(errors) / len(errors), 100_000)

    def test_clock_never_runs_backwards(self) -> None:
        clock = SharedAudioClock()
        clock.start(0, monotonic=0.0)
        last = 0
        now = 0.0
        for observed in (300_000, 50_000, 0, 900_000, 100_000):
            now += 0.16
            value = clock.sample(observed, monotonic=now)
            self.assertGreaterEqual(value, last)
            last = value

    def test_single_correction_is_bounded(self) -> None:
        clock = SharedAudioClock()
        clock.start(0, monotonic=0.0)
        before = clock.presentation_sample(monotonic=0.1)
        after = clock.sample(5_000_000, monotonic=0.1)
        self.assertLessEqual(after - before, 20_000)


if __name__ == "__main__":
    unittest.main()
