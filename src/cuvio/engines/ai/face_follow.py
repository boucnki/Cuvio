"""Recadrage 9:16 qui suit le visage (V0.8.2).

Fonctions pures : à partir d'une analyse de visages, on calcule pour chaque
instant de la source le centre horizontal (0..1) où placer le cadre vertical,
puis la position du cadre (en pixels) image par image.

Principes (« cadreur » plutôt que « caméra nerveuse ») :
- on suit la personne principale ; si elle est absente, le plus gros visage fiable ;
- un changement de plan (saut de position) coupe net, sans glissement ;
- à l'intérieur d'un plan, le cadre reste immobile tant que le visage reste dans
  une zone centrale, puis glisse doucement ;
- sans visage, le cadre garde sa dernière position (ou le centre s'il n'y en a jamais eu).
"""

from __future__ import annotations

import math

from cuvio.engines.ai.face_blur import FaceAnalysis

SAMPLE_TOLERANCE_US = 250_000
CUT_JUMP = 0.22          # saut de centre (fraction de la largeur) = changement de plan
DEAD_ZONE = 0.02         # zone morte autour du centre du cadre (fraction de la largeur source)
SMOOTH_SECONDS = 0.3


def _nearest(samples, time_us: int):
    best, best_gap = None, SAMPLE_TOLERANCE_US + 1
    for sample in samples:
        gap = abs(sample.time_us - time_us)
        if gap < best_gap:
            best, best_gap = sample, gap
        elif sample.time_us > time_us and gap > best_gap:
            break
    return best


def raw_centres(analysis: FaceAnalysis, start_us: int, end_us: int, step_us: int) -> list[tuple[int, float | None]]:
    """Centre horizontal visé à chaque pas (None = aucun visage fiable)."""

    people = analysis.persons()
    main = analysis.main_person_id()
    by_person = {
        person.person_id: sorted(
            (s for track in person.tracks for s in track.samples), key=lambda s: s.time_us
        )
        for person in people if person.confident
    }
    result: list[tuple[int, float | None]] = []
    time_us = start_us
    while time_us <= end_us:
        chosen = None
        if main in by_person:
            chosen = _nearest(by_person[main], time_us)
        if chosen is None:
            candidates = [s for s in (_nearest(v, time_us) for v in by_person.values()) if s]
            if candidates:
                chosen = max(candidates, key=lambda s: s.w * s.h)
        result.append((time_us, None if chosen is None else min(1.0, max(0.0, chosen.cx))))
        time_us += step_us
    return result


def _gaussian(values: list[float], sigma_steps: float) -> list[float]:
    if len(values) < 2 or sigma_steps < 0.3:
        return list(values)
    radius = max(1, int(sigma_steps * 3))
    kernel = [math.exp(-0.5 * (i / sigma_steps) ** 2) for i in range(-radius, radius + 1)]
    out = []
    for index in range(len(values)):
        total = weight = 0.0
        for offset, k in zip(range(-radius, radius + 1), kernel):
            j = min(len(values) - 1, max(0, index + offset))
            total += values[j] * k
            weight += k
        out.append(total / weight)
    return out


def smooth_centres(raw: list[tuple[int, float | None]], step_us: int) -> list[float]:
    """Remplit les trous, coupe aux changements de plan, lisse chaque plan."""

    values = [v for _t, v in raw]
    known = [v for v in values if v is not None]
    if not known:
        return [0.5] * len(values)
    filled: list[float] = []
    last = known[0]
    for v in values:
        if v is not None:
            last = v
        filled.append(last)
    # Segments : on coupe quand le centre saute (autre plan / autre personne).
    cuts = [0]
    for i in range(1, len(filled)):
        if abs(filled[i] - filled[i - 1]) > CUT_JUMP:
            cuts.append(i)
    cuts.append(len(filled))
    sigma = SMOOTH_SECONDS * 1_000_000 / max(1, step_us)
    out: list[float] = []
    for a, b in zip(cuts, cuts[1:]):
        part = _gaussian(filled[a:b], sigma)
        held = part[0]
        steady = []
        for v in part:
            if v - held > DEAD_ZONE:
                held = v - DEAD_ZONE
            elif held - v > DEAD_ZONE:
                held = v + DEAD_ZONE
            steady.append(held)
        out.extend(_gaussian(steady, sigma))
    return out


def crop_fraction(src_w: int, src_h: int, out_w: int, out_h: int) -> float:
    """Largeur du cadre (fraction de l'image source) pour la forme de sortie."""

    return min(1.0, (src_h * out_w / out_h) / max(1, src_w))


def crop_x(centre: float, fraction: float) -> float:
    return min(1.0 - fraction, max(0.0, centre - fraction / 2.0))


__all__ = ["crop_fraction", "crop_x", "raw_centres", "smooth_centres"]
