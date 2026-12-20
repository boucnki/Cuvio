"""V1.3.0 : musique ou parole ? (YAMNet, fourni avec Cuvio, Apache-2.0).

« Générer les sous-titres » sur une chanson écoutait la musique comme une voix française :
quatre phrases inventées (« Sous-titres par Jérémy Diaz »). Quand la séquence ne contient
que des sons sans image (mp3, wav…) et que ce son est surtout de la musique, Cuvio passe
tout seul aux « Paroles de la musique » (recherche en ligne puis écoute, langue détectée).
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass

import numpy as np

from cuvio.core.models import Project
from cuvio.infrastructure.ffmpeg_tools import HIDDEN_PROCESS_FLAGS

RATE = 16_000
WINDOW = 15_600                    # fenêtre YAMNet (0,975 s)
SPEECH, MUSIC = 0, 132             # classes AudioSet
SINGING = range(24, 35)            # Singing, Choir, … Rapping, Humming
MAX_WINDOWS = 24
MAX_DECODE_S = 600
MUSIC_MIN = 0.30


@dataclass(slots=True)
class AudioKind:
    music: float = 0.0
    speech: float = 0.0
    singing: float = 0.0
    windows: int = 0

    @property
    def is_music(self) -> bool:
        return self.windows > 0 and self.music >= MUSIC_MIN and self.music > self.speech

    def as_dict(self) -> dict:
        return {"music": round(self.music, 3), "speech": round(self.speech, 3),
                "singing": round(self.singing, 3), "windows": self.windows}


def classify(samples: np.ndarray, *, model=None) -> AudioKind:
    """Moyenne des scores sur des fenêtres réparties (silences ignorés)."""

    samples = np.asarray(samples, np.float32)
    if samples.size < WINDOW:
        return AudioKind()
    if model is None:
        from cuvio.services.voice_turns import _session

        session, name = _session()

        def model(window):
            return session.run(None, {name: window})[0][0]
    starts = np.linspace(0, samples.size - WINDOW, num=min(MAX_WINDOWS * 2,
                                                          max(1, samples.size // WINDOW)))
    rows = []
    for start in starts.astype(int):
        window = samples[start:start + WINDOW]
        if float(np.sqrt(np.mean(window ** 2))) < 0.003:
            continue
        rows.append(np.asarray(model(window), np.float32))
        if len(rows) >= MAX_WINDOWS:
            break
    if not rows:
        return AudioKind()
    mean = np.mean(rows, axis=0)
    return AudioKind(music=float(mean[MUSIC]), speech=float(mean[SPEECH]),
                     singing=float(np.sum(mean[list(SINGING)])), windows=len(rows))


def only_sound_files(project: Project) -> bool:
    """La séquence ne fait entendre que des sons sans image (mp3, wav, ogg…)."""

    from cuvio.services.fast_audio_mix import audible_clips

    clips = audible_clips(project)
    return bool(clips) and all(not project.media[c.media_id].has_video for c in clips)


def clip_kind(ffmpeg: str, path: str, start_us: int, duration_us: int, *, model=None) -> AudioKind:
    seconds = min(MAX_DECODE_S, max(0.0, duration_us / 1e6))
    if not ffmpeg or seconds <= 1.0:
        return AudioKind()
    try:
        done = subprocess.run(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
             "-ss", f"{start_us / 1e6:.3f}", "-t", f"{seconds:.3f}", "-i", path,
             "-vn", "-ac", "1", "-ar", str(RATE), "-f", "f32le", "pipe:1"],
            capture_output=True, timeout=120, creationflags=HIDDEN_PROCESS_FLAGS)
    except (OSError, subprocess.SubprocessError):
        return AudioKind()
    if done.returncode != 0:
        return AudioKind()
    try:
        return classify(np.frombuffer(done.stdout, np.float32), model=model)
    except Exception:  # noqa: BLE001 - modèle absent : on ne change rien
        return AudioKind()


__all__ = ["AudioKind", "classify", "clip_kind", "only_sound_files"]


# -- V1.4.0 : où l'on parle, même sous une musique ou un bruit de fond ---------------------

HOP = 7_680                       # 0,48 s entre deux fenêtres
SPEECH_CLASSES = list(range(0, 13)) + list(range(24, 35))    # parole, cris, chuchotis, chant
SPEECH_MIN = 0.10                 # seuil « parole » hors musique
SPEECH_MIN_UNDER_MUSIC = 0.05     # sous une musique forte, la voix ne score que 0,05 à 0,3
MERGE_GAP_S = 0.8
PAD_S = 0.35
MIN_REGION_S = 0.35
MAX_CHUNK_S = 28.0                # le lot de Whisper fait 30 s


@dataclass(slots=True)
class SpeechMap:
    """Scores toutes les 0,48 s : parole (et chant), musique, silence."""

    speech: np.ndarray
    music: np.ndarray
    active: np.ndarray            # fenêtre non silencieuse
    hop_s: float = HOP / RATE

    @property
    def background_share(self) -> float:
        """Part des passages parlés où un fond (musique, bruit) est bien présent."""

        voiced = self.voiced()
        if not voiced.any():
            return 0.0
        busy = voiced & ((self.music >= 0.12) | (self.speech < 0.55))
        return float(busy.sum() / voiced.sum())

    def voiced(self) -> np.ndarray:
        """Fenêtres où l'on parle (seuil plus bas quand la musique couvre la voix :
        mesuré sur une voix sous une musique à 0 dB, 96 % des mots retrouvés contre
        44 % pour le détecteur de silence de Whisper)."""

        limit = np.where(self.music >= 0.3, SPEECH_MIN_UNDER_MUSIC, SPEECH_MIN)
        return self.active & (self.speech >= limit)

    def speech_at(self, start_s: float, end_s: float) -> float:
        a = max(0, int(start_s / self.hop_s) - 1)
        b = max(a + 1, int(np.ceil(end_s / self.hop_s)))
        part = self.speech[a:b]
        return float(part.max()) if part.size else 0.0


def speech_map(samples: np.ndarray, *, model=None, threads: int | None = None) -> SpeechMap:
    samples = np.asarray(samples, np.float32)
    count = 0 if samples.size < WINDOW else 1 + (samples.size - WINDOW) // HOP
    speech = np.zeros(count, np.float32)
    music = np.zeros(count, np.float32)
    active = np.zeros(count, bool)
    if count == 0:
        return SpeechMap(speech, music, active)
    if model is None:
        session, name = _yamnet(threads)

        def model(window):
            return session.run(None, {name: window})[0][0]
    for k in range(count):
        window = samples[k * HOP: k * HOP + WINDOW]
        if float(np.abs(window).max(initial=0.0)) < 2e-3:
            continue
        scores = np.asarray(model(window), np.float32)
        active[k] = True
        speech[k] = min(1.0, float(scores[SPEECH_CLASSES].max()))
        music[k] = float(scores[MUSIC])
    return SpeechMap(speech, music, active)


_SESSIONS: dict = {}


def _yamnet(threads: int | None):
    """YAMNet avec autant de fils que le PC le permet (2 avant : lent sur un 8 cœurs)."""

    from cuvio.services.machine import cpu_threads

    count = int(threads or max(1, min(4, cpu_threads() // 2)))
    if count not in _SESSIONS:
        import onnxruntime as ort

        from cuvio.services.voice_turns import yamnet_path

        options = ort.SessionOptions()
        options.intra_op_num_threads = count
        options.log_severity_level = 3
        session = ort.InferenceSession(str(yamnet_path()), options,
                                       providers=["CPUExecutionProvider"])
        _SESSIONS[count] = (session, session.get_inputs()[0].name)
    return _SESSIONS[count]


def _merge(ranges: list[tuple[float, float]], gap: float) -> list[tuple[float, float]]:
    out: list[list[float]] = []
    for start, end in sorted(ranges):
        if out and start - out[-1][1] <= gap:
            out[-1][1] = max(out[-1][1], end)
        else:
            out.append([start, end])
    return [(a, b) for a, b in out]


def speech_regions(smap: SpeechMap, duration_s: float,
                   extra: list[tuple[float, float]] | None = None) -> list[tuple[float, float]]:
    """Passages à écouter : parole vue par YAMNet (même sous un fond), unie aux
    passages de l'autre détecteur (``extra``, Silero), avec une marge."""

    hop = smap.hop_s
    ranges = [(k * hop, k * hop + WINDOW / RATE) for k in np.flatnonzero(smap.voiced())]
    ranges += list(extra or [])
    merged = _merge(ranges, MERGE_GAP_S)
    padded = [(max(0.0, a - PAD_S), min(duration_s, b + PAD_S)) for a, b in merged]
    return [(round(a, 3), round(b, 3)) for a, b in _merge(padded, 0.0) if b - a >= MIN_REGION_S]


def quietest_point(audio, lo_s: float, hi_s: float, frame_s: float = 0.03) -> float | None:
    """Instant le plus calme (énergie sur 30 ms) entre ``lo_s`` et ``hi_s``."""

    if audio is None or hi_s - lo_s < frame_s * 2:
        return None
    a, b = max(0, int(lo_s * RATE)), min(int(np.asarray(audio).size), int(hi_s * RATE))
    step = max(1, int(frame_s * RATE))
    count = (b - a) // step
    if count < 2:
        return None
    frames = np.asarray(audio[a:a + count * step], np.float32).reshape(count, step)
    energy = np.einsum("ij,ij->i", frames, frames)
    return (a + (int(np.argmin(energy)) + 0.5) * step) / RATE


def split_for_batches(regions: list[tuple[float, float]], smap: SpeechMap | None = None,
                      limit_s: float = MAX_CHUNK_S, audio=None) -> list[tuple[float, float]]:
    """Coupe les passages de plus de ``limit_s`` à l'endroit le moins parlé.

    V1.10.0 : avec le son (``audio``), la coupe tombe sur les 30 ms les plus calmes
    de la fin du passage : une coupe au milieu d'un mot faisait perdre « une
    psychologue » entre deux passages (mesuré chez Clément)."""

    out: list[tuple[float, float]] = []
    for start, end in regions:
        while end - start > limit_s:
            cut = start + limit_s
            quiet = quietest_point(audio, start + limit_s * 0.6, start + limit_s)
            if quiet is not None:
                cut = min(start + limit_s, max(start + 1.0, quiet))
            elif smap is not None and smap.speech.size:
                hop = smap.hop_s
                lo, hi = int((start + limit_s * 0.6) / hop), int((start + limit_s) / hop)
                part = smap.speech[lo:hi]
                if part.size:
                    cut = (lo + int(np.argmin(part))) * hop + WINDOW / RATE / 2
                    cut = min(start + limit_s, max(start + 1.0, cut))
            out.append((start, cut))
            start = cut
        out.append((start, end))
    return out


__all__ += ["SpeechMap", "quietest_point", "speech_map", "speech_regions", "split_for_batches"]
