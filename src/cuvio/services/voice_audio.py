"""Son de la voix (V0.13.5) : mesures et calculs sans interface.

* ``detect_hum`` : ronflement électrique à 50 ou 60 Hz (et ses harmoniques)
  dans un extrait de la voix ;
* ``measure_loudness`` : volume perçu d'un clip (EBU R128, LUFS intégrés),
  après « Voix propre » si elle est active ;
* ``speech_ranges`` : passages parlés sur la timeline, pris dans les
  sous-titres (mots transcrits) ou, à défaut, trouvés par la détection de
  voix de faster-whisper (Silero) sur les clips de voix ;
* ``ducking_points`` : images-clés de volume d'une musique qui baisse sous la
  voix (−15 dB, fondu de 0,8 s par défaut).
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass

import numpy as np

from cuvio.core.models import Project, TimelineClip
from cuvio.infrastructure.ffmpeg_tools import HIDDEN_PROCESS_FLAGS, FFmpegTools

DEFAULT_DUCK_DB = -15.0
DEFAULT_DUCK_FADE_US = 800_000
# Deux passages parlés plus proches que ça : la musique ne remonte pas entre.
DUCK_BRIDGE_US = 1_200_000
VOICE_TARGET_LUFS = -16.0
MUSIC_TARGET_LUFS = -24.0


class VoiceAudioError(RuntimeError):
    pass


def _ffmpeg(tools: FFmpegTools | None) -> str:
    ffmpeg = (tools or FFmpegTools.locate()).ffmpeg
    if not ffmpeg:
        raise VoiceAudioError("FFmpeg est introuvable.")
    return ffmpeg


def is_voice_clip(project: Project, clip: TimelineClip) -> bool:
    """Une voix : « Voix propre » active, ou le son d'une vidéo (rushes)."""

    media = project.media.get(clip.media_id)
    if media is None or not media.has_audio or clip.muted:
        return False
    return bool(clip.voice_enhancement_enabled or media.has_video)


def is_background_clip(project: Project, clip: TimelineClip) -> bool:
    """Musique, ambiance, bruitages : un son sans image, qui n'est pas une voix."""

    media = project.media.get(clip.media_id)
    if media is None or not media.has_audio or clip.muted:
        return False
    return not clip.voice_enhancement_enabled and not media.has_video


# ------------------------------------------------------------------ décodage
def decode_clip(project: Project, clip: TimelineClip, *, rate: int = 16_000,
                max_seconds: float | None = None, tools=None) -> np.ndarray:
    """Son mono d'un clip (plage source), en float32."""

    media = project.media.get(clip.media_id)
    if media is None:
        raise VoiceAudioError("Média introuvable.")
    duration = (clip.source_out_us - clip.source_in_us) / 1_000_000
    if max_seconds is not None:
        duration = min(duration, max_seconds)
    command = [
        _ffmpeg(tools), "-hide_banner", "-loglevel", "error", "-nostdin",
        "-ss", f"{clip.source_in_us / 1_000_000:.6f}", "-t", f"{max(0.05, duration):.6f}",
        "-i", str(media.source_path), "-vn", "-ac", "1", "-ar", str(rate), "-f", "f32le", "-",
    ]
    result = subprocess.run(command, capture_output=True, creationflags=HIDDEN_PROCESS_FLAGS,
                            timeout=600)
    if result.returncode != 0:
        raise VoiceAudioError(
            "Lecture du son impossible : " + result.stderr.decode("utf-8", "replace")[-200:])
    return np.frombuffer(result.stdout, np.float32).copy()


# --------------------------------------------------------------- ronflement
@dataclass
class HumResult:
    frequency: int | None      # 50, 60 ou None
    strength_db: float         # au-dessus du voisinage, moyenne des harmoniques


def detect_hum(samples: np.ndarray, rate: int = 16_000) -> HumResult:
    """Pics fins et réguliers à 50/100/150 Hz (ou 60/120/180) : un ronflement."""

    samples = np.asarray(samples, dtype=np.float64)
    size = 1 << 15                      # résolution 0,5 Hz à 16 kHz
    if len(samples) < size:
        return HumResult(None, 0.0)
    window = np.hanning(size)
    hops = range(0, len(samples) - size, size // 2)
    spectrum = np.zeros(size // 2 + 1)
    count = 0
    for start in list(hops)[:80]:
        block = samples[start:start + size] * window
        spectrum += np.abs(np.fft.rfft(block)) ** 2
        count += 1
    spectrum /= max(1, count)
    resolution = rate / size

    def score(base: int) -> float:
        values = []
        for harmonic in (1, 2, 3):
            frequency = base * harmonic
            index = int(round(frequency / resolution))
            peak = spectrum[max(0, index - 2):index + 3].max()
            around = np.r_[spectrum[index - 24:index - 6], spectrum[index + 7:index + 25]]
            floor = float(np.median(around)) if len(around) else 0.0
            values.append(10 * np.log10((peak + 1e-20) / (floor + 1e-20)))
        return float(np.mean(values))

    fifty, sixty = score(50), score(60)
    best, strength = (50, fifty) if fifty >= sixty else (60, sixty)
    return HumResult(best if strength >= 12.0 else None, round(strength, 1))


# ------------------------------------------------------ avant / après (V0.13.6)
def _decode_with(project: Project, clip: TimelineClip, chain: str, seconds: float,
                 tools=None) -> np.ndarray:
    media = project.media.get(clip.media_id)
    duration = min(seconds, (clip.source_out_us - clip.source_in_us) / 1_000_000)
    command = [
        _ffmpeg(tools), "-hide_banner", "-loglevel", "error", "-nostdin",
        "-ss", f"{clip.source_in_us / 1_000_000:.6f}", "-t", f"{max(0.05, duration):.6f}",
        "-i", str(media.source_path), "-vn",
        "-af", "aresample=48000,aformat=sample_fmts=s16:channel_layouts=stereo"
        + (("," + chain) if chain else ""),
        "-ac", "1", "-ar", "16000", "-f", "f32le", "-",
    ]
    result = subprocess.run(command, capture_output=True, creationflags=HIDDEN_PROCESS_FLAGS,
                            timeout=600)
    if result.returncode != 0:
        raise VoiceAudioError(
            "Lecture du son impossible : " + result.stderr.decode("utf-8", "replace")[-200:])
    return np.frombuffer(result.stdout, np.float32).astype(np.float64)


def voice_levels(samples: np.ndarray, rate: int = 16_000) -> dict:
    """Bruit de fond (pauses) et voix, en dBFS, sur des tranches de 50 ms."""

    size = rate // 20
    count = len(samples) // size
    if count < 10:
        return {"noise_db": None, "voice_db": None, "gap_db": None}
    frames = samples[: count * size].reshape(count, size)
    levels = 10 * np.log10(np.mean(frames ** 2, axis=1) + 1e-12)
    noise = float(np.percentile(levels, 10))
    voice = float(np.percentile(levels, 90))
    return {"noise_db": round(noise, 1), "voice_db": round(voice, 1),
            "gap_db": round(voice - noise, 1)}


def voice_effect(project: Project, clip: TimelineClip, settings: dict, *,
                 seconds: float = 60.0, tools=None) -> dict:
    """Mesure ce que « Voix propre » change sur ce clip : bruit, voix, écart."""

    from cuvio.core.audio_enhancement import voice_chain_filters

    before = voice_levels(_decode_with(project, clip, "", seconds, tools))
    after = voice_levels(_decode_with(
        project, clip, ",".join(voice_chain_filters(settings)), seconds, tools))
    return {"before": before, "after": after}


# ---------------------------------------------------------------- volume perçu
_INTEGRATED = re.compile(r"I:\s*(-?\d+(?:\.\d+)?|-inf)\s*LUFS")


def measure_loudness(project: Project, clip: TimelineClip, *, tools=None,
                     with_voice_chain: bool = True) -> float | None:
    """Volume perçu du clip en LUFS (None : silence)."""

    from cuvio.core.audio_enhancement import voice_enhancement_filter

    media = project.media.get(clip.media_id)
    if media is None or not media.has_audio:
        return None
    chain = "anull"
    if with_voice_chain and clip.voice_enhancement_enabled:
        chain = "aformat=sample_fmts=s16:channel_layouts=stereo" + voice_enhancement_filter(clip)
    duration = max(0.05, (clip.source_out_us - clip.source_in_us) / 1_000_000)
    command = [
        _ffmpeg(tools), "-hide_banner", "-nostats", "-nostdin",
        "-ss", f"{clip.source_in_us / 1_000_000:.6f}", "-t", f"{duration:.6f}",
        "-i", str(media.source_path), "-vn",
        "-af", f"aresample=48000,{chain},ebur128=framelog=quiet", "-f", "null", "-",
    ]
    result = subprocess.run(command, capture_output=True, creationflags=HIDDEN_PROCESS_FLAGS,
                            timeout=900)
    text = result.stderr.decode("utf-8", "replace")
    found = _INTEGRATED.findall(text)
    if result.returncode != 0 or not found:
        raise VoiceAudioError("Mesure du volume impossible : " + text[-200:])
    value = found[-1]
    if value == "-inf":
        return None
    lufs = float(value)
    return None if lufs < -69.0 else lufs


def loudness_target(project: Project, clip: TimelineClip) -> float:
    return VOICE_TARGET_LUFS if is_voice_clip(project, clip) else MUSIC_TARGET_LUFS


# ---------------------------------------------------------- passages parlés
def _merge(ranges: list[tuple[int, int]], bridge_us: int) -> list[tuple[int, int]]:
    merged: list[tuple[int, int]] = []
    for start, end in sorted(ranges):
        if end <= start:
            continue
        if merged and start - merged[-1][1] <= bridge_us:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def speech_ranges_from_subtitles(project: Project) -> list[tuple[int, int]]:
    ranges = []
    for cue in project.subtitles:
        if cue.words:
            ranges.extend((word.start_us, word.end_us) for word in cue.words)
        else:
            ranges.append((cue.start_us, cue.end_us))
    return _merge(ranges, 250_000)


def speech_ranges_from_audio(project: Project, *, tools=None, progress=None,
                             cancel_event=None) -> list[tuple[int, int]]:
    """Détection de la voix (Silero, livré avec faster-whisper) sur les clips de voix."""

    from faster_whisper.vad import VadOptions, get_speech_timestamps

    voices = [clip for clip in project.timeline.clips if is_voice_clip(project, clip)]
    ranges: list[tuple[int, int]] = []
    for index, clip in enumerate(voices):
        if cancel_event is not None and cancel_event.is_set():
            raise VoiceAudioError("Analyse annulée.")
        if progress is not None:
            progress(round(80 * index / max(1, len(voices))),
                     f"Écoute des voix… {index + 1}/{len(voices)}")
        samples = decode_clip(project, clip, tools=tools)
        if not len(samples):
            continue
        speed = max(0.01, clip.speed_percent / 100.0)
        for item in get_speech_timestamps(
                samples, VadOptions(threshold=0.4, min_silence_duration_ms=300,
                                    speech_pad_ms=150)):
            start = clip.timeline_start_us + round(item["start"] / 16_000 * 1e6 / speed)
            end = clip.timeline_start_us + round(item["end"] / 16_000 * 1e6 / speed)
            start, end = max(start, clip.timeline_start_us), min(end, clip.timeline_end_us)
            if end > start:
                ranges.append((start, end))
    return _merge(ranges, 250_000)


# ------------------------------------------------- musique qui baisse (ducking)
def ducking_points(
    clip: TimelineClip,
    speech: list[tuple[int, int]],
    *,
    base_db: float,
    depth_db: float = DEFAULT_DUCK_DB,
    fade_us: int = DEFAULT_DUCK_FADE_US,
) -> list[tuple[int, float]]:
    """Images-clés (temps relatif au clip, dB) de la musique sous la voix.

    La musique commence à baisser ``fade_us`` avant la première syllabe et
    remonte en ``fade_us`` après la dernière ; deux passages séparés de moins
    de ``DUCK_BRIDGE_US`` + 2 fondus restent baissés entre les deux.
    """

    start, end = clip.timeline_start_us, clip.timeline_end_us
    low = max(-60.0, base_db + depth_db)
    fade = max(50_000, int(fade_us))
    zones = []
    for begin, finish in _merge(speech, DUCK_BRIDGE_US + 2 * fade):
        zone = (begin - fade, finish + fade)
        if zone[1] <= start or zone[0] >= end:
            continue
        zones.append(zone)
    if not zones:
        return []
    points: list[tuple[int, float]] = []

    def add(time_us: int, value: float) -> None:
        relative = max(0, min(end - start, time_us - start))
        if points and points[-1][0] == relative:
            points[-1] = (relative, value)
        elif not points or relative > points[-1][0]:
            points.append((relative, value))

    for zone_start, zone_end in zones:
        down_start, down_end = zone_start, zone_start + fade
        up_start, up_end = zone_end - fade, zone_end
        if down_start <= start:
            add(start, low if down_end <= start else base_db + depth_db
                * (start - down_start) / fade)
        else:
            add(down_start, base_db)
        add(min(down_end, end), low if down_end <= end else base_db + depth_db
            * (end - down_start) / fade)
        if up_start < end:
            add(max(up_start, start), low)
            add(min(up_end, end), base_db if up_end <= end else low - depth_db
                * (end - up_start) / fade)
    if len(points) == 1:
        points.append((end - start, points[0][1]))
    return [(time_us, round(value, 2)) for time_us, value in points]


__all__ = [
    "DEFAULT_DUCK_DB",
    "DEFAULT_DUCK_FADE_US",
    "HumResult",
    "MUSIC_TARGET_LUFS",
    "VOICE_TARGET_LUFS",
    "VoiceAudioError",
    "decode_clip",
    "detect_hum",
    "ducking_points",
    "is_background_clip",
    "is_voice_clip",
    "loudness_target",
    "measure_loudness",
    "speech_ranges_from_audio",
    "speech_ranges_from_subtitles",
    "voice_effect",
    "voice_levels",
]
