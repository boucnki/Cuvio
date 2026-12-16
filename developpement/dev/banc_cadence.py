"""Banc de cadence de la lecture (V0.11.0).

Rejoue, sans fenêtre ni carte son, la boucle de présentation du lecteur
(minuterie Qt sur le fil de l'interface, accusé de peinture, horloge pilotée
par l'audio) avec le comportement mesuré dans les diagnostics Windows de
Clément :

- minuterie système par paliers de 15,6 ms (ou 1 ms si Cuvio la demande) ;
- position audio connue à ±8 ms près, par paliers de 10 ms, lue toutes les
  160 ms ;
- fil de l'interface occupé 2 à 14 ms toutes les 80 ms (frise, inspecteur)
  et parfois 30 ms (clic, rafraîchissement) ; peinture 1 à 6 ms ;
- décodeur toujours en avance (file pleine, comme dans les diagnostics).

Il compare la boucle V0.10.10.1 (« ancien ») et la boucle V0.11.0 (« nouveau »).

Usage : PYTHONPATH=src python3 developpement/dev/banc_cadence.py [--json]
"""

from __future__ import annotations

import argparse
import heapq
import json
import math
import random
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from cuvio.core.frame_pacer import SequentialFramePacer  # noqa: E402
from cuvio.infrastructure.live_playback_backend import (  # noqa: E402
    SharedAudioClock,
    VideoFrame,
    VideoFrameBuffer,
)


# --- Ancienne boucle (V0.10.10.1), recopiée pour comparaison ----------------

class OldClock:
    """Horloge V0.10.10.1 : correction appliquée d'un coup (arrêt ou saut)."""

    def __init__(self) -> None:
        self.pos = 0
        self.anchor_pos = 0
        self.anchor_t = 0.0

    def start(self, t: float) -> None:
        self.pos = self.anchor_pos = 0
        self.anchor_t = t

    def sample_pos(self, t: float) -> int:
        p = self.anchor_pos + max(0, round((t - self.anchor_t) * 1e6))
        self.pos = max(self.pos, p)
        return self.pos

    def observe(self, audio_us: int, t: float) -> None:
        position = self.sample_pos(t)
        drift = audio_us - position
        if audio_us > 0 and abs(drift) > 2000:
            c = max(-20000, min(20000, round(drift * 0.25)))
            if c >= 0:
                self.pos = self.anchor_pos = position + c
                self.anchor_t = t
            else:
                self.anchor_pos = position
                self.anchor_t = t + (-c / 1e6)


class OldPacer:
    def __init__(self, period: float) -> None:
        self.period = period
        self.next_deadline: float | None = None

    def start(self, t: float) -> None:
        self.next_deadline = t + self.period

    def is_due(self, t: float) -> bool:
        return t + 0.00075 >= self.next_deadline

    def presented(self, t: float) -> None:
        self.next_deadline += self.period
        while self.next_deadline <= t:
            self.next_deadline += self.period

    def starved(self, t: float) -> None:
        self.next_deadline = t + self.period


class NewClockAdapter:
    def __init__(self) -> None:
        self.clock = SharedAudioClock()

    def start(self, t: float) -> None:
        self.clock.start(0, monotonic=t)

    def sample_pos(self, t: float) -> int:
        return self.clock.presentation_sample(monotonic=t)

    def observe(self, audio_us: int, t: float) -> None:
        self.clock.sample(audio_us, monotonic=t)


# --- Simulateur du fil de l'interface ----------------------------------------

@dataclass
class Scenario:
    name: str
    fps: int = 30
    timer_tick_ms: float = 15.625
    seconds: float = 30.0
    seed: int = 1
    busy_spike_every_s: float = 2.0
    busy_spike_ms: float = 30.0


@dataclass
class Result:
    shown: list[tuple[float, int]] = field(default_factory=list)


class Loop:
    """Fil d'interface simulé : une file d'événements traités l'un après l'autre."""

    def __init__(self, scenario: Scenario) -> None:
        self.s = scenario
        self.rng = random.Random(scenario.seed)
        self.now = 0.0
        self.events: list[tuple[float, int, str]] = []
        self.serial = 0
        self.timer_at: float | None = None

    def post(self, at: float, kind: str) -> None:
        self.serial += 1
        heapq.heappush(self.events, (at, self.serial, kind))

    def timer_fire_time(self, delay_s: float) -> float:
        target = self.now + max(0.0, delay_s)
        tick = self.s.timer_tick_ms / 1000.0
        fired = math.ceil(target / tick - 1e-9) * tick
        return fired + self.rng.uniform(0.0, 0.0008)

    def arm(self, delay_s: float) -> None:
        self.timer_at = self.timer_fire_time(delay_s)
        self.post(self.timer_at, "timer")


def simulate(scenario: Scenario, *, new: bool) -> dict:
    loop = Loop(scenario)
    rng = loop.rng
    period = 1.0 / scenario.fps
    period_us = round(1e6 / scenario.fps)
    clock = NewClockAdapter() if new else OldClock()
    pacer_new = SequentialFramePacer(scenario.fps, 1)
    pacer_old = OldPacer(period)
    buffer = VideoFrameBuffer(capacity=100_000)
    total = int(scenario.seconds * scenario.fps) + 2
    import threading

    stop = threading.Event()
    for k in range(total):
        buffer.put(VideoFrame(b"", 1, 1, k * period_us), stop)
    first = buffer.take_next()
    shown: list[tuple[float, int]] = [(0.0, first.position_us)]
    clock.start(0.0)
    pacer_old.start(0.0)
    inflight: int | None = None
    inflight_clock = 0
    last_audio_sample = 0.0

    def clock_us(t: float) -> int:
        return clock.sample_pos(t)

    def arm_next() -> None:
        if new:
            delay = pacer_new.wake_delay(buffer.peek_position_us(), clock_us(loop.now))
        else:
            delay = max(0.0, pacer_old.next_deadline - loop.now)
            delay = round(delay * 1000) / 1000.0
        if new:
            delay = math.ceil(delay * 1000 - 1e-6) / 1000.0
        loop.arm(delay)

    def present() -> None:
        nonlocal inflight, inflight_clock
        if inflight is not None:
            loop.arm(0.020)
            return
        if new:
            c = clock_us(loop.now)
            frame, state = buffer.take_paced(c, pacer_new.early_us, pacer_new.skip_late_us)
            if state == "early":
                arm_next()
                return
            if frame is None:
                loop.arm(0.004)
                return
            inflight, inflight_clock = frame.position_us, c
        else:
            if not pacer_old.is_due(loop.now):
                arm_next()
                return
            c = clock_us(loop.now)
            frame = buffer.take_for_clock(c, period_us // 2)
            if frame is None:
                pacer_old.starved(loop.now)
                loop.arm(min(0.005, period / 4))
                return
            inflight = frame.position_us
        loop.post(loop.now + rng.uniform(0.001, 0.006), "paint")
        loop.arm(max(0.08, period * 2))

    # Tic d'interface (80 ms) et grosses pauses ponctuelles.
    t = 0.08
    while t < scenario.seconds:
        loop.post(t, "tick")
        t += 0.08
    t = scenario.busy_spike_every_s
    while t < scenario.seconds:
        loop.post(t + rng.uniform(0, 0.5), "spike")
        t += scenario.busy_spike_every_s
    arm_next()
    while loop.events:
        at, _serial, kind = heapq.heappop(loop.events)
        if at >= scenario.seconds:
            break
        if kind == "timer" and at != loop.timer_at:
            continue  # minuterie réarmée entre-temps (QTimer.start)
        loop.now = max(loop.now, at)
        if kind == "tick":
            if loop.now - last_audio_sample >= 0.160:
                heard_us = loop.now * 1e6
                raw = heard_us + rng.uniform(-8000, 8000)
                raw = int(round(raw / 10_000) * 10_000)
                clock.observe(max(0, raw), loop.now)
                last_audio_sample = loop.now
            loop.now += rng.uniform(0.002, 0.014)
        elif kind == "spike":
            loop.now += scenario.busy_spike_ms / 1000.0
        elif kind == "timer":
            loop.timer_at = None
            present()
        elif kind == "paint":
            shown.append((loop.now, inflight))
            if new:
                pacer_new.frame_presented(inflight, inflight_clock)
            else:
                pacer_old.presented(loop.now)
            inflight = None
            arm_next()
    return measure(shown, period, buffer.skipped_total)


def measure(shown: list[tuple[float, int]], period: float, skipped: int) -> dict:
    duration = shown[-1][0] - shown[0][0]
    intervals = [b[0] - a[0] for a, b in zip(shown, shown[1:])]
    jumps = sum(1 for a, b in zip(shown, shown[1:]) if b[1] - a[1] > period * 1e6 * 1.5)
    held = sum(1 for i in intervals if i > period * 1.5)
    offsets = [(t * 1e6 - pts) / 1000.0 for t, pts in shown[10:]]
    offsets_sorted = sorted(abs(o) for o in offsets)
    return {
        "images_par_seconde": round((len(shown) - 1) / duration, 2),
        "images_sautees": skipped,
        "sauts_visibles": jumps,
        "images_tenues_trop_longtemps": held,
        "a_coups_par_minute": round((jumps + held) * 60.0 / duration, 1),
        "ecart_cadence_ms": round(sum(abs(i - period) for i in intervals) / len(intervals) * 1000, 2),
        "intervalle_max_ms": round(max(intervals) * 1000, 1),
        "decalage_son_image_moyen_ms": round(sum(offsets) / len(offsets), 1),
        "decalage_son_image_p95_ms": round(offsets_sorted[int(0.95 * len(offsets_sorted))], 1),
    }


SCENARIOS = (
    Scenario("Windows minuterie 15,6 ms — 30 i/s", fps=30, timer_tick_ms=15.625),
    Scenario("Windows minuterie 15,6 ms — 25 i/s", fps=25, timer_tick_ms=15.625),
    Scenario("Windows minuterie 15,6 ms — 60 i/s", fps=60, timer_tick_ms=15.625),
    Scenario("Minuterie 1 ms — 30 i/s", fps=30, timer_tick_ms=1.0),
    Scenario("Minuterie 1 ms — 60 i/s", fps=60, timer_tick_ms=1.0),
)


def run(seeds: int = 3) -> list[dict]:
    rows = []
    for scenario in SCENARIOS:
        for label, new in (("ancien", False), ("nouveau", True)):
            results = [
                simulate(Scenario(**{**scenario.__dict__, "seed": seed}), new=new)
                for seed in range(1, seeds + 1)
            ]
            merged = {key: round(sum(r[key] for r in results) / len(results), 2) for key in results[0]}
            rows.append({"scenario": scenario.name, "boucle": label, **merged})
    return rows


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    rows = run()
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    for row in rows:
        print(
            f"{row['scenario']:<38} {row['boucle']:<8} "
            f"{row['images_par_seconde']:>6} i/s  à-coups/min {row['a_coups_par_minute']:>6}  "
            f"sautées {row['images_sautees']:>5}  écart {row['ecart_cadence_ms']:>5} ms  "
            f"max {row['intervalle_max_ms']:>5} ms  son-image {row['decalage_son_image_moyen_ms']:>6} ms "
            f"(p95 {row['decalage_son_image_p95_ms']})"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
