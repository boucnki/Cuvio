"""V0.19.0 : multicam — synchroniser plusieurs caméras (et un son à part) par le son.

Idée de Clément (2026-12-03) : une interview filmée à deux caméras (plan large,
plan serré), ou une caméra par personne, avec parfois un micro à part ; on
veut caler tout ça, puis monter en changeant d'angle (à la main en V0.19.0,
automatiquement selon qui parle en V0.19.1).

Synchronisation : toutes les caméras entendent la même scène. On cherche le
décalage qui superpose leurs sons, en deux passes :

1. **grossière**, sur l'enveloppe du son (100 valeurs par seconde, différence
   positive = attaques des syllabes et des bruits), corrélée sur toute la durée :
   insensible au micro, au volume et à la couleur du son ;
2. **fine**, GCC-PHAT sur le son à 8 kHz autour du passage le plus riche, dans
   ± 60 ms du résultat grossier : précision d'un quart de milliseconde.

La confiance compare le pic de corrélation au deuxième pic (hors voisinage) :
sous ``MIN_CONFIDENCE`` l'angle est signalé « à caler à la main ». Un média sans
son est posé au début (confiance 0).

Tout est pur (numpy + FFmpeg en sous-processus) : appelable dans un fil.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np

ENVELOPE_RATE = 100           # valeurs par seconde
FINE_RATE = 8000
FINE_WINDOW_S = 20.0
FINE_SEARCH_S = 0.06
MIN_CONFIDENCE = 1.6          # pic / deuxième pic (sans rapport : ~1,0 ; calé : 3 et plus)
MAX_DECODE_S = 3 * 3600


@dataclass
class AngleSync:
    media_id: str
    name: str
    start_us: int = 0            # où la source commence sur la séquence (avant normalisation)
    confidence: float = 0.0
    method: str = "son"         # son | reference | debut | manuel
    duration_us: int = 0
    has_video: bool = True
    has_audio: bool = True
    audio_score: float = 0.0     # V0.19.3 : netteté du son (pour choisir le son principal)
    via: str = ""                # V0.19.3 : calé sur une autre caméra que la référence

    @property
    def reliable(self) -> bool:
        return self.method in ("reference", "manuel") or self.confidence >= MIN_CONFIDENCE

    def to_dict(self) -> dict:
        return {"media_id": self.media_id, "name": self.name, "start_us": int(self.start_us),
                "confidence": round(float(self.confidence), 2), "method": self.method}


@dataclass
class SyncResult:
    reference_id: str
    angles: list[AngleSync] = field(default_factory=list)

    def normalized(self) -> list[AngleSync]:
        """Décalages ramenés pour que la première source commence à 0."""

        if not self.angles:
            return []
        first = min(a.start_us for a in self.angles)
        for angle in self.angles:
            angle.start_us -= first
        return self.angles


# -- son ------------------------------------------------------------------------------


def decode_audio(ffmpeg: str, path: str, rate: int, *, max_seconds: float = MAX_DECODE_S,
                 start_s: float = 0.0) -> np.ndarray:
    """Son mono à ``rate`` Hz (float32, −1..1) ; tableau vide si pas de son."""

    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    command = [ffmpeg, "-v", "error", "-nostdin"]
    if start_s > 0:
        command += ["-ss", f"{start_s:.3f}"]
    command += ["-t", f"{max_seconds:.1f}", "-i", str(path), "-vn", "-ac", "1",
                "-ar", str(int(rate)), "-f", "f32le", "-"]
    try:
        done = subprocess.run(command, capture_output=True, timeout=900, creationflags=flags)
    except (OSError, subprocess.SubprocessError):
        return np.zeros(0, np.float32)
    if done.returncode != 0 or not done.stdout:
        return np.zeros(0, np.float32)
    data = np.frombuffer(done.stdout, dtype=np.float32)
    return data[: len(data)].copy()


def audio_quality(samples: np.ndarray, rate: int) -> float:
    """V0.19.3 : note d'un son pour servir de son principal (plus haut = mieux).

    Écart entre les passages forts et le bruit de fond (dB, plafonné à 45), moins
    la saturation, plus un peu pour la durée. Un micro proche ou une table de
    mixage ont un fond bas et une bonne dynamique ; le micro d'une caméra au fond
    de la salle a un fond haut (réverbération) ou sature."""

    if samples.size < rate:
        return 0.0
    hop = max(1, rate // 20)
    count = samples.size // hop
    frames = samples[: count * hop].reshape(count, hop).astype(np.float64)
    level = 20.0 * np.log10(np.maximum(np.sqrt(np.mean(frames * frames, axis=1)), 1e-6))
    live = level[level > -70.0]
    if live.size < 20:
        return 0.0
    spread = float(np.percentile(live, 95) - np.percentile(live, 10))
    clipped = float(np.mean(np.abs(samples) > 0.985))
    minutes = samples.size / rate / 60.0
    return round(min(45.0, spread) - 400.0 * clipped + min(3.0, minutes), 2)


def best_audio(angles: list["AngleSync"]) -> str | None:
    """Le son principal automatique : un fichier son à part (micro, table de
    mixage) d'abord, sinon le son le plus net des caméras."""

    with_audio = [a for a in angles if a.has_audio and a.method != "debut"]
    if not with_audio:
        return None
    return max(with_audio, key=lambda a: (not a.has_video, a.audio_score,
                                          a.duration_us)).media_id


def onset_envelope(samples: np.ndarray, rate: int, out_rate: int = ENVELOPE_RATE) -> np.ndarray:
    """Attaques du son (énergie qui monte), normalisées : ce que deux micros
    différents entendent pareil."""

    hop = max(1, rate // out_rate)
    count = len(samples) // hop
    if count < 4:
        return np.zeros(0, np.float32)
    frames = samples[: count * hop].reshape(count, hop)
    energy = np.log1p(1000.0 * np.sqrt(np.mean(frames * frames, axis=1)))
    onset = np.maximum(0.0, np.diff(energy, prepend=energy[0]))
    onset = onset - onset.mean()
    norm = float(np.linalg.norm(onset)) or 1.0
    return (onset / norm).astype(np.float32)


def _correlate(a: np.ndarray, b: np.ndarray, *, phat: bool) -> np.ndarray:
    """Corrélation croisée complète ; index k ↔ décalage k − (len(b) − 1) : b
    décalé de ce nombre d'échantillons se superpose à a."""

    size = 1
    while size < len(a) + len(b):
        size *= 2
    fa = np.fft.rfft(a, size)
    fb = np.fft.rfft(b, size)
    cross = fa * np.conj(fb)
    if phat:
        cross /= np.maximum(np.abs(cross), 1e-9)
    full = np.fft.irfft(cross, size)
    # réordonne : décalages négatifs puis positifs
    return np.concatenate([full[-(len(b) - 1):], full[: len(a)]]) if len(b) > 1 else full[: len(a)]


def _confidence(curve: np.ndarray, peak: int, guard: int) -> float:
    values = np.abs(curve)
    top = float(values[peak])
    masked = values.copy()
    masked[max(0, peak - guard): peak + guard + 1] = 0.0
    second = float(masked.max()) if masked.size else 0.0
    return top / second if second > 1e-12 else 99.0


def coarse_offset(reference: np.ndarray, other: np.ndarray) -> tuple[float, float]:
    """(décalage en secondes, confiance) : ``other`` commence à ce temps du
    ``reference`` (négatif : avant lui)."""

    if len(reference) < 50 or len(other) < 50:
        return 0.0, 0.0
    curve = _correlate(reference, other, phat=False)
    peak = int(np.argmax(curve))
    lag = peak - (len(other) - 1)
    return lag / ENVELOPE_RATE, _confidence(curve, peak, guard=ENVELOPE_RATE // 2)


AGREEMENT_MIN_S = 18.0
AGREEMENT_TOLERANCE_S = 0.05


def agreement_confidence(reference: np.ndarray, other: np.ndarray, offset_s: float,
                         confidence: float) -> float:
    """V0.19.1 : la musique se répète (même motif à chaque mesure) : le pic de
    corrélation n'est alors qu'à peine plus haut que le suivant (1,7 à 2,2 sur le
    concert de test, alors que le calage était juste à l'image près). On recale
    chaque tiers du média séparément : s'ils tombent au même endroit, le calage
    est sûr ; s'ils se contredisent, il est douteux."""

    piece = len(other) // 3
    if piece < AGREEMENT_MIN_S / 3 * ENVELOPE_RATE or len(reference) < 50:
        return confidence
    agree = tested = 0
    for k in range(3):
        part = other[k * piece:(k + 1) * piece]
        if not np.any(part):
            continue
        expected = offset_s + k * piece / ENVELOPE_RATE
        # V0.19.3 : seuls les tiers qui tombent pendant la référence comptent (une
        # caméra qui ne filme qu'en partie avec elle n'est plus jugée douteuse)
        overlap = min(len(reference) / ENVELOPE_RATE, expected + piece / ENVELOPE_RATE) \
            - max(0.0, expected)
        if overlap < min(5.0, 0.5 * piece / ENVELOPE_RATE):
            continue
        tested += 1
        found, _c = coarse_offset(reference, part - part.mean())
        if abs(found - expected) <= AGREEMENT_TOLERANCE_S:
            agree += 1
    if agree >= 2:
        return max(confidence, 3.0 + agree - 2)
    if agree == 1 and tested == 1:
        return max(confidence, 2.0)
    if agree == 0 and tested and confidence < 2.5:
        return min(confidence, MIN_CONFIDENCE - 0.1)
    return confidence


def _richest_window(samples: np.ndarray, rate: int, seconds: float) -> int:
    """Début (échantillon) du passage le plus « bavard » de ``seconds`` s."""

    length = int(seconds * rate)
    if len(samples) <= length:
        return 0
    hop = rate // 4
    count = len(samples) // hop
    energy = np.sqrt(np.mean(samples[: count * hop].reshape(count, hop) ** 2, axis=1))
    onset = np.maximum(0.0, np.diff(np.log1p(1000 * energy), prepend=0.0))
    span = max(1, length // hop)
    window = np.convolve(onset, np.ones(span), mode="valid")
    return int(np.argmax(window)) * hop


def fine_offset(reference: np.ndarray, other: np.ndarray, coarse_s: float, rate: int = FINE_RATE,
                *, window_s: float = FINE_WINDOW_S, search_s: float = FINE_SEARCH_S
                ) -> tuple[float, float] | None:
    """Affine ``coarse_s`` par GCC-PHAT sur un passage commun riche."""

    shift = int(round(coarse_s * rate))
    # passage commun : temps t du reference ↔ t − shift dans other
    lo = max(0, shift)
    hi = min(len(reference), shift + len(other))
    if hi - lo < rate * 2:
        return None
    common = reference[lo:hi]
    start = lo + _richest_window(common, rate, min(window_s, (hi - lo) / rate))
    length = min(int(window_s * rate), hi - start)
    margin = int(search_s * rate)
    a = reference[start:start + length]
    b_start = start - shift - margin
    b_lo = max(0, b_start)
    b = other[b_lo: start - shift + length + margin]
    if len(a) < rate or len(b) < rate:
        return None
    curve = _correlate(b, a, phat=True)          # a cherché dans b
    zero = len(a) - 1
    # positions admissibles : a commence dans b entre 0 et 2 * margin
    expected = (start - shift) - b_lo
    lo_idx = max(0, zero + expected - margin)
    hi_idx = min(len(curve), zero + expected + margin + 1)
    if hi_idx <= lo_idx:
        return None
    window = curve[lo_idx:hi_idx]
    peak = lo_idx + int(np.argmax(window))
    found = peak - zero                          # a est à found dans b
    # a (reference à start) ↔ b à found → other à b_lo + found
    other_at = b_lo + found
    offset = (start - other_at) / rate
    return offset, _confidence(curve[lo_idx:hi_idx], peak - lo_idx, guard=int(0.004 * rate))


# -- synchronisation de plusieurs médias ----------------------------------------------------


def synchronize(medias: list, *, ffmpeg: str, reference_id: str | None = None,
                progress: Callable[[int, str], None] | None = None,
                cancel: Callable[[], bool] | None = None,
                decode: Callable | None = None) -> SyncResult:
    """Cale chaque média sur le ``reference`` (le plus long avec du son, par
    défaut). ``decode(media, rate)`` remplace FFmpeg dans les tests."""

    def say(percent: int, text: str) -> None:
        if progress is not None:
            progress(percent, text)

    def load(media, rate):
        if decode is not None:
            return decode(media, rate)
        if not media.has_audio:
            return np.zeros(0, np.float32)
        return decode_audio(ffmpeg, media.source_path, rate)

    with_audio = [m for m in medias if m.has_audio]
    if reference_id is None or not any(m.id == reference_id for m in with_audio):
        # un fichier son à part (table de mixage, micro) qui couvre presque toute la
        # scène entend tout : la meilleure référence ; sinon le plus long
        longest = max((m.duration_us for m in with_audio), default=0)
        reference_id = (max(with_audio, key=lambda m: (
            not m.has_video and m.duration_us >= 0.8 * longest, m.duration_us)).id
            if with_audio else medias[0].id)
    reference = next(m for m in medias if m.id == reference_id)
    result = SyncResult(reference_id)
    say(2, f"J'écoute {reference.filename}…")
    ref_fine = load(reference, FINE_RATE)
    ref_env = onset_envelope(ref_fine, FINE_RATE)
    # V0.19.3 : enveloppes gardées pour recaler en chaîne (le son complet d'une
    # heure à 8 kHz ferait ~115 Mo par caméra : il est relu seulement si besoin)
    envelopes: dict[str, np.ndarray] = {}
    by_id = {m.id: m for m in medias}
    total = max(1, len(medias) - 1)
    done = 0
    for media in medias:
        angle = AngleSync(media.id, media.filename, duration_us=int(media.duration_us),
                          has_video=bool(media.has_video and not media.is_image),
                          has_audio=bool(media.has_audio))
        result.angles.append(angle)
        if media.id == reference_id:
            angle.method, angle.confidence = "reference", 99.0
            angle.audio_score = audio_quality(ref_fine, FINE_RATE)
            continue
        if cancel is not None and cancel():
            break
        done += 1
        say(5 + int(90 * done / total), f"Je cale {media.filename}…")
        samples = load(media, FINE_RATE)
        if len(samples) < FINE_RATE or len(ref_fine) < FINE_RATE:
            angle.method, angle.confidence = "debut", 0.0
            continue
        angle.audio_score = audio_quality(samples, FINE_RATE)
        other_env = onset_envelope(samples, FINE_RATE)
        envelopes[media.id] = other_env
        coarse, confidence = coarse_offset(ref_env, other_env)
        offset = coarse
        fine = fine_offset(ref_fine, samples, coarse)
        if fine is not None and abs(fine[0] - coarse) <= FINE_SEARCH_S + 0.02:
            offset = fine[0]
        confidence = agreement_confidence(ref_env, other_env, coarse, confidence)
        angle.start_us = int(round(offset * 1_000_000))
        angle.confidence = float(confidence)
        angle.method = "son"
    # V0.19.3 : une caméra qui n'entend pas assez la référence (loin d'elle, ou
    # qui ne filme qu'une partie) est recalée sur une autre caméra déjà sûre
    envelopes[reference_id] = ref_env
    sure = [a for a in result.angles if a.method in ("reference", "son")
            and a.confidence >= MIN_CONFIDENCE and a.media_id in envelopes]
    for angle in result.angles:
        if cancel is not None and cancel():
            break
        if angle.method != "son" or angle.confidence >= MIN_CONFIDENCE:
            continue
        env_b = envelopes.get(angle.media_id)
        if env_b is None:
            continue
        found = None
        for anchor in sure:
            if anchor.media_id == angle.media_id:
                continue
            env_a = envelopes[anchor.media_id]
            coarse, conf = coarse_offset(env_a, env_b)
            conf = agreement_confidence(env_a, env_b, coarse, conf)
            if found is None or conf > found[0]:
                found = (conf, anchor, coarse)
        best = None
        if found is not None and found[0] > angle.confidence and found[0] >= MIN_CONFIDENCE:
            conf, anchor, coarse = found
            base = ref_fine if anchor.method == "reference" else load(by_id[anchor.media_id],
                                                                      FINE_RATE)
            samples = load(by_id[angle.media_id], FINE_RATE)
            fine = fine_offset(base, samples, coarse)
            offset = fine[0] if fine is not None and abs(fine[0] - coarse) <= \
                FINE_SEARCH_S + 0.02 else coarse
            best = (conf, anchor.start_us + int(round(offset * 1_000_000)), anchor.name)
        if best is not None and best[0] > angle.confidence and best[0] >= MIN_CONFIDENCE:
            angle.confidence = float(best[0])
            angle.start_us = int(best[1])
            angle.via = best[2]
    say(100, "Synchronisation terminée.")
    return result


__all__ = ["AngleSync", "SyncResult", "synchronize", "coarse_offset", "fine_offset",
           "agreement_confidence", "audio_quality", "best_audio",
           "onset_envelope", "decode_audio", "MIN_CONFIDENCE"]
