"""V1.3.0 : son du montage pour les outils d'écoute (sous-titres, paroles, qui parle…).

Avant, ces outils faisaient rendre tout le montage par le moteur d'export (graphe de filtres
complet + ``loudnorm``) : 86 s pour 15 min de séquence chez Clément, et bien plus sur un PC
modeste, même quand la séquence n'était qu'un long silence. Ici, chaque clip audible est
décodé seul (mono 16 kHz, en parallèle) puis posé à sa place dans la séquence, avec son
volume (images-clés comprises, donc la musique baissée sous la voix), ses fondus, les
règles « le son du clip du dessus remplace celui du dessous » et les pistes muettes/solo.
Les effets sonores décoratifs (écho, voix sous l'eau…) sont volontairement ignorés : ils
gênent la reconnaissance. ``None`` : cas non géré, l'appelant garde le rendu complet.
"""

from __future__ import annotations

import math
import subprocess
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from cuvio.core.audio import MIN_VOLUME_DB
from cuvio.core.audio_priority import lower_video_audio_suppression_ranges
from cuvio.core.models import Project, TimelineClip
from cuvio.infrastructure.ffmpeg_tools import HIDDEN_PROCESS_FLAGS
from cuvio.services.diagnostic_service import diagnostic_log

RATE = 16_000
MAX_SECONDS = 4 * 3600          # au-delà : trop de mémoire, rendu classique
GAIN_STEP_S = 0.05              # volume animé évalué toutes les 50 ms
TARGET_RMS_DB = -20.0           # niveau visé (proche de l'ancien loudnorm I=-20)
MAX_BOOST_DB = 24.0


def audible_clips(project: Project) -> list[TimelineClip]:
    timeline = project.timeline
    out = []
    for clip in timeline.clips:
        media = project.media.get(clip.media_id)
        if media is None or not media.has_audio or clip.is_freeze_frame or clip.muted:
            continue
        if not timeline.is_audio_enabled(clip.track):
            continue
        if clip.volume_db <= MIN_VOLUME_DB and not clip.keyframes_for("volume_db"):
            continue
        if clip.duration_us <= 0:
            continue
        out.append(clip)
    return out


def _atempo_chain(speed: float) -> str:
    """atempo n'accepte que 0,5..2 : la vitesse est découpée en étapes."""

    factors, rest = [], speed
    while rest > 2.0:
        factors.append(2.0)
        rest /= 2.0
    while rest < 0.5:
        factors.append(0.5)
        rest /= 0.5
    factors.append(rest)
    return ",".join(f"atempo={f:.6f}" for f in factors)


def _decode(ffmpeg: str, clip: TimelineClip, path: str, rate: int,
            cancel: threading.Event | None) -> np.ndarray | None:
    speed = max(25.0, float(clip.speed_percent)) / 100.0
    command = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
               "-ss", f"{clip.source_in_us / 1e6:.6f}",
               "-t", f"{clip.source_duration_us / 1e6:.6f}",
               "-i", path, "-vn", "-map", "0:a:0?"]
    if abs(speed - 1.0) > 1e-4:
        command += ["-af", _atempo_chain(speed)]
    command += ["-ac", "1", "-ar", str(rate), "-f", "f32le", "pipe:1"]
    if cancel is not None and cancel.is_set():
        return None
    try:
        done = subprocess.run(command, capture_output=True, timeout=1800,
                              creationflags=HIDDEN_PROCESS_FLAGS)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    return np.frombuffer(done.stdout, np.float32)


def _gain_curve(clip: TimelineClip, count: int, rate: int) -> np.ndarray | float:
    """Gain linéaire du clip (volume, images-clés, fondus) pour ``count`` échantillons."""

    animated = bool(clip.keyframes_for("volume_db"))
    fades = clip.audio_fade_in_us > 0 or clip.audio_fade_out_us > 0
    if not animated and not fades:
        return float(10 ** (float(clip.volume_db) / 20.0))
    step = max(1, int(rate * GAIN_STEP_S))
    points = np.arange(0, count + step, step)
    gains = np.empty(points.size, np.float32)
    for k, sample in enumerate(points):
        position = clip.timeline_start_us + int(sample * 1e6 / rate)
        db = clip.property_value_at("volume_db", position) if animated else clip.volume_db
        gain = 0.0 if db <= MIN_VOLUME_DB else 10 ** (float(db) / 20.0)
        if fades:
            gain *= _fade(clip, position)
        gains[k] = gain
    return np.interp(np.arange(count), points, gains).astype(np.float32)


def _fade(clip: TimelineClip, position_us: int) -> float:
    local = position_us - clip.timeline_start_us
    gain = 1.0
    if clip.audio_fade_in_us > 0:
        gain = min(gain, max(0.0, local / clip.audio_fade_in_us))
    if clip.audio_fade_out_us > 0:
        gain = min(gain, max(0.0, (clip.duration_us - local) / clip.audio_fade_out_us))
    return gain


def normalize_for_speech(samples: np.ndarray, rate: int = RATE) -> np.ndarray:
    """Niveau régulier pour la reconnaissance : gain d'après les passages actifs
    (le silence ne compte pas), crêtes adoucies."""

    if samples.size == 0:
        return samples
    block = max(1, rate // 10)
    usable = samples[: samples.size // block * block].reshape(-1, block)
    if usable.size == 0:
        return samples
    rms = np.sqrt(np.mean(usable.astype(np.float64) ** 2, axis=1))
    active = rms[rms > 10 ** (-50 / 20)]
    if active.size == 0:
        return samples
    level_db = 20 * math.log10(float(np.median(active)) + 1e-12)
    gain_db = max(-12.0, min(MAX_BOOST_DB, TARGET_RMS_DB - level_db))
    out = samples * np.float32(10 ** (gain_db / 20))
    peak = float(np.max(np.abs(out), initial=0.0))
    if peak > 0.98:
        out = np.tanh(out).astype(np.float32)   # limiteur doux
    return out.astype(np.float32)


def fast_mix(project: Project, ffmpeg: str, *, rate: int = RATE,
             cancel: threading.Event | None = None,
             normalize: bool = True,
             progress: Callable[[float], None] | None = None) -> np.ndarray | None:
    """Son mono du montage (float32, ``rate`` Hz), de 0 à la fin du dernier son audible.

    ``None`` : rien d'audible, FFmpeg absent, séquence trop longue ou décodage impossible."""

    if not ffmpeg:
        return None
    clips = audible_clips(project)
    if not clips:
        return None
    end_us = max(c.timeline_end_us for c in clips)
    if end_us <= 0 or end_us / 1e6 > MAX_SECONDS:
        return None
    started = time.monotonic()
    from cuvio.services.machine import parallel_jobs

    workers = parallel_jobs(4)
    paths = {c.id: project.media[c.media_id].source_path for c in clips}
    done_count = [0]
    lock = threading.Lock()

    def job(clip: TimelineClip):
        data = _decode(ffmpeg, clip, paths[clip.id], rate, cancel)
        with lock:
            done_count[0] += 1
            if progress is not None:
                progress(done_count[0] / len(clips))
        return clip, data

    with ThreadPoolExecutor(max_workers=workers) as pool:
        decoded = list(pool.map(job, clips))
    if cancel is not None and cancel.is_set():
        return None
    total = int(math.ceil(end_us * rate / 1e6))
    mix = np.zeros(total, np.float32)
    for clip, data in decoded:
        if data is None:
            diagnostic_log("fast_audio_mix_fallback", level="WARNING", clip_id=clip.id,
                           reason="decode")
            return None
        expected = int(round(clip.duration_us * rate / 1e6))
        data = data[:expected]
        if data.size == 0:
            continue
        gain = _gain_curve(clip, data.size, rate)
        piece = (data * gain).astype(np.float32, copy=False)
        for start, stop in lower_video_audio_suppression_ranges(project, clip):
            a, b = int(start * rate / 1e6), int(stop * rate / 1e6)
            piece[max(0, a):max(0, b)] = 0.0
        offset = int(round(clip.timeline_start_us * rate / 1e6))
        stop = min(total, offset + piece.size)
        if stop > offset:
            mix[offset:stop] += piece[: stop - offset]
    if normalize:
        mix = normalize_for_speech(mix, rate)
    else:
        np.clip(mix, -1.0, 1.0, out=mix)
    diagnostic_log("fast_audio_mix", clips=len(clips), seconds=round(total / rate, 1),
                   workers=workers, elapsed_ms=round((time.monotonic() - started) * 1000))
    return mix


def write_wav(samples: np.ndarray, path, rate: int = RATE) -> None:
    import wave

    pcm = np.clip(samples, -1.0, 1.0)
    pcm = (pcm * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        writer.writeframes(pcm.tobytes())


__all__ = ["RATE", "audible_clips", "fast_mix", "normalize_for_speech", "write_wav"]
