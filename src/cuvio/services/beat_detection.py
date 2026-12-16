"""Détection des temps d'une musique (V0.10.2, renforcée en V0.10.3).

Méthode classique et légère (numpy seul) :
1. audio mono 11 025 Hz décodé par FFmpeg ;
2. flux spectral : hausse d'énergie d'une fenêtre à la suivante, pondérée vers
   les graves (grosse caisse) ;
3. V0.10.3 — ``track_beats`` : tempo estimé par autocorrélation (60 à 200
   BPM, préférence autour de 115), puis suivi des temps par programmation
   dynamique (méthode d'Ellis, 2007) : une grille régulière qui colle aux
   attaques. Elle marche aussi sur les musiques sans grosse caisse nette, où
   la simple recherche de pics (``detect_beats``, V0.10.2) échouait.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import numpy as np

from cuvio.infrastructure.ffmpeg_tools import HIDDEN_PROCESS_FLAGS, FFmpegTools

SAMPLE_RATE = 11_025
HOP = 256
WINDOW = 1024


def decode_mono(path: str | Path, start_s: float, duration_s: float,
                tools: FFmpegTools | None = None) -> np.ndarray:
    ffmpeg = (tools or FFmpegTools.locate()).ffmpeg
    if not ffmpeg:
        raise RuntimeError("FFmpeg est introuvable.")
    result = subprocess.run(
        [ffmpeg, "-hide_banner", "-loglevel", "error",
         "-ss", f"{max(0.0, start_s):.4f}", "-t", f"{max(0.05, duration_s):.4f}",
         "-i", str(path), "-vn", "-ac", "1", "-ar", str(SAMPLE_RATE),
         "-f", "f32le", "-"],
        capture_output=True, creationflags=HIDDEN_PROCESS_FLAGS, timeout=120,
    )
    if result.returncode != 0:
        raise RuntimeError(
            "Lecture du son impossible : "
            + result.stderr.decode("utf-8", "replace")[-200:]
        )
    return np.frombuffer(result.stdout, np.float32).copy()


def onset_strength(samples: np.ndarray) -> np.ndarray:
    """Flux spectral par fenêtre (``HOP`` échantillons)."""

    if samples.size < WINDOW + HOP:
        return np.zeros(0, np.float32)
    count = 1 + (samples.size - WINDOW) // HOP
    frames = np.lib.stride_tricks.as_strided(
        samples, shape=(count, WINDOW),
        strides=(samples.strides[0] * HOP, samples.strides[0]),
    )
    spectrum = np.abs(np.fft.rfft(frames * np.hanning(WINDOW), axis=1))
    log = np.log1p(spectrum * 20.0)
    freqs = np.fft.rfftfreq(WINDOW, 1.0 / SAMPLE_RATE)
    weight = np.where(freqs < 200, 3.0, np.where(freqs < 2000, 1.0, 0.3))
    flux = np.maximum(0.0, np.diff(log, axis=0)) @ weight
    return np.concatenate([[0.0], flux]).astype(np.float32)


def detect_beats(samples: np.ndarray, *, min_gap_s: float = 0.28,
                 sensitivity: float = 1.0) -> list[float]:
    """Temps forts (secondes depuis le début de ``samples``)."""

    flux = onset_strength(samples)
    if flux.size < 8 or float(flux.max()) <= 1e-6:
        return []
    hop_s = HOP / SAMPLE_RATE
    # Lissage léger puis seuil adaptatif sur ~1 s.
    kernel = np.array([0.25, 0.5, 0.25], np.float32)
    smooth = np.convolve(flux, kernel, mode="same")
    half = max(2, int(0.5 / hop_s))
    padded = np.pad(smooth, half, mode="edge")
    windows = np.lib.stride_tricks.sliding_window_view(padded, 2 * half + 1)[: smooth.size]
    local_median = np.median(windows, axis=1)
    spread = np.median(np.abs(windows - local_median[:, None]), axis=1)
    threshold = local_median + (1.5 / max(0.2, sensitivity)) * spread + 0.15 * float(np.percentile(smooth, 99))
    gap = max(1, int(round(min_gap_s / hop_s)))
    candidates = [
        i for i in range(1, smooth.size - 1)
        if smooth[i] > threshold[i] and smooth[i] >= smooth[i - 1] and smooth[i] >= smooth[i + 1]
    ]
    # Les plus forts d'abord, en gardant l'écart minimal.
    chosen: list[int] = []
    for index in sorted(candidates, key=lambda i: -smooth[i]):
        if all(abs(index - other) >= gap for other in chosen):
            chosen.append(index)
    # Retard propre à la fenêtre d'analyse, mesuré sur des coups de grosse
    # caisse synthétiques (sans correction : temps trouvés ~55 ms trop tôt).
    offset = 0.066
    return sorted(max(0.0, i * hop_s + offset) for i in chosen)


def estimate_tempo(flux: np.ndarray) -> float:
    """Période d'un temps, en fenêtres d'analyse (0 si indécidable)."""

    hop_s = HOP / SAMPLE_RATE
    if flux.size < int(4.0 / hop_s):
        return 0.0
    centred = flux - float(flux.mean())
    spectrum = np.fft.rfft(centred, n=2 * flux.size)
    corr = np.fft.irfft(spectrum * np.conj(spectrum))[: flux.size]
    if corr[0] <= 0:
        return 0.0
    corr = corr / corr[0]
    lags = np.arange(corr.size, dtype=np.float64)
    lo = int(60.0 / 200.0 / hop_s)
    hi = min(corr.size - 2, int(60.0 / 60.0 / hop_s))
    if hi <= lo + 2:
        return 0.0
    bpm = 60.0 / np.maximum(lags[lo:hi], 1.0) / hop_s
    prior = np.exp(-0.5 * (np.log2(bpm / 115.0) / 0.9) ** 2)
    score = corr[lo:hi] * prior
    best = int(np.argmax(score)) + lo
    if corr[best] < 0.05:
        return 0.0
    # Erreur d'octave fréquente : un motif qui se répète tous les deux temps
    # (grosse caisse sur 1 et 3) fait choisir la moitié du tempo. Si le
    # double tempo est lui aussi bien marqué et reste plausible, on le garde.
    half = int(round(best / 2))
    if half >= lo and 60.0 / (half * hop_s) <= 180.0:
        window = corr[max(1, half - 1): half + 2]
        if float(window.max()) >= 0.5 * float(corr[best]):
            best = max(1, half - 1) + int(np.argmax(window))
    # Affinage parabolique.
    left, mid, right = corr[best - 1], corr[best], corr[best + 1]
    denom = left - 2 * mid + right
    shift = 0.5 * (left - right) / denom if abs(denom) > 1e-9 else 0.0
    return float(best + max(-0.5, min(0.5, shift)))


def track_beats(samples: np.ndarray, *, tightness: float = 100.0) -> list[float]:
    """Temps réguliers (secondes) calés sur les attaques de la musique."""

    flux = onset_strength(samples)
    if flux.size < 16 or float(np.percentile(flux, 95)) <= 1e-6:
        return []
    # Silence ou bruit plat : pas de pulsation à suivre.
    if float(samples.std()) < 1e-3:
        return []
    period = estimate_tempo(flux)
    if period <= 0:
        return detect_beats(samples)
    norm = flux / (float(flux.std()) or 1.0)
    count = norm.size
    score = norm.astype(np.float64).copy()
    back = np.full(count, -1, np.int64)
    window = np.arange(-int(round(2 * period)), -int(round(period / 2)) + 1)
    penalty = -tightness * np.log(-window / period) ** 2
    for t in range(count):
        candidates = t + window
        valid = candidates >= 0
        if not valid.any():
            continue
        values = score[candidates[valid]] + penalty[valid]
        index = int(np.argmax(values))
        if values[index] > 0:
            score[t] = norm[t] + values[index]
            back[t] = int(candidates[valid][index])
    tail = max(1, int(round(period)))
    end = count - tail + int(np.argmax(score[count - tail:]))
    beats: list[int] = []
    while end >= 0:
        beats.append(end)
        end = int(back[end])
    hop_s = HOP / SAMPLE_RATE
    offset = 0.066  # même recalage que detect_beats
    return sorted(max(0.0, i * hop_s + offset) for i in beats)


__all__ = ["decode_mono", "detect_beats", "estimate_tempo", "onset_strength", "track_beats"]
