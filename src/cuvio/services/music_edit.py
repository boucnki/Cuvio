"""Montage calé sur la musique (V0.15.0).

On choisit une musique et des rushs ; Cuvio :

1. analyse la musique : temps (``track_beats``), tempo, premier temps des
   mesures, énergie de chaque temps (forte = refrain, « drop ») ;
2. analyse chaque rush en petites images (4 par seconde) : netteté, mouvement,
   lumière, changements de plan à l'intérieur du rush → une courbe
   d'« intérêt » et les passages utilisables (début et fin de prise exclus,
   passages flous ou noirs écartés) ;
3. découpe la musique en plans : musique rapide et énergique = beaucoup de
   plans courts (un ou deux temps), passage calme = plans longs (une ou deux
   mesures) ; les coupes tombent sur les temps, les plans longs sur le premier
   temps d'une mesure. Curseur Calme / Auto / Énergique ;
4. s'il n'y a pas assez de rushs pour toute la musique, ne garde que la
   meilleure partie (la plus énergique, calée sur une mesure) ; indique les
   secondes de rushs conseillées ;
5. choisit pour chaque plan le meilleur moment d'un rush : les plans les plus
   énergiques choisissent en premier (mouvement), les calmes préfèrent les
   images stables et nettes ; jamais deux fois le même passage, jamais deux
   plans voisins du même rush quand on peut l'éviter.

Rien ici ne dépend de Qt : la fenêtre lance ``analyze_music`` et
``analyze_rush`` en arrière-plan, puis ``plan_music_edit`` (instantané) à
chaque réglage.
"""

from __future__ import annotations

import math
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from cuvio.services.hardware_profile import decode_hwaccel_arguments
from cuvio.services.beat_detection import (
    HOP, SAMPLE_RATE, decode_mono, onset_strength, track_beats,
)

ANALYSIS_FPS = 4.0
FRAME_SIDE = 96
EDGE_TRIM_S = 0.4          # début / fin de prise (bougé du déclenchement)
MIN_SHOT_S = 0.33
USED_GAP_S = 0.05        # écart entre deux passages pris dans le même rush
MIN_PART_S = 8.0
IDEAL_FOOTAGE_FACTOR = 3.0     # de quoi choisir les meilleurs moments
MIN_FOOTAGE_FACTOR = 1.4       # le strict nécessaire, sans répéter un passage

PACE_FACTORS = {"calme": 1.6, "auto": 1.0, "energique": 0.62}
PACE_LABELS = {"calme": "Calme", "auto": "Auto", "energique": "Énergique"}


# -- musique ------------------------------------------------------------------------

@dataclass(slots=True)
class MusicAnalysis:
    duration_s: float
    beats: list[float]
    bpm: float
    downbeat_phase: int = 0
    # Énergie de chaque temps, 0 (calme) à 1 (le plus fort du morceau).
    energy: list[float] = field(default_factory=list)

    @property
    def beat_period(self) -> float:
        return 60.0 / self.bpm if self.bpm > 0 else 0.5

    def is_downbeat(self, index: int) -> bool:
        return (index - self.downbeat_phase) % 4 == 0

    def energy_at(self, time_s: float) -> float:
        if not self.beats or not self.energy:
            return 0.5
        index = int(np.searchsorted(np.asarray(self.beats), time_s, side="right")) - 1
        return float(self.energy[max(0, min(len(self.energy) - 1, index))])

    def describe(self) -> str:
        return f"{self.bpm:.0f} BPM, {len(self.beats)} temps, {format_seconds(self.duration_s)}"


def _regular_grid(duration_s: float, period: float = 0.5) -> list[float]:
    count = max(1, int(duration_s / period))
    return [round(i * period, 4) for i in range(count)]


FINE_HOP = 64          # 5,8 ms à 11 025 Hz : précision des temps
FINE_WINDOW = 512
ONSET_BIAS_S = 0.015


def fine_onsets(samples: np.ndarray) -> tuple[np.ndarray, float]:
    """Enveloppe des attaques à pas fin (5,8 ms) et durée d'un pas (s)."""

    data = np.asarray(samples, np.float32)
    count = (data.size - FINE_WINDOW) // FINE_HOP
    if count < 8:
        return np.zeros(0), FINE_HOP / SAMPLE_RATE
    window = np.hanning(FINE_WINDOW).astype(np.float32)
    flux = np.zeros(count, np.float64)
    previous = None
    for begin in range(0, count, 2048):                    # par blocs : peu de mémoire
        end = min(count, begin + 2048)
        index = np.arange(FINE_WINDOW)[None, :] + FINE_HOP * np.arange(begin, end)[:, None]
        spectrum = np.log1p(50.0 * np.abs(np.fft.rfft(data[index] * window, axis=1)))
        joined = spectrum if previous is None else np.vstack([previous, spectrum])
        rise = np.maximum(0.0, np.diff(joined, axis=0)).sum(axis=1)
        flux[begin + (1 if previous is None else 0):end] = rise
        previous = spectrum[-1:]
    flux -= np.convolve(flux, np.ones(87) / 87.0, mode="same")
    return np.maximum(flux, 0.0), FINE_HOP / SAMPLE_RATE


def _fold(envelope: np.ndarray, step: float, period: float, lo: int = 0, hi: int | None = None,
          bins: int | None = None) -> np.ndarray:
    """Enveloppe repliée sur une période : moyenne par position dans le temps."""

    hi = envelope.size if hi is None else hi
    bins = bins or max(8, int(round(period / 0.004)))
    times = (np.arange(lo, hi) * step + FINE_WINDOW / (2.0 * SAMPLE_RATE))
    position = ((times % period) / period * bins).astype(np.int64) % bins
    total = np.bincount(position, weights=envelope[lo:hi], minlength=bins)
    seen = np.maximum(1, np.bincount(position, minlength=bins))
    return total / seen


def regular_beat_grid(samples: np.ndarray, beats: list[float], duration: float
                      ) -> tuple[list[float], float] | None:
    """V0.16.2 : temps à tempo constant quand la musique est régulière.

    Le suiveur de temps date chaque temps à ±12 ms (pas de 23 ms) avec ~20 ms de
    retard, et son tempo affiché était faux (117,5 au lieu de 120 chez Clément).
    Ici : tempo au 1/100 de BPM et phase à 4 ms près sur l'enveloppe fine, puis
    contrôle par tranches de 16 s que la musique ne dérive pas. None si elle
    n'est pas régulière (musique jouée sans métronome) : on garde le suiveur."""

    if len(beats) < 16:
        return None
    envelope, step = fine_onsets(samples)
    if envelope.size < 400 or float(envelope.max()) <= 0:
        return None
    guess = (beats[-1] - beats[0]) / (len(beats) - 1)
    best = (-1.0, guess)
    for period in np.arange(guess * 0.965, guess * 1.035, 0.0002):
        score = float(_fold(envelope, step, period).max())
        if score > best[0]:
            best = (score, float(period))
    for period in np.arange(best[1] - 0.0003, best[1] + 0.0003, 0.00002):
        score = float(_fold(envelope, step, period).max())
        if score > best[0]:
            best = (score, float(period))
    period = best[1]
    folded = _fold(envelope, step, period)
    bins = folded.size
    peak = int(np.argmax(folded))
    if folded[peak] < 2.0 * float(np.median(folded)) + 1e-9:
        return None                                   # pas de pulsation nette
    # Une attaque fait monter le spectre avant d'atteindre le centre de la
    # fenêtre d'analyse : ~15 ms d'avance mesurés sur des coups connus.
    phase = (peak + 0.5) / bins * period + ONSET_BIAS_S
    # Dérive : la même position dans chaque tranche de 16 s ?
    span = max(int(4.0 / step), min(int(16.0 / step), envelope.size // 3))  # morceau court : 3 tranches
    checked = stable = 0
    for lo in range(0, envelope.size - span // 2, span):
        local = _fold(envelope, step, period, lo, min(envelope.size, lo + span), bins)
        if local.max() < 1.5 * (np.median(local) + 1e-9):
            continue                                  # passage sans rythme : ne compte pas
        checked += 1
        shift = (int(np.argmax(local)) - peak + bins // 2) % bins - bins // 2
        if abs(shift) * period / bins <= 0.03:
            stable += 1
    if checked < 2 or stable < 0.8 * checked:
        return None
    first = phase - np.floor(phase / period) * period
    grid = [round(float(t), 4) for t in np.arange(first, duration - 0.05, period)]
    tracked = np.asarray(beats)
    near = np.abs(((tracked - first) / period + 0.5) % 1.0 - 0.5) * period
    if float(np.mean(near <= 0.07)) < 0.6:
        return None                                   # le suiveur suit autre chose
    return grid, period


def downbeat_phase(samples: np.ndarray, beats: list[float]) -> int:
    """V0.16.2 : lequel des 4 temps est le premier de la mesure.

    Avant : le temps qui portait le plus d'attaques, c'est-à-dire la caisse
    claire (temps 2 et 4) : toutes les coupes du montage de Clément tombaient à
    contretemps de la grosse caisse. Maintenant : le grave (grosse caisse,
    basse) et les changements d'accord, qui tombent sur le premier temps."""

    size = 2048
    if len(beats) < 8 or samples.size < size * 4:
        return 0
    data = np.asarray(samples, np.float32)
    freqs = np.fft.rfftfreq(size, 1.0 / SAMPLE_RATE)
    low_band = (freqs >= 35) & (freqs <= 130)
    tone_band = (freqs >= 60) & (freqs <= 2000)
    notes = (np.round(12 * np.log2(np.maximum(freqs[tone_band], 1.0) / 440.0)) % 12).astype(int)
    window = np.hanning(size).astype(np.float32)
    low, chroma = [], []
    for beat in beats:
        begin = int(beat * SAMPLE_RATE)
        chunk = data[begin:begin + size]
        if chunk.size < size:
            break
        spectrum = np.abs(np.fft.rfft(chunk * window))
        low.append(float(spectrum[low_band].sum()))
        tones = np.bincount(notes, weights=spectrum[tone_band], minlength=12)
        chroma.append(tones / (tones.sum() + 1e-9))
    if len(low) < 8:
        return 0
    low_values = np.asarray(low)
    change = np.concatenate([[0.0], np.abs(np.diff(np.asarray(chroma), axis=0)).sum(axis=1)])
    low_mean, change_mean = float(low_values.mean()) + 1e-9, float(change.mean()) + 1e-9
    scores = [
        float(low_values[k::4].mean()) / low_mean + 0.8 * float(change[k::4].mean()) / change_mean
        for k in range(4)
    ]
    return int(np.argmax(scores))


def music_from_samples(samples: np.ndarray, duration_s: float | None = None) -> MusicAnalysis:
    """Analyse d'un son mono à ``SAMPLE_RATE`` (séparée pour les tests)."""

    duration = float(duration_s if duration_s is not None else samples.size / SAMPLE_RATE)
    beats = [b for b in track_beats(samples) if b < duration - 0.05]
    if len(beats) >= 8:
        period = float((beats[-1] - beats[0]) / (len(beats) - 1))
        regular = regular_beat_grid(samples, beats, duration)
        if regular is not None:
            beats, period = regular
    else:
        period = 0.5
        beats = _regular_grid(duration, period)
    bpm = 60.0 / max(0.2, period)
    phase = downbeat_phase(samples, beats) if len(beats) >= 8 else 0
    # Énergie par temps : RMS du son entre deux temps, lissée sur une mesure.
    edges = [*beats, duration]
    rms = []
    for start, end in zip(edges[:-1], edges[1:]):
        a, b = int(start * SAMPLE_RATE), max(int(start * SAMPLE_RATE) + 1, int(end * SAMPLE_RATE))
        chunk = samples[a:b]
        rms.append(float(np.sqrt(np.mean(chunk.astype(np.float64) ** 2))) if chunk.size else 0.0)
    values = np.asarray(rms, np.float64)
    if values.size:
        kernel = np.ones(4) / 4.0
        smooth = np.convolve(np.pad(values, 2, mode="edge"), kernel, mode="same")[2:-2]
        low, high = np.percentile(smooth, 5), np.percentile(smooth, 95)
        energy = np.clip((smooth - low) / max(1e-9, high - low), 0.0, 1.0)
    else:
        energy = np.zeros(0)
    return MusicAnalysis(duration, [float(b) for b in beats], round(bpm, 1), phase,
                         [round(float(e), 4) for e in energy])


def analyze_music(path: str | Path, duration_s: float) -> MusicAnalysis:
    samples = decode_mono(path, 0.0, max(1.0, float(duration_s)) + 0.5)
    return music_from_samples(samples, float(duration_s))


# -- rushs ----------------------------------------------------------------------------

@dataclass(slots=True)
class RushAnalysis:
    media_id: str
    name: str
    duration_s: float
    fps: float = ANALYSIS_FPS
    # Une valeur par image analysée (0..1).
    interest: list[float] = field(default_factory=list)
    motion: list[float] = field(default_factory=list)
    # Passages utilisables (secondes), sans changement de plan à l'intérieur.
    segments: list[tuple[float, float]] = field(default_factory=list)
    is_image: bool = False
    # V0.15.1 : visages (0..1 : taille, face à la caméra) et position
    # horizontale du visage principal (0..1, -1 sans visage), par image.
    faces: list[float] = field(default_factory=list)
    face_x: list[float] = field(default_factory=list)

    @property
    def has_faces(self) -> bool:
        return any(value > 0.15 for value in self.faces)

    def face_center(self, start_s: float, end_s: float) -> float | None:
        """Position horizontale moyenne du visage sur un passage, ou None."""

        if not self.face_x:
            return None
        a = max(0, int(start_s * self.fps))
        b = min(len(self.face_x), max(a + 1, int(math.ceil(end_s * self.fps))))
        values = [x for x in self.face_x[a:b] if x >= 0]
        if len(values) < max(1, (b - a) // 3):
            return None
        return float(np.median(values))

    def to_dict(self) -> dict:
        return {
            "media_id": self.media_id, "name": self.name, "duration_s": self.duration_s,
            "fps": self.fps, "interest": self.interest, "motion": self.motion,
            "segments": [list(item) for item in self.segments], "is_image": self.is_image,
            "faces": self.faces, "face_x": self.face_x,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "RushAnalysis":
        return cls(
            str(data.get("media_id", "")), str(data.get("name", "")),
            float(data.get("duration_s", 0.0)), float(data.get("fps", ANALYSIS_FPS)),
            [float(v) for v in data.get("interest", [])],
            [float(v) for v in data.get("motion", [])],
            [(float(a), float(b)) for a, b in data.get("segments", [])],
            bool(data.get("is_image", False)),
            [float(v) for v in data.get("faces", [])],
            [float(v) for v in data.get("face_x", [])],
        )

    @property
    def usable_s(self) -> float:
        return float(sum(end - start for start, end in self.segments))


def rush_from_frames(media_id: str, name: str, duration_s: float, frames: np.ndarray,
                     fps: float = ANALYSIS_FPS, faces: np.ndarray | None = None,
                     face_x: np.ndarray | None = None) -> RushAnalysis:
    """Courbes d'un rush depuis ses petites images en niveaux de gris (N×H×W).

    ``faces`` (V0.15.1) : score de visage par image ; un rush où l'on voit des
    visages préfère les moments où ils sont grands et tournés vers la caméra.
    """

    count = int(frames.shape[0]) if frames.ndim == 3 else 0
    if count < 2:
        return RushAnalysis(media_id, name, duration_s, fps, [], [],
                            _trim_segments([(0.0, duration_s)], duration_s))
    data = frames.astype(np.float32) / 255.0
    brightness = data.mean(axis=(1, 2))
    diff = np.abs(np.diff(data, axis=0)).mean(axis=(1, 2))
    motion = np.concatenate([[diff[0]], diff])
    lap = (
        -4 * data[:, 1:-1, 1:-1] + data[:, :-2, 1:-1] + data[:, 2:, 1:-1]
        + data[:, 1:-1, :-2] + data[:, 1:-1, 2:]
    )
    sharp = lap.var(axis=(1, 2))

    def norm(values: np.ndarray) -> np.ndarray:
        low, high = np.percentile(values, 5), np.percentile(values, 95)
        return np.clip((values - low) / max(1e-9, high - low), 0.0, 1.0)

    sharp_n = norm(sharp)
    # Mouvement : utile jusqu'à un certain point ; au-delà, c'est du bougé.
    motion_n = np.clip(motion / 0.06, 0.0, 1.0)
    shake = np.clip((motion - 0.09) / 0.08, 0.0, 1.0)
    light_ok = np.clip(1.0 - np.maximum(0.10 - brightness, 0) / 0.10, 0.0, 1.0) * \
        np.clip(1.0 - np.maximum(brightness - 0.94, 0) / 0.06, 0.0, 1.0)
    interest = (0.45 * sharp_n + 0.40 * motion_n + 0.15) * light_ok - 0.35 * shake
    interest = np.clip(interest, 0.0, 1.0)
    face_values = np.zeros(count)
    face_pos = np.full(count, -1.0)
    if faces is not None and len(faces):
        face_values[: min(count, len(faces))] = np.asarray(faces, np.float64)[:count]
        if face_x is not None:
            face_pos[: min(count, len(face_x))] = np.asarray(face_x, np.float64)[:count]
        if float(face_values.max()) > 0.15:
            # Lissé sur ~1 s : un visage qui apparaît une image ne compte pas.
            kernel = np.ones(5) / 5.0
            smooth = np.convolve(np.pad(face_values, 2, mode="edge"), kernel, mode="same")[2:-2]
            interest = np.clip(0.65 * interest + 0.35 * smooth * light_ok, 0.0, 1.0)
    # Changement de plan dans le rush : pic de différence isolé.
    median = float(np.median(diff)) if diff.size else 0.0
    cuts = [
        (i + 1) / fps for i, value in enumerate(diff)
        if value > max(0.12, 6.0 * median)
    ]
    # Passages inutilisables : très sombres, très flous (en relatif) ou très bougés.
    bad = (light_ok < 0.3) | ((sharp_n < 0.05) & (motion_n < 0.05) & (brightness < 0.15)) | (shake > 0.8)
    segments: list[tuple[float, float]] = []
    bounds = [0.0, *cuts, duration_s]
    for start, end in zip(bounds[:-1], bounds[1:]):
        position = start
        while position < end:
            index = min(count - 1, int(position * fps))
            if bad[index]:
                position += 1.0 / fps
                continue
            run_end = position
            while run_end < end and not bad[min(count - 1, int(run_end * fps))]:
                run_end += 1.0 / fps
            segments.append((position, min(end, run_end)))
            position = run_end
    return RushAnalysis(
        media_id, name, duration_s, fps,
        [round(float(v), 4) for v in interest], [round(float(v), 4) for v in motion_n],
        _trim_segments(segments, duration_s),
        faces=[round(float(v), 3) for v in face_values] if faces is not None else [],
        face_x=[round(float(v), 3) for v in face_pos] if faces is not None else [],
    )


def _trim_segments(segments: list[tuple[float, float]], duration_s: float) -> list[tuple[float, float]]:
    trimmed = []
    for start, end in segments:
        a = max(start, EDGE_TRIM_S) if start <= 0.01 else start + 0.1
        b = min(end, duration_s - EDGE_TRIM_S) if end >= duration_s - 0.01 else end - 0.1
        if b - a >= MIN_SHOT_S:
            trimmed.append((round(a, 3), round(b, 3)))
    return trimmed


def image_rush(media_id: str, name: str, hold_s: float = 6.0) -> RushAnalysis:
    """Une photo : un passage fixe de quelques secondes, intérêt moyen."""

    count = int(hold_s * ANALYSIS_FPS)
    return RushAnalysis(media_id, name, hold_s, ANALYSIS_FPS, [0.5] * count, [0.0] * count,
                        [(0.0, hold_s)], is_image=True)


def decode_small_frames(path: str, duration_s: float, *, ffmpeg: str, hardware: bool = False,
                        cancel: Callable[[], bool] | None = None) -> np.ndarray:
    side = FRAME_SIDE
    command = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin"]
    if hardware:
        command += decode_hwaccel_arguments()
    command += ["-i", str(path), "-an", "-sn",
                "-vf", f"fps={ANALYSIS_FPS:g},scale={side}:{side}:flags=fast_bilinear,format=gray",
                "-f", "rawvideo", "-pix_fmt", "gray", "pipe:1"]
    from cuvio.infrastructure.ffmpeg_tools import HIDDEN_PROCESS_FLAGS

    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               creationflags=HIDDEN_PROCESS_FLAGS)
    frames = []
    size = side * side
    try:
        while True:
            if cancel is not None and cancel():
                process.kill()
                raise InterruptedError("Analyse annulée.")
            chunk = process.stdout.read(size) if process.stdout else b""
            if len(chunk) < size:
                break
            frames.append(np.frombuffer(chunk, np.uint8).reshape(side, side))
    finally:
        if process.stdout:
            process.stdout.close()
        process.wait(timeout=30)
    if not frames:
        return np.zeros((0, side, side), np.uint8)
    return np.stack(frames)


COLOR_BOX = 192            # images couleur (visages) : plus grand côté
ANALYSIS_VERSION = "musique-rush-v3"


def _card_path(media) -> tuple[str, str | None] | None:
    """Voie « carte graphique » (décodage + réduction sur la carte) si le profil
    matériel l'a validée pour ce codec ; sinon None."""

    try:
        from cuvio.services.hardware_profile import cached_profile
    except Exception:  # noqa: BLE001
        return None
    profile = cached_profile()
    if profile is None or not profile.scale_backend:
        return None
    codec = str(getattr(media, "video_codec", "") or "").casefold()
    if codec and codec != "unknown" and codec not in {c.casefold() for c in profile.scale_codecs}:
        return None
    return profile.scale_backend, profile.scale_template


def decode_rush_frames(path: str, width: int, height: int, *, ffmpeg: str,
                       hardware: bool = False, card: tuple[str, str | None] | None = None,
                       cancel: Callable[[], bool] | None = None) -> np.ndarray:
    """Petites images couleur (N×H×W×3, BGR) à ``ANALYSIS_FPS`` images/s.

    ``card`` : décodage ET réduction sur la carte graphique (seules les petites
    images reviennent en mémoire : un 4K HEVC de téléphone s'analyse plusieurs
    fois plus vite). Sinon ``hardware`` = « -hwaccel auto ».
    """

    width, height = max(2, int(width) // 2 * 2), max(2, int(height) // 2 * 2)
    command = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin"]
    if card is not None:
        from cuvio.services.hardware_profile import hwaccel_arguments, scale_chain

        command += hwaccel_arguments(card[0])
        chain = f"fps={ANALYSIS_FPS:g},{scale_chain(card[0], width, height, card[1])},format=bgr24"
    else:
        if hardware:
            command += decode_hwaccel_arguments()
        chain = f"fps={ANALYSIS_FPS:g},scale={width}:{height}:flags=fast_bilinear,format=bgr24"
    command += ["-i", str(path), "-an", "-sn", "-vf", chain,
                "-f", "rawvideo", "-pix_fmt", "bgr24", "pipe:1"]
    from cuvio.infrastructure.ffmpeg_tools import HIDDEN_PROCESS_FLAGS

    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               creationflags=HIDDEN_PROCESS_FLAGS)
    size = width * height * 3
    frames = []
    try:
        while True:
            if cancel is not None and cancel():
                process.kill()
                raise InterruptedError("Analyse annulée.")
            chunk = process.stdout.read(size) if process.stdout else b""
            if len(chunk) < size:
                break
            frames.append(np.frombuffer(chunk, np.uint8).reshape(height, width, 3))
    finally:
        if process.stdout:
            process.stdout.close()
        process.wait(timeout=30)
    if not frames:
        return np.zeros((0, height, width, 3), np.uint8)
    return np.stack(frames)


def gray_squares(frames: np.ndarray, side: int = FRAME_SIDE) -> np.ndarray:
    """Images couleur → carrés gris ``side``×``side`` (comme ``decode_small_frames``)."""

    if frames.shape[0] == 0:
        return np.zeros((0, side, side), np.uint8)
    try:
        import cv2

        return np.stack([
            cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (side, side),
                       interpolation=cv2.INTER_AREA)
            for frame in frames
        ])
    except ImportError:
        gray = (frames[..., 0] * 0.114 + frames[..., 1] * 0.587 + frames[..., 2] * 0.299)
        rows = np.linspace(0, gray.shape[1] - 1, side).astype(int)
        cols = np.linspace(0, gray.shape[2] - 1, side).astype(int)
        return gray[:, rows][:, :, cols].astype(np.uint8)


def smile_amount(eye_distance: float, mouth_width: float) -> float:
    """0 (bouche fermée, neutre) à 1 (grand sourire), d'après la largeur de la
    bouche rapportée à l'écart des yeux (neutre ≈ 0,8 ; sourire ≈ 1,1)."""

    if eye_distance <= 0:
        return 0.0
    return float(max(0.0, min(1.0, (mouth_width / eye_distance - 0.85) / 0.3)))


def music_sections(music: "MusicAnalysis", *, min_bars: int = 4) -> list[tuple[float, str]]:
    """V0.16.0 : parties de la musique [(début en s, nom)] d'après l'énergie
    par mesure : « Calme », « Montée », « Fort ». Une partie dure au moins
    ``min_bars`` mesures."""

    beats, energy = music.beats, music.energy
    if len(beats) < 16 or not energy:
        return []
    bars: list[tuple[float, float]] = []
    first = music.downbeat_phase % 4
    for i in range(first, len(beats) - 3, 4):
        values = energy[i:i + 4]
        if values:
            bars.append((float(beats[i]), float(sum(values) / len(values))))
    if len(bars) < 2 * min_bars:
        return []
    levels = np.asarray([e for _, e in bars])
    kernel = np.ones(3) / 3.0
    smooth = np.convolve(np.pad(levels, 1, mode="edge"), kernel, mode="valid")
    low, high = np.quantile(smooth, 0.35), np.quantile(smooth, 0.7)
    if high - low < 0.08:
        return []

    def name(value: float) -> str:
        return "Fort" if value >= high else ("Calme" if value <= low else "Montée")

    sections: list[tuple[float, str]] = []
    start = 0
    current = name(float(smooth[0]))
    for index in range(1, len(bars)):
        label = name(float(smooth[index]))
        if label != current and index - start >= min_bars and len(bars) - index >= min_bars:
            sections.append((bars[start][0], current))
            start, current = index, label
    sections.append((bars[start][0], current))
    if sections and sections[0][0] > 0.5 and beats[0] > 0.5:
        sections.insert(0, (0.0, "Intro"))
    elif sections:
        sections[0] = (0.0, sections[0][1])
    return sections if len(sections) >= 2 else []


def face_curves(frames: np.ndarray) -> tuple[np.ndarray, np.ndarray] | None:
    """Score de visage (0..1) et position horizontale (0..1, -1 sinon) par image.

    Score = taille du plus grand visage (plein à 22 % de la largeur) × face à
    la caméra (nez entre les yeux). None si le détecteur manque."""

    if frames.shape[0] == 0:
        return None
    try:
        import cv2

        from cuvio.services.face_blur_service import model_path

        path = model_path()
        if not hasattr(cv2, "FaceDetectorYN") or not path.is_file():
            return None
        height, width = frames.shape[1], frames.shape[2]
        detector = cv2.FaceDetectorYN.create(str(path), "", (width, height), 0.6, 0.3, 50)
    except Exception:  # noqa: BLE001 - analyse sans visages
        return None
    scores = np.zeros(frames.shape[0])
    centers = np.full(frames.shape[0], -1.0)
    for index, frame in enumerate(frames):
        try:
            _ok, faces = detector.detect(np.ascontiguousarray(frame))
        except Exception:  # noqa: BLE001
            continue
        if faces is None or len(faces) == 0:
            continue
        best = max(faces, key=lambda row: float(row[2]) * float(row[3]))
        x, _y, w, _h = (float(v) for v in best[:4])
        size = min(1.0, (w / max(1.0, width)) / 0.22)
        eye_a, eye_b, nose = float(best[4]), float(best[6]), float(best[8])
        spread = max(1.0, abs(eye_b - eye_a))
        frontal = 1.0 - min(1.0, 1.5 * abs(nose - (eye_a + eye_b) / 2.0) / spread)
        # V0.16.0 : sourire probable = bouche large par rapport à l'écart des
        # yeux (repères du détecteur) ; il ajoute jusqu'à 30 % au score.
        smile = smile_amount(spread, abs(float(best[12]) - float(best[10]))) * frontal
        scores[index] = min(1.0, size * (0.5 + 0.5 * frontal) * min(1.0, float(best[-1]) / 0.8)
                            * (1.0 + 0.3 * smile))
        centers[index] = min(1.0, max(0.0, (x + w / 2.0) / max(1.0, width)))
    return scores, centers


def _cache_dir() -> Path:
    import os

    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
        return base / "Cuvio" / "AI" / "Musique"
    return Path.home() / ".cache" / "Cuvio" / "ai" / "musique"


def _cache_file(media, root: Path | None = None) -> Path | None:
    import hashlib
    import os

    try:
        stat = os.stat(media.source_path)
    except OSError:
        return None
    key = f"{ANALYSIS_VERSION}|{media.source_path}|{stat.st_size}|{int(stat.st_mtime)}"
    return (root or _cache_dir()) / (hashlib.sha1(key.encode("utf-8")).hexdigest() + ".json")


def load_cached_rush(media, root: Path | None = None) -> RushAnalysis | None:
    import json

    path = _cache_file(media, root)
    if path is None or not path.is_file():
        return None
    try:
        rush = RushAnalysis.from_dict(json.loads(path.read_text(encoding="utf-8")))
    except Exception:  # noqa: BLE001 - un cache abîmé est simplement refait
        return None
    rush.media_id, rush.name = media.id, media.filename
    return rush


def save_cached_rush(media, rush: RushAnalysis, root: Path | None = None) -> None:
    import json

    path = _cache_file(media, root)
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(rush.to_dict()), encoding="utf-8")
    except OSError:
        pass


def analyze_rush(media, *, ffmpeg: str, cancel: Callable[[], bool] | None = None,
                 use_cache: bool = True, cache_root: Path | None = None) -> RushAnalysis:
    """V0.15.1 : décodage sur la carte graphique quand c'est possible, visages,
    résultat gardé sur le disque (une 2e analyse du même fichier est immédiate)."""

    if media.is_image:
        return image_rush(media.id, media.filename)
    if use_cache:
        cached = load_cached_rush(media, cache_root)
        if cached is not None:
            return cached
    from cuvio.services.analysis_source import analysis_input
    from cuvio.services.hardware_profile import fit_size

    source = analysis_input(media, COLOR_BOX)
    width, height = fit_size(media.width or COLOR_BOX, media.height or COLOR_BOX,
                             COLOR_BOX, COLOR_BOX)
    duration = media.duration_us / 1_000_000
    attempts: list[dict] = []
    card = None if source.proxy else _card_path(media)
    if card is not None:
        attempts.append({"card": card})
    if source.hardware:
        attempts.append({"hardware": True})
    attempts.append({})
    frames = np.zeros((0, height, width, 3), np.uint8)
    for options in attempts:
        frames = decode_rush_frames(source.path, width, height, ffmpeg=ffmpeg,
                                    cancel=cancel, **options)
        if frames.shape[0] >= 2:
            break
    curves = face_curves(frames)
    faces, face_x = curves if curves is not None else (None, None)
    rush = rush_from_frames(media.id, media.filename, duration, gray_squares(frames),
                            faces=faces, face_x=face_x)
    if use_cache and frames.shape[0] >= 2:
        save_cached_rush(media, rush, cache_root)
    return rush


def analysis_workers() -> int:
    """Rushs analysés en même temps (chacun dans son FFmpeg)."""

    from cuvio.services.machine import parallel_jobs

    return parallel_jobs(4)


# -- plan ------------------------------------------------------------------------------

@dataclass(slots=True)
class PlannedShot:
    start_s: float              # dans la musique
    end_s: float
    energy: float
    media_id: str = ""
    source_in_s: float = 0.0
    score: float = 0.0
    reused: bool = False
    punch: bool = False                 # V0.15.1 : zoom punch au début du plan
    focus_x: float | None = None        # visage (0..1) pour cadrer un rush paysage
    slow: bool = False                  # V0.16.0 : ralenti 50 % (passage calme, rush ≥ 48 i/s)

    @property
    def duration_s(self) -> float:
        return self.end_s - self.start_s


@dataclass(slots=True)
class MusicEditPlan:
    music_start_s: float
    music_end_s: float
    shots: list[PlannedShot]
    pace: str
    footage_s: float                  # secondes utilisables dans les rushs
    min_footage_s: float              # pour toute la musique
    ideal_footage_s: float
    partial: bool                     # seulement une partie de la musique
    reused: int = 0                   # plans qui reprennent un passage déjà vu
    warnings: list[str] = field(default_factory=list)
    variant: int = 0                  # V0.15.1 : « Autre version »
    beats: list[float] = field(default_factory=list)       # V0.15.2 : temps (s, dans la musique)
    strong_beats: list[float] = field(default_factory=list)  # premiers temps des mesures
    sections: list[tuple[float, str]] = field(default_factory=list)  # V0.16.0 : parties

    @property
    def duration_s(self) -> float:
        return self.music_end_s - self.music_start_s

    @property
    def average_shot_s(self) -> float:
        return self.duration_s / max(1, len(self.shots))

    def summary(self) -> str:
        part = (
            f"Partie de la musique : {format_seconds(self.music_start_s)} → "
            f"{format_seconds(self.music_end_s)} ({format_seconds(self.duration_s)})"
            if self.partial else f"Toute la musique ({format_seconds(self.duration_s)})"
        )
        return (
            f"{part} • {len(self.shots)} plans, {self.average_shot_s:.1f} s en moyenne"
        )


def format_seconds(value: float) -> str:
    value = max(0.0, float(value))
    minutes, seconds = divmod(int(round(value)), 60)
    return f"{minutes} min {seconds:02d} s" if minutes else f"{seconds} s"


def footage_advice(music_s: float) -> tuple[float, float]:
    """Secondes de rushs utiles : (minimum, idéal) pour une musique entière."""

    return (math.ceil(music_s * MIN_FOOTAGE_FACTOR), math.ceil(music_s * IDEAL_FOOTAGE_FACTOR))


def shot_lengths(music: MusicAnalysis, start_s: float, end_s: float, pace: str) -> list[tuple[float, float]]:
    """Découpe [start, end] de la musique en plans posés sur les temps."""

    factor = PACE_FACTORS.get(pace, 1.0)
    beats = [b for b in music.beats if start_s - 1e-6 <= b < end_s - MIN_SHOT_S]
    if not beats or beats[0] > start_s + 1e-6:
        beats = [start_s, *beats]
    indices = {b: music.beats.index(b) if b in music.beats else -1 for b in beats}
    period = music.beat_period
    shots: list[tuple[float, float]] = []
    position = 0
    while position < len(beats):
        here = beats[position]
        energy = music.energy_at(here)
        # Passage fort : ~1 s (deux temps à 120 BPM) ; calme : ~3,4 s ; tempo
        # rapide = plans plus courts. Énergique ≈ ×0,6, Calme ≈ ×1,6.
        target = (3.4 - 2.4 * (energy ** 0.8)) * factor * min(1.25, max(0.75, period / 0.5))
        target = max(MIN_SHOT_S, min(8.0, target))
        ratio = max(0.5, target / max(0.2, period))
        # Nombre de temps musical (1, 2, 4, 8, 16), au plus près en proportion.
        count = min((1, 2, 4, 8, 16), key=lambda n: abs(math.log2(n) - math.log2(ratio)))
        # V0.16.2 : un plan de 2 temps commence sur le 1er ou le 3e temps de la
        # mesure, un plan de 4 temps ou plus sur le 1er. Si on n'y est pas, un
        # plan plus court ramène la coupe suivante au bon endroit (après un plan
        # d'un temps, les suivants tombaient tous à contretemps).
        index = indices.get(here, -1)
        if index >= 0 and count >= 2:
            bar_position = (index - music.downbeat_phase) % 4
            align = 2 if count == 2 else 4
            offset = bar_position % align
            if offset:
                count = align - offset
        nxt = position + count
        end = beats[nxt] if nxt < len(beats) else end_s
        if end - here < MIN_SHOT_S:
            nxt += 1
            end = beats[nxt] if nxt < len(beats) else end_s
        shots.append((here, min(end, end_s)))
        position = nxt
    # Un dernier plan trop court rejoint le précédent.
    if len(shots) >= 2 and shots[-1][1] - shots[-1][0] < max(MIN_SHOT_S, 0.6 * period):
        last = shots.pop()
        shots[-1] = (shots[-1][0], last[1])
    return shots


def best_part(music: MusicAnalysis, length_s: float) -> tuple[float, float]:
    """La meilleure partie de ``length_s`` secondes : la plus énergique, qui
    commence sur un premier temps de mesure (fin calée sur un temps)."""

    total = music.duration_s
    if length_s >= total - 0.5:
        return 0.0, total
    starts = [b for i, b in enumerate(music.beats) if music.is_downbeat(i) and b + length_s <= total]
    if not starts:
        starts = [0.0]
    beats = np.asarray(music.beats) if music.beats else np.zeros(0)
    energy = np.asarray(music.energy) if music.energy else np.zeros(0)
    best, best_score = starts[0], -1.0
    for start in starts:
        mask = (beats >= start) & (beats < start + length_s)
        if not mask.any():
            continue
        values = energy[mask]
        # Énergie moyenne + bonus si la partie contient une montée (le « drop »).
        rise = float(values[len(values) // 3:].mean() - values[: max(1, len(values) // 3)].mean())
        score = float(values.mean()) + 0.25 * max(0.0, rise)
        if score > best_score + 1e-9:
            best, best_score = start, score
    end = best + length_s
    later = [b for b in music.beats if b >= end - 1e-6]
    end = min(total, later[0] if later else end)
    return float(best), float(end)


class _RushIndex:
    """Fenêtres candidates d'un rush, calculées d'un coup (sommes cumulées)."""

    STEP = 0.05

    def __init__(self, rush: RushAnalysis) -> None:
        self.rush = rush
        interest = np.asarray(rush.interest or [0.5], np.float64)
        motion = np.asarray(rush.motion or [0.0], np.float64)
        self.cum_i = np.concatenate([[0.0], np.cumsum(interest)])
        self.cum_m = np.concatenate([[0.0], np.cumsum(motion)])
        self.count = interest.size
        self.used: list[tuple[float, float]] = []
        self.used_s = 0.0
        self.total = max(0.1, rush.usable_s)
        self._cache: dict[float, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}

    def candidates(self, length: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        key = round(length, 3)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        starts = []
        for seg_start, seg_end in self.rush.segments:
            if seg_end - seg_start + 1e-6 < length:
                continue
            starts.append(np.arange(seg_start, seg_end - length + 1e-6, self.STEP))
        if not starts:
            empty = np.zeros(0)
            self._cache[key] = (empty, empty, empty)
            return self._cache[key]
        start = np.concatenate(starts)
        fps = self.rush.fps
        a = np.clip((start * fps).astype(np.int64), 0, self.count - 1)
        b = np.clip(np.ceil((start + length) * fps).astype(np.int64), a + 1, self.count)
        span = (b - a).astype(np.float64)
        interest = (self.cum_i[b] - self.cum_i[a]) / span
        motion = (self.cum_m[b] - self.cum_m[a]) / span
        self._cache[key] = (start, interest, motion)
        return self._cache[key]

    def overlap_mask(self, start: np.ndarray, length: float) -> np.ndarray:
        mask = np.zeros(start.size, bool)
        for a, b in self.used:
            mask |= (start < b + USED_GAP_S) & (a - USED_GAP_S < start + length)
        return mask


def assign_shots(shots: list[PlannedShot], rushes: list[RushAnalysis], *,
                 allow_reuse: bool = True, variant: int = 0) -> int:
    """Choisit un rush et un point d'entrée pour chaque plan. Renvoie le nombre
    de plans qui reprennent un passage déjà utilisé.

    Les plans les plus énergiques choisissent en premier. Score d'une fenêtre :
    intérêt (netteté, mouvement, lumière) + accord avec l'énergie du plan
    (énergique = mouvement, calme = stable), moins une pénalité si un plan
    voisin vient du même rush, si le rush est déjà très utilisé, ou si le
    passage a déjà servi (seulement quand il ne reste rien d'autre)."""

    indexes = [_RushIndex(r) for r in rushes if r.segments]
    if not indexes:
        return 0
    # « Autre version » : un peu de hasard (reproductible) dans les scores.
    rng = np.random.default_rng(variant) if variant else None
    order = sorted(range(len(shots)), key=lambda i: (-shots[i].energy, i))
    reused = 0
    for index in order:
        shot = shots[index]
        length = shot.duration_s
        neighbours = {
            shots[j].media_id for j in (index - 1, index + 1)
            if 0 <= j < len(shots) and shots[j].media_id
        }
        best = None
        for pass_reuse in ((False, True) if allow_reuse else (False,)):
            for rush_index in indexes:
                start, interest, motion = rush_index.candidates(length)
                if start.size == 0:
                    continue
                overlap = rush_index.overlap_mask(start, length)
                fit = shot.energy * motion + (1.0 - shot.energy) * (1.0 - motion)
                score = 0.6 * interest + 0.4 * fit
                if rng is not None:
                    score = score + rng.random(score.size) * 0.3
                score = score - 0.35 * rush_index.used_s / rush_index.total
                if rush_index.rush.media_id in neighbours:
                    score = score - 0.6
                if pass_reuse:
                    score = score - 1.0 * overlap
                else:
                    score = np.where(overlap, -np.inf, score)
                pick = int(np.argmax(score))
                value = float(score[pick])
                if not np.isfinite(value):
                    continue
                if best is None or value > best[0] + 1e-9:
                    best = (value, rush_index, float(start[pick]), bool(overlap[pick]))
            if best is not None:
                break
        if best is None:
            continue
        value, rush_index, start_s, was_used = best
        shot.media_id = rush_index.rush.media_id
        shot.source_in_s = round(start_s, 3)
        shot.score = round(value, 3)
        shot.reused = was_used
        reused += int(was_used)
        rush_index.used.append((start_s, start_s + length))
        rush_index.used_s += length
    return reused


def mark_punches(shots: list[PlannedShot], music: MusicAnalysis) -> int:
    """Zooms punch sur les temps forts : plan qui commence sur un premier
    temps de mesure d'un passage énergique (au plus un plan sur deux)."""

    count = 0
    previous = False
    beats = music.beats
    for shot in shots:
        shot.punch = False
        if previous:
            previous = False
            continue
        index = min(range(len(beats)), key=lambda i: abs(beats[i] - shot.start_s)) if beats else -1
        on_downbeat = index >= 0 and abs(beats[index] - shot.start_s) < 0.03 and music.is_downbeat(index)
        if on_downbeat and shot.energy >= 0.6 and shot.duration_s >= 0.45:
            shot.punch = True
            previous = True
            count += 1
    return count


def frame_shots(shots: list[PlannedShot], rushes: list[RushAnalysis]) -> None:
    """Position du visage de chaque plan (cadrage d'un rush paysage en vertical)."""

    by_id = {r.media_id: r for r in rushes}
    for shot in shots:
        rush = by_id.get(shot.media_id)
        shot.focus_x = (
            rush.face_center(shot.source_in_s, shot.source_in_s + shot.duration_s)
            if rush is not None else None
        )


def plan_music_edit(music: MusicAnalysis, rushes: list[RushAnalysis], *, pace: str = "auto",
                    whole_music: bool = False, variant: int = 0,
                    punches: bool = False) -> MusicEditPlan:
    footage = float(sum(r.usable_s for r in rushes))
    minimum, ideal = footage_advice(music.duration_s)
    warnings: list[str] = []
    partial = False
    start, end = 0.0, music.duration_s
    length = music.duration_s
    shrink = not whole_music and footage < minimum
    if shrink:
        length = max(MIN_PART_S, footage / MIN_FOOTAGE_FACTOR)
    # Les plans ne s'emboîtent pas parfaitement dans les passages des rushs :
    # si un passage doit resservir, on raccourcit la partie (jusqu'à 5 fois).
    for _attempt in range(6):
        if length < music.duration_s - 0.5:
            start, end = best_part(music, length)
            partial = True
        else:
            start, end, partial = 0.0, music.duration_s, False
        pieces = shot_lengths(music, start, end, pace)
        shots = [PlannedShot(a, b, music.energy_at(a)) for a, b in pieces]
        reused = assign_shots(shots, rushes, allow_reuse=True, variant=variant)
        if not shrink or not reused or length <= MIN_PART_S:
            break
        length = max(MIN_PART_S, length * 0.88)
    shots = [s for s in shots if s.media_id]
    if not rushes or not any(r.segments for r in rushes):
        warnings.append("Aucun passage utilisable dans les rushs choisis.")
    if reused:
        warnings.append(
            f"{reused} plan(s) reprennent un passage déjà utilisé : ajoute des rushs "
            f"(conseillé : {format_seconds(ideal if not partial else minimum)} utiles)."
        )
    frame_shots(shots, rushes)
    if punches:
        mark_punches(shots, music)
    beats = [b for b in music.beats if start - 1e-6 <= b <= end + 1e-6]
    strong = [b for i, b in enumerate(music.beats)
              if music.is_downbeat(i) and start - 1e-6 <= b <= end + 1e-6]
    return MusicEditPlan(start, end, shots, pace, footage, minimum, ideal, partial, reused,
                         warnings, variant, beats, strong,
                         _sections_in(music, start, end))


def _sections_in(music: MusicAnalysis, start: float, end: float) -> list[tuple[float, str]]:
    sections = music_sections(music)
    inside = [(t, n) for t, n in sections if start + 0.05 < t < end - 1.0]
    before = [n for t, n in sections if t <= start + 0.05]
    if not inside:
        return []
    return [(start, before[-1] if before else inside[0][1]), *inside]


def _used_windows(plan: MusicEditPlan, skip: int) -> dict[str, list[tuple[float, float]]]:
    used: dict[str, list[tuple[float, float]]] = {}
    for index, shot in enumerate(plan.shots):
        if index != skip and shot.media_id:
            used.setdefault(shot.media_id, []).append(
                (shot.source_in_s, shot.source_in_s + shot.duration_s))
    return used


def _best_window(shot: PlannedShot, rushes: list[RushAnalysis],
                 used: dict[str, list[tuple[float, float]]], *,
                 avoid: set[str], exclude: tuple[str, float] | None = None) -> tuple[str, float, float] | None:
    best = None
    length = shot.duration_s
    for rush in rushes:
        if not rush.segments:
            continue
        index = _RushIndex(rush)
        index.used = list(used.get(rush.media_id, []))
        start, interest, motion = index.candidates(length)
        if start.size == 0:
            continue
        score = 0.6 * interest + 0.4 * (shot.energy * motion + (1 - shot.energy) * (1 - motion))
        score = np.where(index.overlap_mask(start, length), -np.inf, score)
        if exclude is not None and rush.media_id == exclude[0]:
            score = np.where(np.abs(start - exclude[1]) < max(0.5, length), -np.inf, score)
        if rush.media_id in avoid:
            score = score - 0.6
        pick = int(np.argmax(score))
        value = float(score[pick])
        if np.isfinite(value) and (best is None or value > best[2]):
            best = (rush.media_id, float(start[pick]), value)
    return best


def reassign_shot(plan: MusicEditPlan, index: int, rushes: list[RushAnalysis]) -> bool:
    """« Changer ce plan » : un autre moment (d'un autre rush si possible),
    jamais un passage déjà pris par un autre plan."""

    if not 0 <= index < len(plan.shots):
        return False
    shot = plan.shots[index]
    neighbours = {plan.shots[j].media_id for j in (index - 1, index + 1)
                  if 0 <= j < len(plan.shots)}
    choice = _best_window(shot, rushes, _used_windows(plan, index),
                          avoid=neighbours | {shot.media_id},
                          exclude=(shot.media_id, shot.source_in_s))
    if choice is None:
        return False
    shot.media_id, shot.source_in_s, shot.score = choice[0], round(choice[1], 3), round(choice[2], 3)
    shot.reused = False
    frame_shots([shot], rushes)
    return True


def other_moment(rushes: list[RushAnalysis], *, length_s: float, energy: float,
                 media_id: str, source_in_s: float,
                 used: dict[str, list[tuple[float, float]]], other_rush: bool
                 ) -> tuple[str, float] | None:
    """V0.15.2 : un autre moment pour un plan déjà posé (depuis la timeline).

    ``other_rush`` : un autre rush (si possible) ; sinon un autre moment du même
    rush. Jamais un passage déjà pris par un autre plan."""

    pool = [r for r in rushes if r.segments]
    if not other_rush:
        same = [r for r in pool if r.media_id == media_id]
        pool = same or pool
    shot = PlannedShot(0.0, max(0.1, length_s), float(energy), media_id, source_in_s)
    choice = _best_window(shot, pool, used, avoid={media_id} if other_rush else set(),
                          exclude=(media_id, source_in_s))
    if choice is None:
        return None
    if other_rush and choice[0] == media_id and len(pool) > 1:
        rest = [r for r in pool if r.media_id != media_id]
        again = _best_window(shot, rest, used, avoid=set(), exclude=None)
        if again is not None:
            choice = again
    return choice[0], round(choice[1], 3)


def shift_cut(plan: MusicEditPlan, music: MusicAnalysis, index: int, direction: int,
              rushes: list[RushAnalysis]) -> bool:
    """Décale d'un temps la coupe entre le plan ``index`` et le suivant
    (``direction`` -1 = plus tôt, +1 = plus tard)."""

    if not 0 <= index < len(plan.shots) - 1 or direction not in (-1, 1):
        return False
    left, right = plan.shots[index], plan.shots[index + 1]
    cut = right.start_s
    beats = music.beats
    if direction > 0:
        later = [b for b in beats if b > cut + 0.02]
        new_cut = later[0] if later else None
    else:
        earlier = [b for b in beats if b < cut - 0.02]
        new_cut = earlier[-1] if earlier else None
    if new_cut is None or new_cut - left.start_s < MIN_SHOT_S or right.end_s - new_cut < MIN_SHOT_S:
        return False
    old = (left.end_s, right.start_s, right.source_in_s)
    left.end_s = new_cut
    # Le plan suivant garde la fin de son moment : il commence plus tôt ou plus
    # tard dans son rush.
    right.source_in_s = round(max(0.0, right.source_in_s + (new_cut - old[1])), 3)
    right.start_s = new_cut
    by_id = {r.media_id: r for r in rushes}

    def fits(shot: PlannedShot) -> bool:
        rush = by_id.get(shot.media_id)
        if rush is None:
            return False
        if rush.is_image:
            return True
        return any(a - 0.05 <= shot.source_in_s and shot.source_in_s + shot.duration_s <= b + 0.05
                   for a, b in rush.segments)

    ok = True
    for position, shot in ((index, left), (index + 1, right)):
        if not fits(shot) and not reassign_shot(plan, position, rushes):
            ok = False
    if not ok:
        left.end_s, right.start_s, right.source_in_s = old
        return False
    frame_shots([left, right], rushes)
    return True


__all__ = [
    "MusicAnalysis", "MusicEditPlan", "PACE_FACTORS", "PACE_LABELS", "PlannedShot", "RushAnalysis",
    "analyze_music", "analyze_rush", "assign_shots", "best_part", "footage_advice", "format_seconds",
    "image_rush", "music_from_samples", "plan_music_edit", "rush_from_frames", "shot_lengths",
    "analysis_workers", "decode_rush_frames", "downbeat_phase", "fine_onsets", "regular_beat_grid", "face_curves", "frame_shots", "gray_squares",
    "load_cached_rush", "mark_punches", "music_sections", "other_moment", "smile_amount", "reassign_shot", "save_cached_rush", "shift_cut",
]
