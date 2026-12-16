"""V0.16.0 : harmoniser les couleurs entre rushs (sans Qt).

On mesure la lumière moyenne, la saturation et la chaleur (rouge contre bleu)
de quelques images de chaque plan, puis on cherche l'exposition, la saturation
et la température qui rapprochent le plan d'un plan de référence. La recherche
se fait en boucle fermée : on applique la vraie chaîne couleur de Cuvio, on
remesure et on corrige (2 tours), donc pas de formule à deviner.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass

EXPOSURE_LIMIT = 1.5          # EV
TEMPERATURE_LIMIT = 45.0      # %
SATURATION_RANGE = (55.0, 170.0)


@dataclass(slots=True)
class ColorStats:
    luma: float        # 0..255
    saturation: float  # 0..~180
    warmth: float      # V - U (rouge contre bleu)

    def distance(self, other: "ColorStats") -> float:
        return (abs(self.luma - other.luma) + abs(self.warmth - other.warmth)
                + 0.5 * abs(self.saturation - other.saturation))


@dataclass(slots=True)
class ColorMatch:
    exposure_ev: float = 0.0
    saturation_percent: float = 100.0
    temperature_percent: float = 0.0

    def clamped(self) -> "ColorMatch":
        return ColorMatch(
            round(max(-EXPOSURE_LIMIT, min(EXPOSURE_LIMIT, self.exposure_ev)), 3),
            round(max(SATURATION_RANGE[0], min(SATURATION_RANGE[1], self.saturation_percent)), 1),
            round(max(-TEMPERATURE_LIMIT, min(TEMPERATURE_LIMIT, self.temperature_percent)), 1),
        )

    @property
    def is_neutral(self) -> bool:
        return (abs(self.exposure_ev) < 0.03 and abs(self.saturation_percent - 100.0) < 2.0
                and abs(self.temperature_percent) < 1.5)


_KEYS = {"YAVG": "y", "UAVG": "u", "VAVG": "v", "SATAVG": "s"}


def parse_stats(text: str) -> ColorStats | None:
    sums = {"y": 0.0, "u": 0.0, "v": 0.0, "s": 0.0}
    counts = dict.fromkeys(sums, 0)
    for key, value in re.findall(r"lavfi\.signalstats\.(YAVG|UAVG|VAVG|SATAVG)=([0-9.]+)", text):
        sums[_KEYS[key]] += float(value)
        counts[_KEYS[key]] += 1
    if not all(counts.values()):
        return None
    y, u, v, s = (sums[k] / counts[k] for k in ("y", "u", "v", "s"))
    return ColorStats(y, s, v - u)


def measure(ffmpeg: str, path: str, times_s: list[float], filters: str = "",
            *, is_image: bool = False, timeout: float = 30.0) -> ColorStats | None:
    """Statistiques moyennes de quelques images (réduites à 160 px)."""

    chain = "scale=160:-2:flags=bilinear,format=yuv420p"
    if filters:
        chain += "," + filters + ",format=yuv420p"
    chain += ",signalstats,metadata=print:file=-"
    output = ""
    for time_s in ([0.0] if is_image else times_s):
        command = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin"]
        if not is_image:
            command += ["-ss", f"{max(0.0, time_s):.3f}"]
        command += ["-i", path, "-frames:v", "1", "-vf", chain, "-f", "null", "-"]
        try:
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            done = subprocess.run(command, capture_output=True, text=True, timeout=timeout,
                                  creationflags=flags)
        except (OSError, subprocess.SubprocessError):
            continue
        output += done.stdout
    return parse_stats(output)


def first_guess(reference: ColorStats, current: ColorStats) -> ColorMatch:
    exposure = (reference.luma - current.luma) / (255.0 * 0.12)
    saturation = 100.0 * reference.saturation / max(2.0, current.saturation)
    temperature = (reference.warmth - current.warmth) / 0.4
    return ColorMatch(exposure, saturation, temperature).clamped()


def solve(reference: ColorStats, current: ColorStats,
          apply: Callable[[ColorMatch], ColorStats | None], *, rounds: int = 2) -> ColorMatch:
    """Réglages qui rapprochent ``current`` de ``reference``.

    ``apply(réglages)`` renvoie les statistiques réellement obtenues. Chaque
    tour corrige l'écart restant ; on garde le meilleur essai (jamais pire que
    de ne rien faire)."""

    best, best_distance = ColorMatch(), reference.distance(current)
    if best_distance < 3.0 or current.saturation < 3.0 and reference.saturation < 3.0:
        return best
    guess = first_guess(reference, current)
    for _ in range(max(1, rounds)):
        got = apply(guess)
        if got is None:
            break
        distance = reference.distance(got)
        if distance < best_distance:
            best, best_distance = guess, distance
        if distance < 3.0:
            break
        guess = ColorMatch(
            guess.exposure_ev + (reference.luma - got.luma) / (255.0 * 0.12),
            guess.saturation_percent * reference.saturation / max(2.0, got.saturation),
            guess.temperature_percent + (reference.warmth - got.warmth) / 0.4,
        ).clamped()
    else:
        got = apply(guess)
        if got is not None and reference.distance(got) < best_distance:
            best = guess
    return best.clamped()


__all__ = ["ColorMatch", "ColorStats", "first_guess", "measure", "parse_stats", "solve"]
