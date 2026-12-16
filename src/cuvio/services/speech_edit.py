"""Montage par le texte (V0.13.1).

Les mots de la transcription (piste de sous-titres d'origine, avec les temps
de Whisper) deviennent un texte : on barre des mots, des « euh » ou des
pauses, et Cuvio coupe les passages correspondants dans toute la timeline.

Avant de couper, chaque bord de passage est **recalé sur le son réel** :
Whisper place les mots à ±0,1–0,2 s ; une coupe à cet endroit mange souvent
le début ou la fin d'une syllabe. On cherche donc, autour de chaque bord, le
point le plus calme de l'enveloppe sonore du montage (fenêtres de 10 ms).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from cuvio.core.models import Project

# Hésitations (français d'abord, puis anglais, espagnol, allemand…). Mots
# qui ne servent qu'à hésiter : jamais « bon », « ben », « alors », « voilà ».
FILLERS = frozenset({
    "euh", "euhh", "euuh", "euhm", "heu", "heuu", "hum", "humm", "hmm", "hm", "mmh", "mh",
    "mm", "mmm", "uh", "uhh", "um", "umm", "uhm", "erm", "er", "ehm", "äh", "ähm", "öh",
    "eh", "ehh", "ah", "aah",
})
# « ah », « eh » peuvent être de vrais mots : seulement s'ils sont seuls
# (entre deux pauses ou suivis d'une virgule).
_WEAK_FILLERS = frozenset({"ah", "aah", "eh", "ehh"})

DEFAULT_PAUSE_US = 1_000_000
DEFAULT_AIR_US = 150_000
# Marge autour d'un mot supprimé avant le recalage.
WORD_MARGIN_US = 40_000
# Recalage : recherche du point le plus calme à ±120 ms du bord prévu.
REFINE_WINDOW_US = 120_000
ENVELOPE_STEP_US = 10_000


@dataclass(frozen=True)
class SpokenWord:
    index: int
    text: str
    start_us: int
    end_us: int
    speaker: str = ""      # V0.13.3 : personne qui dit ce mot

    @property
    def bare(self) -> str:
        text = unicodedata.normalize("NFKC", self.text).lower()
        return re.sub(r"[^\w']+", "", text)


@dataclass(frozen=True)
class Pause:
    after: int          # index du mot qui précède
    start_us: int
    end_us: int

    @property
    def duration_us(self) -> int:
        return self.end_us - self.start_us


def can_edit_by_text(project: Project) -> tuple[bool, str]:
    """(possible, raison) : il faut une transcription avec les temps des mots."""

    if not project.subtitles:
        return False, "Transcrivez d’abord le montage (fenêtre Sous-titres)."
    if project.subtitle_translated_from:
        return False, ("La piste affichée est une traduction : affichez la langue "
                       "d’origine pour monter par le texte.")
    if not any(cue.words for cue in project.subtitles):
        return False, ("Ces sous-titres n’ont pas les temps des mots (import SRT) : "
                       "transcrivez le montage.")
    return True, ""


def spoken_words(project: Project) -> list[SpokenWord]:
    words = []
    for cue in sorted(project.subtitles, key=lambda c: c.start_us):
        for word in cue.words:
            if word.text.strip():
                words.append((int(word.start_us), int(word.end_us), word.text.strip(),
                              cue.speaker))
    words.sort()
    return [SpokenWord(i, text, start, end, speaker)
            for i, (start, end, text, speaker) in enumerate(words)]


def find_fillers(words: list[SpokenWord]) -> list[int]:
    result = []
    for position, word in enumerate(words):
        bare = word.bare
        if bare not in FILLERS:
            continue
        if bare in _WEAK_FILLERS:
            alone = word.text.rstrip().endswith((",", "…", "...")) or (
                position + 1 < len(words) and words[position + 1].start_us - word.end_us > 300_000)
            if not alone:
                continue
        result.append(word.index)
    return result


def find_pauses(words: list[SpokenWord], minimum_us: int = DEFAULT_PAUSE_US) -> list[Pause]:
    pauses = []
    for left, right in zip(words, words[1:]):
        if right.start_us - left.end_us >= minimum_us:
            pauses.append(Pause(left.index, left.end_us, right.start_us))
    return pauses


def removal_ranges(
    words: list[SpokenWord],
    removed_words: set[int],
    removed_pauses: list[Pause],
    *,
    air_us: int = DEFAULT_AIR_US,
) -> list[tuple[int, int]]:
    """Passages à couper (temps de la timeline), avant recalage.

    * mots barrés consécutifs : du début du premier à la fin du dernier, sans
      jamais entrer dans un mot gardé ;
    * pause : on garde ``air_us`` après le mot précédent et avant le suivant.
    """

    ranges: list[tuple[int, int]] = []
    position = 0
    while position < len(words):
        if words[position].index not in removed_words:
            position += 1
            continue
        first = position
        while position + 1 < len(words) and words[position + 1].index in removed_words:
            position += 1
        last = position
        previous_end = words[first - 1].end_us if first > 0 else 0
        next_start = words[last + 1].start_us if last + 1 < len(words) else None
        start = max(previous_end, words[first].start_us - WORD_MARGIN_US)
        end = words[last].end_us + WORD_MARGIN_US
        if next_start is not None:
            end = min(next_start, end)
            # Ce qui reste du silence entre les deux mots gardés : au plus une
            # pause « normale » (l'air des deux côtés).
            gap_before = words[first].start_us - previous_end
            gap_after = next_start - words[last].end_us
            if gap_before + gap_after > 2 * air_us:
                start = min(start, previous_end + air_us) if first > 0 else start
                end = max(end, next_start - air_us)
        ranges.append((start, end))
        position += 1
    for pause in removed_pauses:
        start, end = pause.start_us + air_us, pause.end_us - air_us
        if end > start:
            ranges.append((start, end))
    return merge_ranges(ranges)


def merge_ranges(ranges: list[tuple[int, int]], gap_us: int = 0) -> list[tuple[int, int]]:
    merged: list[list[int]] = []
    for start, end in sorted((int(a), int(b)) for a, b in ranges if b > a):
        if merged and start <= merged[-1][1] + gap_us:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [(a, b) for a, b in merged]


# ----------------------------------------------------------------- recalage
def envelope(samples, sample_rate: int):
    """Énergie (RMS) par fenêtre de 10 ms d'un signal mono numpy."""

    import numpy as np

    step = max(1, int(round(sample_rate * ENVELOPE_STEP_US / 1_000_000)))
    usable = len(samples) // step * step
    if usable == 0:
        return np.zeros(0, dtype=np.float32)
    frames = np.asarray(samples[:usable], dtype=np.float32).reshape(-1, step)
    return np.sqrt(np.mean(frames * frames, axis=1))


def refine_point(time_us: int, energy, low_us: int, high_us: int) -> int:
    """Point le plus calme autour de ``time_us`` (dans [low, high])."""

    import numpy as np

    if energy is None or len(energy) == 0:
        return int(time_us)
    low = max(low_us, time_us - REFINE_WINDOW_US, 0)
    high = min(high_us, time_us + REFINE_WINDOW_US)
    first = int(low // ENVELOPE_STEP_US)
    last = int(high // ENVELOPE_STEP_US)
    first = max(0, min(first, len(energy) - 1))
    last = max(first, min(last, len(energy) - 1))
    window = energy[first:last + 1]
    if len(window) == 0:
        return int(time_us)
    quietest = float(np.min(window))
    # Parmi les fenêtres presque aussi calmes, la plus proche du bord prévu.
    candidates = np.nonzero(window <= quietest * 1.15 + 1e-6)[0]
    target = (time_us // ENVELOPE_STEP_US) - first
    best = int(candidates[np.argmin(np.abs(candidates - target))])
    return int((first + best) * ENVELOPE_STEP_US + ENVELOPE_STEP_US // 2)


def refine_ranges(ranges: list[tuple[int, int]], energy,
                  words: list[SpokenWord]) -> list[tuple[int, int]]:
    """Recale chaque bord sur le son, sans entamer de plus de 60 ms un mot
    gardé voisin (les temps de Whisper restent un repère)."""

    kept = sorted((w.start_us, w.end_us) for w in words)
    refined = []
    for start, end in ranges:
        before = max((e for s, e in kept if e <= start + 1_000), default=0)
        after = min((s for s, e in kept if s >= end - 1_000), default=end + REFINE_WINDOW_US)
        new_start = refine_point(start, energy, before - 60_000, end - 20_000)
        new_end = refine_point(end, energy, new_start + 20_000, after + 60_000)
        if new_end - new_start >= 20_000:
            refined.append((new_start, new_end))
    return merge_ranges(refined)


def load_envelope(wav_path) -> object:
    """Enveloppe d'un WAV (16 bits) rendu par ``render_audio_mix``."""

    import wave

    import numpy as np

    with wave.open(str(wav_path), "rb") as handle:
        rate = handle.getframerate()
        channels = handle.getnchannels()
        width = handle.getsampwidth()
        data = handle.readframes(handle.getnframes())
    if width != 2:
        return None
    samples = np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1)
    return envelope(samples, rate)


__all__ = [
    "DEFAULT_AIR_US",
    "DEFAULT_PAUSE_US",
    "FILLERS",
    "Pause",
    "SpokenWord",
    "can_edit_by_text",
    "envelope",
    "find_fillers",
    "find_pauses",
    "load_envelope",
    "merge_ranges",
    "refine_point",
    "refine_ranges",
    "removal_ranges",
    "spoken_words",
]
