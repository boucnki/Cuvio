"""Qui parle (par la voix) et rires, sans transcription (V0.19.6).

Pour le montage multicam en mode parole :

- ``voice_turns`` : les moments de parole du son principal sont découpés en
  morceaux, chaque morceau reçoit une empreinte de voix (CAM++, déjà utilisé
  par « Qui parle ? » V0.13.3), les empreintes sont regroupées : une voix = une
  personne. Pas besoin de Whisper ni des micros des caméras.
- ``detect_laughs`` : les rires, reconnus par YAMNet (Google, classes AudioSet
  « Laughter », « Giggle », « Chuckle »… ; Apache-2.0, fourni avec Cuvio,
  ONNX Runtime sur le processeur).
"""

from __future__ import annotations

import threading
from collections.abc import Callable

import numpy as np

RATE = 16_000
LEVEL_RATE = 10                  # valeurs par seconde (comme multicam_auto)
UNIT_US = 500_000

Progress = Callable[[int, str], None]


def _levels(samples: np.ndarray, rate: int, out_rate: int) -> np.ndarray:
    hop = max(1, rate // out_rate)
    count = len(samples) // hop
    if count == 0:
        return np.zeros(0, np.float32)
    frames = samples[: count * hop].reshape(count, hop).astype(np.float64)
    rms = np.sqrt(np.mean(frames * frames, axis=1)) + 1e-9
    return (20 * np.log10(rms)).astype(np.float32)


def speech_units(samples: np.ndarray, rate: int = RATE) -> list[tuple[int, int]]:
    """Morceaux de parole (début, fin) µs, au plus 0,5 s, d'après le niveau."""

    levels = _levels(samples, rate, LEVEL_RATE)
    if levels.size == 0:
        return []
    loud = float(np.percentile(levels, 90))
    active = levels > max(-50.0, loud - 25.0)
    units: list[tuple[int, int]] = []
    t = 0
    step = UNIT_US // (1_000_000 // LEVEL_RATE)
    while t < active.size:
        if not active[t]:
            t += 1
            continue
        end = t
        while end < active.size and active[end] and end - t < step:
            end += 1
        units.append((t * 100_000, end * 100_000))
        t = end
    return units


def voice_turns(samples: np.ndarray, *, length: int, rate: int = RATE,
                num_speakers: int | None = None, embedder=None,
                progress: Progress | None = None,
                cancel: Callable[[], bool] | None = None) -> tuple[np.ndarray, int]:
    """(voix par 1/10 s sur ``length`` valeurs — −1 : silence ou inconnue —,
    nombre de voix). ``samples`` : son mono à ``rate`` (16 kHz conseillé)."""

    from cuvio.services.speaker_service import SAMPLE_RATE, diarize

    voices = np.full(length, -1, np.int32)
    samples = np.asarray(samples, np.float32)
    if rate != SAMPLE_RATE and samples.size:
        positions = np.arange(0, samples.size, rate / SAMPLE_RATE)
        samples = np.interp(positions, np.arange(samples.size), samples).astype(np.float32)
    units = speech_units(samples, SAMPLE_RATE)
    if len(units) < 4:
        return voices, 0
    event = threading.Event()
    if cancel is not None and cancel():
        event.set()
    result = diarize(samples, units, num_speakers=num_speakers, embedder=embedder,
                     progress=progress, cancel_event=event)
    for (start, end), speaker in zip(units, result.unit_speakers):
        if speaker < 0:
            continue
        a, b = start // 100_000, max(start // 100_000 + 1, end // 100_000)
        voices[max(0, a):min(length, b)] = speaker
    return voices, int(result.count)


# -- rires -------------------------------------------------------------------------------

YAMNET_FILE = "yamnet_audioset.onnx"
YAMNET_WINDOW = 15_600            # 0,975 s à 16 kHz
YAMNET_HOP = 8_000                # une analyse toutes les 0,5 s
LAUGH_CLASSES = (13, 14, 15, 16, 17, 18)   # Laughter, Baby laughter, Giggle, Snicker,
#                                             Belly laugh, Chuckle (AudioSet)
LAUGH_THRESHOLD = 0.3
MIN_LAUGH_S = 0.5

_MODEL_LOCK = threading.Lock()
_MODEL: dict = {}


def yamnet_path():
    from cuvio.services.bundled_fonts import resource_root

    return resource_root() / "models" / YAMNET_FILE


def _session():
    with _MODEL_LOCK:
        if "session" not in _MODEL:
            import onnxruntime as ort

            options = ort.SessionOptions()
            options.intra_op_num_threads = 2
            options.log_severity_level = 3
            session = ort.InferenceSession(str(yamnet_path()), options,
                                           providers=["CPUExecutionProvider"])
            _MODEL["session"] = session
            _MODEL["input"] = session.get_inputs()[0].name
        return _MODEL["session"], _MODEL["input"]


def laugh_scores(samples: np.ndarray, rate: int = RATE, *, model=None,
                 cancel: Callable[[], bool] | None = None,
                 progress: Callable[[float], None] | None = None) -> np.ndarray:
    """Score de rire (0..1) toutes les 0,5 s, par YAMNet (Google, AudioSet,
    Apache-2.0, fourni avec Cuvio). ``model`` (tests) : fonction fenêtre →
    scores des 521 classes."""

    samples = np.asarray(samples, np.float32)
    if rate != RATE and samples.size:
        positions = np.arange(0, samples.size, rate / RATE)
        samples = np.interp(positions, np.arange(samples.size), samples).astype(np.float32)
    if samples.size < YAMNET_WINDOW:
        return np.zeros(0, np.float32)
    if model is None:
        session, name = _session()

        def model(window):
            return session.run(None, {name: window})[0][0]
    count = 1 + (samples.size - YAMNET_WINDOW) // YAMNET_HOP
    out = np.zeros(count, np.float32)
    for k in range(count):
        if k % 50 == 0:
            if cancel is not None and cancel():
                break
            if progress is not None:
                progress(k / count)
        window = samples[k * YAMNET_HOP: k * YAMNET_HOP + YAMNET_WINDOW]
        if float(np.abs(window).max(initial=0.0)) < 1e-3:
            continue
        scores = np.asarray(model(window), np.float32)
        out[k] = min(1.0, float(scores[list(LAUGH_CLASSES)].sum()))
    return out


def detect_laughs(samples: np.ndarray, rate: int = RATE, *,
                  threshold: float = LAUGH_THRESHOLD, model=None,
                  cancel: Callable[[], bool] | None = None,
                  progress: Callable[[float], None] | None = None) -> list[tuple[float, float]]:
    """Rires (début, fin) en secondes."""

    try:
        scores = laugh_scores(samples, rate, model=model, cancel=cancel, progress=progress)
    except Exception:  # noqa: BLE001 - modèle absent : pas de rires, le reste marche
        return []
    hop = YAMNET_HOP / RATE
    out: list[tuple[float, float]] = []
    for k, value in enumerate(scores):
        if value < threshold:
            continue
        start, end = k * hop + 0.15, k * hop + YAMNET_WINDOW / RATE - 0.15
        if out and start - out[-1][1] <= 0.3:
            out[-1] = (out[-1][0], end)
        else:
            out.append((start, end))
    return [(round(a, 2), round(b, 2)) for a, b in out if b - a >= MIN_LAUGH_S]


__all__ = ["speech_units", "voice_turns", "laugh_scores", "detect_laughs"]
