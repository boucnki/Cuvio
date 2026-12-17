"""V0.23 : moments forts automatiques (« best of »).

Cuvio écoute le montage et garde ses meilleurs passages jusqu'à la durée
voulue, dans l'ordre, dans une NOUVELLE séquence (l'original reste intact) :

- découpe en passages naturels : on coupe dans les silences (≥ 0,35 s) ou
  aux fins de phrases des sous-titres, jamais au milieu d'un mot ;
- note de chaque passage :
  * énergie de la voix / du son (plus fort que le reste du montage),
  * rires (YAMNet, déjà fourni pour le multicam),
  * mots de réaction et exclamations quand il y a des sous-titres,
  * ce que le monteur a déjà souligné : marqueurs, effets, sons, titres,
  * mouvement dans l'image (plans qui bougent, coupes rapprochées),
  * parole continue (un passage parlé vaut mieux qu'un blanc) ;
- les passages trop courts ou trop longs sont pénalisés.

Le calcul (son du montage en 16 kHz, rires, mouvement des plans en petit)
prend quelques secondes ; tout le reste est instantané.
"""

from __future__ import annotations

import re
import subprocess
import wave
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

STRONG_WORDS = re.compile(
    r"\b(waouh|wow|ouah|incroyable|énorme|enorme|jamais|trop|grave|mdr|ptdr|"
    r"pourquoi|non+|oh|ah|dingue|fou|génial|genial|nul|horrible|surprise|j'adore|"
    r"je déteste|sérieux|serieux|attends?|regarde|omg|quoi)\b", re.IGNORECASE)

LEVEL_RATE = 10                   # niveaux par seconde
MIN_WINDOW_US = 1_500_000
MAX_WINDOW_US = 9_000_000
SILENCE_US = 350_000


@dataclass
class Moment:
    start_us: int
    end_us: int
    score: float = 0.0
    reasons: list[str] = field(default_factory=list)
    text: str = ""

    @property
    def length_us(self) -> int:
        return self.end_us - self.start_us


@dataclass
class Signals:
    duration_us: int
    levels: np.ndarray                       # dB, LEVEL_RATE par seconde
    laughs: list[tuple[float, float]] = field(default_factory=list)     # secondes
    motion: np.ndarray | None = None         # 0..1 par seconde
    events_us: list[int] = field(default_factory=list)                  # effets, sons, titres
    markers_us: list[int] = field(default_factory=list)
    cuts_us: list[int] = field(default_factory=list)
    phrases: list[tuple[int, int, str]] = field(default_factory=list)   # sous-titres


# -- découpe --------------------------------------------------------------------------


def _silences(levels: np.ndarray) -> np.ndarray:
    if levels.size == 0:
        return np.zeros(0, bool)
    loud = float(np.percentile(levels, 90))
    return levels < max(-55.0, loud - 24.0)


def windows_from_audio(signals: Signals) -> list[Moment]:
    """Passages séparés par les silences (ou par les phrases s'il y en a)."""

    total = signals.duration_us
    if signals.phrases:
        out: list[Moment] = []
        for start, end, text in sorted(signals.phrases):
            if out and start - out[-1].end_us < 350_000 \
                    and end - out[-1].start_us <= 7_000_000 \
                    and not re.search(r"[.!?…]\s*$", out[-1].text):
                out[-1].end_us = end
                out[-1].text += " " + text
            else:
                out.append(Moment(start, end, text=text))
        return [Moment(max(0, m.start_us - 150_000), min(total, m.end_us + 250_000), text=m.text)
                for m in out]
    quiet = _silences(signals.levels)
    step = 1_000_000 // LEVEL_RATE
    need = max(1, SILENCE_US // step)
    # points de coupe : milieu de chaque silence assez long
    breaks = [0]
    run = 0
    for index, value in enumerate(quiet):
        if value:
            run += 1
            continue
        if run >= need:
            breaks.append((index - run // 2) * step)
        run = 0
    breaks.append(total)
    breaks = sorted(set(min(total, max(0, b)) for b in breaks))
    moments: list[Moment] = []
    for a, b in zip(breaks, breaks[1:]):
        if b - a <= 0:
            continue
        # trop long : on recoupe au plus calme
        while b - a > MAX_WINDOW_US:
            lo = (a + MIN_WINDOW_US * 2) // step
            hi = (min(b, a + MAX_WINDOW_US) - MIN_WINDOW_US) // step
            if hi <= lo or hi > signals.levels.size:
                cut = a + MAX_WINDOW_US
            else:
                cut = int((lo + int(np.argmin(signals.levels[lo:hi]))) * step)
            moments.append(Moment(a, cut))
            a = cut
        moments.append(Moment(a, b))
    # trop court : collé au voisin
    merged: list[Moment] = []
    for moment in moments:
        if merged and (moment.length_us < MIN_WINDOW_US or merged[-1].length_us < MIN_WINDOW_US) \
                and moment.end_us - merged[-1].start_us <= MAX_WINDOW_US:
            merged[-1].end_us = moment.end_us
        else:
            merged.append(moment)
    return merged


# -- note -----------------------------------------------------------------------------


def score_moments(moments: list[Moment], signals: Signals) -> list[Moment]:
    levels = signals.levels
    step = 1_000_000 // LEVEL_RATE
    active = ~_silences(levels) if levels.size else np.zeros(0, bool)
    if levels.size:
        speaking = levels[active] if active.any() else levels
        median = float(np.median(speaking))
        spread = max(3.0, float(np.percentile(speaking, 90) - np.percentile(speaking, 10)))
    else:
        median, spread = -30.0, 10.0
    for moment in moments:
        a = moment.start_us // step
        b = max(a + 1, moment.end_us // step)
        part = levels[a:b] if levels.size else np.zeros(0)
        reasons: list[str] = []
        score = 0.0
        if part.size:
            loud = float(np.percentile(part, 85))
            energy = (loud - median) / spread
            score += 1.4 * energy
            if energy > 0.6:
                reasons.append("ton énergique")
            dynamic = float(part.max() - np.median(part))
            if dynamic > spread * 1.2:
                score += 0.5
                reasons.append("pic de son")
            talk = float(active[a:b].mean()) if active.size else 0.0
            score += 0.8 * talk
            if talk < 0.25:
                score -= 1.0
        seconds = (moment.start_us / 1e6, moment.end_us / 1e6)
        laugh = sum(max(0.0, min(seconds[1], e) - max(seconds[0], s)) for s, e in signals.laughs)
        if laugh > 0.3:
            score += 1.5 + min(2.0, laugh)
            reasons.append("rires")
        if moment.text:
            strong = len(STRONG_WORDS.findall(moment.text))
            if strong:
                score += 1.0 * min(3, strong)
                reasons.append("réaction")
            if "!" in moment.text or "?" in moment.text:
                score += 0.6
                reasons.append("exclamation / question")
        marked = sum(1 for t in signals.markers_us if moment.start_us <= t < moment.end_us)
        if marked:
            score += 2.5 * min(2, marked)
            reasons.append("marqueur")
        events = sum(1 for t in signals.events_us if moment.start_us <= t < moment.end_us)
        if events:
            score += 0.7 * min(3, events)
            reasons.append("déjà souligné (effet, son, titre)")
        cuts = sum(1 for t in signals.cuts_us if moment.start_us < t < moment.end_us)
        if cuts >= 2:
            score += 0.3 * min(4, cuts)
        if signals.motion is not None and signals.motion.size:
            sa, sb = int(seconds[0]), max(int(seconds[0]) + 1, int(seconds[1]))
            chunk = signals.motion[sa:sb]
            if chunk.size:
                value = float(chunk.mean())
                score += 1.2 * value
                if value > 0.55:
                    reasons.append("action à l'image")
        length = moment.length_us / 1e6
        if length > 7:
            score -= (length - 7) * 0.25
        moment.score = round(score, 2)
        moment.reasons = reasons
    return moments


def _trim_to_peak(moment: Moment, length_us: int, levels: np.ndarray | None) -> Moment:
    """Passage trop long pour ce qui reste : on garde le morceau autour du pic."""

    step = 1_000_000 // LEVEL_RATE
    peak = (moment.start_us + moment.end_us) // 2
    if levels is not None and levels.size:
        a, b = moment.start_us // step, max(moment.start_us // step + 1, moment.end_us // step)
        part = levels[a:b]
        if part.size:
            peak = int((a + int(np.argmax(part))) * step)
    start = max(moment.start_us, min(peak - length_us // 2, moment.end_us - length_us))
    return Moment(start, start + length_us, moment.score, list(moment.reasons), moment.text)


def choose(moments: list[Moment], target_us: int,
           levels: np.ndarray | None = None) -> list[Moment]:
    """Les meilleurs jusqu'à la durée voulue, remis dans l'ordre."""

    chosen: list[Moment] = []
    used = 0
    for moment in sorted(moments, key=lambda m: -m.score):
        if used + moment.length_us > target_us + 1_500_000:
            remaining = target_us - used
            if remaining < MIN_WINDOW_US:
                continue
            moment = _trim_to_peak(moment, remaining, levels)
        chosen.append(moment)
        used += moment.length_us
        if used >= target_us - 800_000:
            break
    return sorted(chosen, key=lambda m: m.start_us)


def ranges_to_remove(chosen: list[Moment], total_us: int) -> list[tuple[int, int]]:
    merged: list[list[int]] = []
    for moment in chosen:
        if merged and moment.start_us <= merged[-1][1] + 80_000:
            merged[-1][1] = max(merged[-1][1], moment.end_us)
        else:
            merged.append([moment.start_us, moment.end_us])
    cuts, cursor = [], 0
    for a, b in merged:
        if a - cursor > 40_000:
            cuts.append((cursor, a))
        cursor = b
    if total_us - cursor > 40_000:
        cuts.append((cursor, total_us))
    return cuts


# -- mesures (fil de travail) -----------------------------------------------------------


def read_wav_mono(path: str | Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as handle:
        rate = handle.getframerate()
        channels = handle.getnchannels()
        data = handle.readframes(handle.getnframes())
    samples = np.frombuffer(data, np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        samples = samples[: samples.size // channels * channels].reshape(-1, channels).mean(axis=1)
    return samples, rate


def levels_db(samples: np.ndarray, rate: int) -> np.ndarray:
    hop = max(1, rate // LEVEL_RATE)
    count = samples.size // hop
    if count == 0:
        return np.zeros(0, np.float32)
    frames = samples[: count * hop].reshape(count, hop).astype(np.float64)
    rms = np.sqrt(np.mean(frames * frames, axis=1)) + 1e-9
    return (20 * np.log10(rms)).astype(np.float32)


# V0.23.1 : au-delà d'une minute, un plan n'est plus décodé en entier (un rush de
# 30 min en 4K bloquait le best of) : Cuvio saute à des instants répartis.
MOTION_STREAM_MAX_S = 60.0
MOTION_MAX_SAMPLES = 240


def _clip_motion_stream(ffmpeg: str, media, clip, width: int, height: int) -> list[tuple[float, float]]:
    duration = clip.source_duration_us / 1e6
    command = [ffmpeg, "-v", "error", "-ss", f"{clip.source_in_us / 1e6:.3f}",
               "-t", f"{duration:.3f}", "-i", media.source_path, "-an", "-vf",
               f"fps=2,scale={width}:{height},format=gray", "-f", "rawvideo", "-"]
    try:
        done = subprocess.run(command, capture_output=True, timeout=120,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return []
    size = width * height
    frames = np.frombuffer(done.stdout[: len(done.stdout) // size * size], np.uint8)
    if frames.size < size * 2:
        return []
    frames = frames.reshape(-1, height, width).astype(np.float32)
    diffs = np.abs(np.diff(frames, axis=0)).mean(axis=(1, 2)) / 40.0
    return [((k + 1) * 0.5, float(v)) for k, v in enumerate(diffs)]


def _clip_motion_sampled(ffmpeg: str, media, clip, width: int, height: int,
                         cancel=None, progress=None) -> list[tuple[float, float]]:
    from concurrent.futures import ThreadPoolExecutor

    from cuvio.services.auto_reframe import _grab_pair, _grab_workers

    duration = clip.source_duration_us / 1e6
    count = int(min(MOTION_MAX_SAMPLES, max(2, duration / 2)))
    step = duration / count
    offsets = [min(duration - 0.3, (i + 0.5) * step) for i in range(count)]
    start = clip.source_in_us / 1e6
    out: list[tuple[float, float]] = []
    pool = ThreadPoolExecutor(max_workers=_grab_workers())
    try:
        futures = [pool.submit(_grab_pair, ffmpeg, media.source_path, start + max(0.0, t),
                               width, height) for t in offsets]
        for index, (offset, future) in enumerate(zip(offsets, futures)):
            if cancel is not None and cancel():
                break
            pair = future.result()
            if progress is not None:
                progress((index + 1) / count)
            if len(pair) < 2:
                continue
            a = pair[0].astype(np.float32).mean(axis=2)
            b = pair[1].astype(np.float32).mean(axis=2)
            # deux images à 1/4 s (au lieu de 1/2 s en lecture continue) : ×2
            out.append((offset + 0.25, float(np.abs(b - a).mean()) * 2 / 40.0))
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return out


def motion_per_second(project, ffmpeg: str, cancel=None, progress=None) -> np.ndarray:
    """Mouvement de l'image (0..1) par seconde du montage, d'après les plans de V1
    décodés en tout petit (96 px, 2 images/s ; plans longs : instants répartis)."""

    timeline = project.timeline
    total_s = max(1, int(np.ceil(timeline.duration_us / 1e6)))
    out = np.zeros(total_s, np.float32)
    base = timeline.video_track_ids[0] if timeline.video_track_ids else 0
    clips = []
    for clip in sorted((c for c in timeline.clips if c.track == base),
                       key=lambda c: c.timeline_start_us):
        media = project.media.get(clip.media_id)
        if media is None or media.is_image or not media.has_video or not media.is_online:
            continue
        clips.append((clip, media))
    for number, (clip, media) in enumerate(clips):
        if cancel is not None and cancel():
            break
        if progress is not None:
            progress(number / max(1, len(clips)))
        width, height = 96, max(2, int(96 * media.height / max(1, media.width)) // 2 * 2)
        if clip.source_duration_us / 1e6 <= MOTION_STREAM_MAX_S:
            values = _clip_motion_stream(ffmpeg, media, clip, width, height)
        else:
            inner = None
            if progress is not None:
                def inner(fraction, number=number):
                    progress((number + fraction) / max(1, len(clips)))
            values = _clip_motion_sampled(ffmpeg, media, clip, width, height, cancel, inner)
        speed = (clip.speed_percent or 100) / 100
        for offset, value in values:
            at = clip.timeline_start_us / 1e6 + offset / speed
            index = int(at)
            if 0 <= index < total_s:
                out[index] = max(out[index], min(1.0, value))
    if progress is not None:
        progress(1.0)
    return out


def collect_signals(project, wav_path: str | Path, *, ffmpeg: str | None = None,
                    cancel=None, use_laughs: bool = True, progress=None) -> Signals:
    """``progress(fraction 0..1, texte)`` : rires puis image."""

    samples, rate = read_wav_mono(wav_path)
    timeline = project.timeline
    signals = Signals(duration_us=int(timeline.duration_us), levels=levels_db(samples, rate))
    weight_laughs = 0.5 if use_laughs and ffmpeg else (1.0 if use_laughs else 0.0)

    def step(start: float, weight: float, text: str):
        if progress is None:
            return None
        return lambda fraction: progress(start + weight * max(0.0, min(1.0, fraction)), text)

    if use_laughs:
        try:
            from cuvio.services.voice_turns import detect_laughs

            signals.laughs = detect_laughs(samples, rate, cancel=cancel,
                                           progress=step(0.0, weight_laughs,
                                                         "J'écoute les rires et les réactions…"))
        except Exception:  # noqa: BLE001 - sans rires, le reste marche
            signals.laughs = []
    for clip in timeline.clips:
        if clip.applied_recipes:
            signals.events_us.append(clip.timeline_start_us)
        if not timeline.is_video_track(clip.track) and clip.duration_us < 15_000_000:
            signals.events_us.append(clip.timeline_start_us)
        if timeline.is_video_track(clip.track) and clip.track != timeline.video_track_ids[0]:
            signals.events_us.append(clip.timeline_start_us)
        if timeline.is_video_track(clip.track):
            signals.cuts_us.append(clip.timeline_start_us)
    signals.events_us += [t.timeline_start_us for t in timeline.title_clips]
    signals.markers_us = [int(m.time_us) for m in getattr(project, "markers", []) or []]
    signals.phrases = [(c.start_us, c.end_us, c.text) for c in project.subtitles]
    if ffmpeg and not (cancel is not None and cancel()):
        try:
            signals.motion = motion_per_second(
                project, ffmpeg, cancel,
                step(weight_laughs, 1.0 - weight_laughs, "Je regarde l'action à l'image…"))
        except Exception:  # noqa: BLE001
            signals.motion = None
    return signals


def plan_highlights(signals: Signals, target_us: int) -> tuple[list[Moment], list[tuple[int, int]]]:
    moments = score_moments(windows_from_audio(signals), signals)
    chosen = choose(moments, target_us, signals.levels)
    return chosen, ranges_to_remove(chosen, signals.duration_us)


__all__ = ["Moment", "Signals", "windows_from_audio", "score_moments", "choose",
           "ranges_to_remove", "collect_signals", "plan_highlights", "read_wav_mono",
           "levels_db", "motion_per_second"]
