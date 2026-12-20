"""Qui parle ? (V0.13.3)

Reconnaissance des personnes qui parlent dans le montage, hors ligne.

1. Les mots de la transcription (temps de Whisper) sont regroupés en
   « morceaux » de parole continue (au plus 2 s, coupés aux pauses).
2. Chaque morceau reçoit une empreinte de voix : modèle CAM++ de 3D-Speaker
   (Alibaba, licence Apache-2.0, 28 Mo, fourni avec Cuvio), exécuté par
   ONNX Runtime sur le processeur. Les caractéristiques d'entrée (fbank
   80 bandes façon Kaldi) sont calculées ici avec numpy, à l'identique de
   sherpa-onnx (vérifié : même empreinte).
3. Les empreintes sont regroupées (classification hiérarchique, distance
   cosinus) : un groupe = une personne. Nombre de personnes automatique ou
   imposé.
4. Les morceaux trop courts pour une empreinte fiable (« Oui. ») rejoignent
   la voix la plus proche, ou à défaut leur voisin dans le temps.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np

from cuvio.core.exceptions import CuvioError

SAMPLE_RATE = 16_000
MODEL_FILE = "speaker_campplus.onnx"
# Regroupement des mots en morceaux.
PIECE_MAX_US = 2_000_000
PIECE_GAP_US = 250_000
# Empreinte fiable à partir de 0,8 s ; utilisable dès 0,35 s.
SOLID_PIECE_US = 800_000
SHORT_PIECE_US = 350_000
# Distance cosinus en dessous de laquelle deux voix sont la même personne.
DEFAULT_THRESHOLD = 0.55
# V0.13.4 : deux groupes dont les voix moyennes se ressemblent à ce point sont
# la même personne (son de vlog : micro loin, écho, intonation qui varie).
MERGE_SIMILARITY = 0.5
MAX_SPEAKERS = 8
# Au plus autant de morceaux dans la classification (temps de calcul).
MAX_SOLID_PIECES = 2_400
# V1.11.0 : relecture mot à mot. Un morceau de 2 s pouvait réunir deux personnes
# qui se coupent la parole (« Oui ! » glissé au milieu) : chaque mot est réécouté
# dans une fenêtre de 0,8 s centrée sur lui.
REFINE_WINDOW_US = 800_000     # mesuré : 69 mots justes sur 72 (1 s : 65, sans : 64)
REFINE_MARGIN = 0.08          # le mot change de personne si nettement plus proche
REFINE_STRONG_MARGIN = 0.1    # un mot seul ne change que si c'est net
MAX_REFINED_UNITS = 4_000

Progress = Callable[[int, str], None]


class SpeakerError(CuvioError):
    """Reconnaissance des personnes impossible."""


# ------------------------------------------------------------------ fbank
def _mel(frequency):
    return 1127.0 * np.log(1.0 + np.asarray(frequency, dtype=np.float64) / 700.0)


def _mel_banks(num_bins: int = 80, fft: int = 512, rate: int = SAMPLE_RATE,
               low: float = 20.0, high: float = -400.0) -> np.ndarray:
    nyquist = rate / 2.0
    high = nyquist + high if high <= 0 else high
    half = fft // 2
    mel_low, mel_high = _mel(low), _mel(high)
    delta = (mel_high - mel_low) / (num_bins + 1)
    mels = _mel(np.arange(half) * rate / fft)
    banks = np.zeros((num_bins, half + 1), dtype=np.float64)
    for index in range(num_bins):
        left = mel_low + index * delta
        center, right = left + delta, left + 2 * delta
        rising = (mels - left) / (center - left)
        falling = (right - mels) / (right - center)
        banks[index, :half] = np.maximum(0.0, np.minimum(rising, falling))
    return banks


_BANKS = _mel_banks()
_FRAME, _SHIFT = 400, 160
_WINDOW = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(_FRAME) / (_FRAME - 1))) ** 0.85


def fbank(samples) -> np.ndarray:
    """Fbank Kaldi (80 bandes, 25 ms / 10 ms, fenêtre de Povey, sans
    « snip edges », 20–7 600 Hz) d'un signal 16 kHz dans [-1, 1]."""

    x = np.asarray(samples, dtype=np.float64)
    count = (len(x) + _SHIFT // 2) // _SHIFT
    if len(x) == 0 or count <= 0:
        return np.zeros((0, 80), dtype=np.float32)
    index = np.arange(_FRAME)[None, :] + (
        _SHIFT * np.arange(count) + _SHIFT // 2 - _FRAME // 2)[:, None]
    index = np.where(index < 0, -index - 1, index)
    index = np.where(index >= len(x), 2 * len(x) - 1 - index, index)
    frames = x[np.clip(index, 0, len(x) - 1)]
    frames = frames - frames.mean(axis=1, keepdims=True)
    frames = np.concatenate(
        [frames[:, :1] - 0.97 * frames[:, :1], frames[:, 1:] - 0.97 * frames[:, :-1]], axis=1)
    spectrum = np.abs(np.fft.rfft(frames * _WINDOW, n=512)) ** 2
    energies = spectrum @ _BANKS.T
    return np.log(np.maximum(energies, np.finfo(np.float32).eps)).astype(np.float32)


# --------------------------------------------------------------- empreintes
def model_path():
    from cuvio.services.bundled_fonts import resource_root

    return resource_root() / "models" / MODEL_FILE


class SpeakerEmbedder:
    """Empreinte de voix (192 valeurs, norme 1) d'un extrait 16 kHz."""

    def __init__(self, path=None) -> None:
        try:
            import onnxruntime as ort  # type: ignore
        except Exception as exc:  # noqa: BLE001
            raise SpeakerError(
                "ONNX Runtime est absent. Relancez INSTALLER_CUVIO.") from exc
        path = path or model_path()
        if not path.is_file():
            raise SpeakerError(f"Modèle de voix introuvable : {path}")
        options = ort.SessionOptions()
        options.log_severity_level = 3
        self.session = ort.InferenceSession(
            str(path), options, providers=["CPUExecutionProvider"])
        self._input = self.session.get_inputs()[0].name

    def embed(self, samples) -> np.ndarray:
        features = fbank(samples)
        if len(features) < 10:
            raise SpeakerError("Extrait trop court.")
        features = features - features.mean(axis=0)
        output = self.session.run(None, {self._input: features[None]})[0][0]
        output = np.asarray(output, dtype=np.float64)
        return output / max(1e-9, float(np.linalg.norm(output)))


# ------------------------------------------------------------------ morceaux
@dataclass
class Piece:
    start_us: int
    end_us: int
    units: list[int]

    @property
    def duration_us(self) -> int:
        return self.end_us - self.start_us


SENTENCE_END = (".", "!", "?", "…", "。", "！", "？")


def sentence_breaks(texts: list[str]) -> set[int]:
    return {i for i, text in enumerate(texts) if str(text).rstrip("»\"') ").endswith(SENTENCE_END)}


def speech_pieces(units: list[tuple[int, int]], *, max_us: int = PIECE_MAX_US,
                  gap_us: int = PIECE_GAP_US, breaks: set[int] | None = None) -> list[Piece]:
    """Mots (ou sous-titres sans mots) consécutifs → morceaux de parole.

    ``breaks`` : mots après lesquels un morceau se termine toujours (fin de
    phrase) : la personne change presque toujours à la fin d'une phrase."""

    breaks = breaks or set()
    order = sorted(range(len(units)), key=lambda i: (units[i][0], units[i][1]))
    pieces: list[Piece] = []
    closed = True
    for index in order:
        start, end = int(units[index][0]), int(units[index][1])
        if end <= start:
            continue
        current = pieces[-1] if pieces else None
        if (
            current is not None
            and not closed
            and start - current.end_us < gap_us
            and max(end, current.end_us) - current.start_us <= max_us
        ):
            current.end_us = max(current.end_us, end)
            current.units.append(index)
        else:
            pieces.append(Piece(start, end, [index]))
        closed = index in breaks
    return pieces


# ----------------------------------------------------------- regroupement
def _agglomerate(embeddings: np.ndarray, weights: np.ndarray, *,
                 num_speakers: int | None, threshold: float) -> np.ndarray:
    """Classification hiérarchique ascendante (lien moyen, distance cosinus)."""

    count = len(embeddings)
    if count == 0:
        return np.zeros(0, dtype=int)
    distance = 1.0 - embeddings @ embeddings.T
    np.fill_diagonal(distance, np.inf)
    sizes = np.ones(count)
    members = [[i] for i in range(count)]
    clusters = count
    target = max(1, int(num_speakers)) if num_speakers else None
    while clusters > 1:
        flat = int(np.argmin(distance))
        a, b = divmod(flat, count)
        if target is not None:
            if clusters <= target:
                break
        elif distance[a, b] > threshold:
            break
        merged = (distance[a] * sizes[a] + distance[b] * sizes[b]) / (sizes[a] + sizes[b])
        distance[a, :] = merged
        distance[:, a] = merged
        distance[a, a] = np.inf
        distance[b, :] = np.inf
        distance[:, b] = np.inf
        sizes[a] += sizes[b]
        members[a].extend(members[b])
        members[b] = []
        clusters -= 1
    labels = np.zeros(count, dtype=int)
    for label, group in enumerate(group for group in members if group):
        labels[group] = label
    return labels


def _centroids(embeddings, weights, labels) -> np.ndarray:
    result = []
    for label in range(int(labels.max()) + 1 if len(labels) else 0):
        mask = labels == label
        if not mask.any():
            result.append(np.zeros(embeddings.shape[1]))
            continue
        centre = (embeddings[mask] * weights[mask, None]).sum(axis=0)
        result.append(centre / max(1e-9, float(np.linalg.norm(centre))))
    return np.asarray(result)


def _compact(labels: np.ndarray) -> np.ndarray:
    mapping: dict[int, int] = {}
    for label in labels:
        mapping.setdefault(int(label), len(mapping))
    return np.asarray([mapping[int(label)] for label in labels], dtype=int)


def cluster_voices(embeddings: np.ndarray, weights: np.ndarray, *,
                   num_speakers: int | None = None,
                   threshold: float = DEFAULT_THRESHOLD) -> np.ndarray:
    """Une étiquette (0, 1, …) par empreinte, numérotée dans l'ordre d'apparition."""

    embeddings = np.asarray(embeddings, dtype=np.float64)
    weights = np.asarray(weights, dtype=np.float64)
    if len(embeddings) == 0:
        return np.zeros(0, dtype=int)
    if num_speakers:
        num_speakers = min(int(num_speakers), len(embeddings))
    labels = _agglomerate(embeddings, weights, num_speakers=None, threshold=threshold)
    total = float(weights.sum())

    def absorb_smallest() -> None:
        nonlocal labels
        spoken = np.bincount(labels, weights=weights)
        small = int(np.argmin(spoken))
        centres = _centroids(embeddings, weights, labels)
        similarity = centres @ centres[small]
        similarity[small] = -np.inf
        labels[labels == small] = int(np.argmax(similarity))
        labels = _compact(labels)

    labels = _compact(labels)
    if num_speakers:
        # Nombre imposé : les plus petites voix rejoignent la plus proche…
        while labels.max() + 1 > num_speakers:
            absorb_smallest()
        # … ou, s'il en manque, on sépare davantage.
        if labels.max() + 1 < num_speakers:
            labels = _agglomerate(embeddings, weights, num_speakers=num_speakers,
                                  threshold=threshold)
    else:
        while labels.max() + 1 > 1:
            # Une même personne coupée en plusieurs groupes : leurs voix
            # moyennes, bien plus fiables que chaque morceau, se ressemblent.
            centres = _centroids(embeddings, weights, labels)
            similarity = centres @ centres.T
            np.fill_diagonal(similarity, -np.inf)
            a, b = divmod(int(np.argmax(similarity)), len(centres))
            if similarity[a, b] >= MERGE_SIMILARITY:
                labels[labels == b] = a
                labels = _compact(labels)
                continue
            # Voix presque muettes (une toux, quelques mots d'un passant) :
            # rattachées à la voix la plus proche.
            spoken = np.bincount(labels, weights=weights)
            if spoken.min() >= max(2.0, 0.04 * total):
                break
            absorb_smallest()
    # Affinage : chaque morceau rejoint la voix dont il est le plus proche.
    for _ in range(3):
        labels = _compact(labels)
        centres = _centroids(embeddings, weights, labels)
        updated = np.argmax(embeddings @ centres.T, axis=1)
        if np.array_equal(updated, labels):
            break
        labels = updated
    return _compact(labels)


# ------------------------------------------------------------------- total
@dataclass
class Diarization:
    unit_speakers: list[int]      # personne de chaque mot / sous-titre (-1 : inconnue)
    count: int
    pieces: int
    # Réservé : voix superposées. Mesuré en V1.11.0 : l'empreinte d'un mélange de
    # deux voix ressemble à la voix la plus forte seulement, elle ne les révèle pas.
    unit_overlap: list[bool] = field(default_factory=list)
    refined: int = 0


def _window(samples: np.ndarray, start_us: int, end_us: int, size_us: int) -> np.ndarray:
    middle = (start_us + end_us) // 2
    half = max(size_us, end_us - start_us) // 2
    first = max(0, int((middle - half) * SAMPLE_RATE // 1_000_000))
    last = min(len(samples), int((middle + half) * SAMPLE_RATE // 1_000_000))
    return samples[first:last]


def refine_units(samples: np.ndarray, units: list[tuple[int, int]], labels: list[int],
                 centres: np.ndarray, embedder, *,
                 cancel_event: threading.Event | None = None) -> tuple[list[int], list[bool], int]:
    """Chaque mot réécouté seul : (personnes corrigées, voix superposées, mots changés)."""

    count = len(units)
    overlap = [False] * count
    if len(centres) < 2 or not count:
        return list(labels), overlap, 0
    order = sorted(range(count), key=lambda i: (units[i][0], units[i][1]))
    if count > MAX_REFINED_UNITS:
        # Montage très long : seulement autour des changements de personne.
        near: set[int] = set()
        for position in range(1, len(order)):
            if labels[order[position]] != labels[order[position - 1]]:
                near.update(order[max(0, position - 4):position + 4])
        candidates = [i for i in order if i in near]
    else:
        candidates = order
    similarity: dict[int, np.ndarray] = {}
    for index in candidates:
        if cancel_event is not None and cancel_event.is_set():
            raise SpeakerError("Reconnaissance annulée.")
        start, end = int(units[index][0]), int(units[index][1])
        chunk = _window(samples, start, end, REFINE_WINDOW_US)
        if len(chunk) < int(SAMPLE_RATE * 0.4) or float(np.abs(chunk).max(initial=0.0)) < 1e-4:
            continue
        try:
            similarity[index] = centres @ embedder.embed(chunk)
        except SpeakerError:
            continue
    proposed = list(labels)
    margins = [0.0] * count
    for index, values in similarity.items():
        first = int(np.argmax(values))
        current = labels[index]
        if current < 0 or current >= len(values) or first == current:
            continue
        margin = float(values[first] - values[current])
        if margin >= REFINE_MARGIN and values[first] >= 0.3:
            proposed[index] = first
            margins[index] = margin
    result = list(labels)
    changed = 0
    position = 0
    while position < len(order):
        index = order[position]
        if proposed[index] == labels[index]:
            position += 1
            continue
        run = [index]
        while position + len(run) < len(order):
            following = order[position + len(run)]
            if proposed[following] != proposed[index] or proposed[following] == labels[following]:
                break
            run.append(following)
        if len(run) >= 2 or margins[index] >= REFINE_STRONG_MARGIN:
            for unit in run:
                result[unit] = proposed[unit]
            changed += len(run)
        position += len(run)
    return result, overlap, changed


def diarize(
    samples,
    units: list[tuple[int, int]],
    *,
    num_speakers: int | None = None,
    threshold: float = DEFAULT_THRESHOLD,
    embedder: SpeakerEmbedder | None = None,
    breaks: set[int] | None = None,
    progress: Progress | None = None,
    cancel_event: threading.Event | None = None,
) -> Diarization:
    """``samples`` : son mono 16 kHz du montage ; ``units`` : (début, fin) en µs."""

    samples = np.asarray(samples, dtype=np.float32)
    pieces = speech_pieces(units, breaks=breaks)
    if not pieces:
        return Diarization([-1] * len(units), 0, 0)
    # Trop de morceaux : on les allonge (calcul borné pour les très longs montages).
    solid = [p for p in pieces if p.duration_us >= SOLID_PIECE_US]
    if len(solid) > MAX_SOLID_PIECES:
        pieces = speech_pieces(units, max_us=PIECE_MAX_US * 2, breaks=breaks)
    embedder = embedder or SpeakerEmbedder()
    vectors: dict[int, np.ndarray] = {}
    usable = [i for i, p in enumerate(pieces) if p.duration_us >= SHORT_PIECE_US]
    for done, index in enumerate(usable):
        if cancel_event is not None and cancel_event.is_set():
            raise SpeakerError("Reconnaissance annulée.")
        piece = pieces[index]
        first = int(piece.start_us * SAMPLE_RATE // 1_000_000)
        last = int(piece.end_us * SAMPLE_RATE // 1_000_000)
        chunk = samples[max(0, first):min(len(samples), last)]
        if len(chunk) < SAMPLE_RATE // 4 or float(np.abs(chunk).max(initial=0.0)) < 1e-4:
            continue
        vectors[index] = embedder.embed(chunk)
        if progress is not None and (done % 20 == 0 or done + 1 == len(usable)):
            progress(5 + round(85 * (done + 1) / max(1, len(usable))),
                     f"Écoute des voix… {done + 1}/{len(usable)}")
    solid_ids = [i for i in vectors if pieces[i].duration_us >= SOLID_PIECE_US]
    if not solid_ids:
        solid_ids = list(vectors)
    if not solid_ids:
        return Diarization([-1] * len(units), 0, len(pieces))
    embeddings = np.asarray([vectors[i] for i in solid_ids])
    weights = np.asarray([pieces[i].duration_us / 1_000_000 for i in solid_ids])
    if progress is not None:
        progress(92, "Regroupement des voix…")
    labels = cluster_voices(embeddings, weights, num_speakers=num_speakers,
                            threshold=threshold)
    piece_label: dict[int, int] = dict(zip(solid_ids, (int(v) for v in labels)))
    centres = _centroids(embeddings, weights, labels)
    for index, vector in vectors.items():          # morceaux courts
        if index not in piece_label:
            piece_label[index] = int(np.argmax(centres @ vector))
    known = sorted(piece_label)
    for index in range(len(pieces)):               # trop courts : le voisin
        if index in piece_label or not known:
            continue
        piece = pieces[index]

        def gap(other: int) -> int:
            neighbour = pieces[other]
            if neighbour.end_us <= piece.start_us:
                return piece.start_us - neighbour.end_us
            return max(0, neighbour.start_us - piece.end_us)

        nearest = min(known, key=gap)
        piece_label[index] = piece_label[nearest]
    unit_speakers = [-1] * len(units)
    for index, piece in enumerate(pieces):
        for unit in piece.units:
            unit_speakers[unit] = piece_label.get(index, -1)
    overlap = [False] * len(units)
    refined = 0
    if len(centres) >= 2:
        if progress is not None:
            progress(94, "Réécoute mot à mot des changements de personne…")
        unit_speakers, overlap, refined = refine_units(
            samples, units, unit_speakers, centres, embedder, cancel_event=cancel_event)
    count = len({label for label in unit_speakers if label >= 0})
    return Diarization(unit_speakers, count, len(pieces), overlap, refined)


def load_wav_mono16k(path) -> np.ndarray:
    """WAV 16 bits mono 16 kHz rendu par ``render_audio_mix``."""

    import wave

    with wave.open(str(path), "rb") as handle:
        rate, channels, width = (handle.getframerate(), handle.getnchannels(),
                                 handle.getsampwidth())
        data = handle.readframes(handle.getnframes())
    if width != 2:
        raise SpeakerError("Format audio inattendu.")
    samples = np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1)
    if rate != SAMPLE_RATE and len(samples):
        positions = np.arange(0, len(samples) * SAMPLE_RATE // rate) * rate / SAMPLE_RATE
        samples = np.interp(positions, np.arange(len(samples)), samples).astype(np.float32)
    return samples


__all__ = [
    "DEFAULT_THRESHOLD",
    "Diarization",
    "MAX_SPEAKERS",
    "MODEL_FILE",
    "Piece",
    "SpeakerEmbedder",
    "SpeakerError",
    "cluster_voices",
    "diarize",
    "fbank",
    "load_wav_mono16k",
    "model_path",
    "speech_pieces",
]
