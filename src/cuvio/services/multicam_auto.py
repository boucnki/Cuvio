"""V0.19.1 : montage multicam automatique.

Demande de Clément (2026-12-06) : « ça devrait être automatique, préciser avant
si on veut beaucoup de changements de plan ou non ». On choisit un **rythme**
(Posé, Normal, Dynamique) et Cuvio monte la séquence multicam :

- **musique** (concert, clip) : les changements tombent sur les temps, de
  préférence sur le premier temps d'une mesure ; plans plus courts quand la
  musique est forte, plus longs dans les passages calmes ; un plan large au
  début d'une nouvelle partie ;
- **parole** (interview, podcast) : on montre celui qui parle (la caméra dont le
  micro l'entend le plus fort, par rapport à son niveau habituel), on coupe
  pendant les pauses, et un plan large quand les échanges vont vite ;
- dans les deux cas : jamais deux fois le même angle d'affilée, les angles peu
  utilisés reviennent, une caméra floue, noire ou qui bouge trop est évitée
  (analyse des images de ``music_edit.analyze_rush``, gardée sur le disque).

Deux étapes : ``analyze`` (lente, dans un fil : son de chaque caméra, musique,
images) puis ``plan`` (instantanée : un autre rythme ou « autre version » ne
réanalyse rien). Rien ici ne dépend de Qt.
"""

from __future__ import annotations

import math
import random
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np

from cuvio.services.multicam_edit import angle_span, covers

LEVEL_RATE = 10                  # niveaux sonores : valeurs par seconde
LEVEL_DECODE_RATE = 4000
MUSIC_RATE = 11_025
SILENCE_DB = -60.0

RHYTHMS: dict[str, tuple[float, float] | None] = {
    "un": None,
    "pose": (6.0, 12.0),
    "normal": (3.0, 7.0),
    "dynamique": (1.5, 4.0),
}
RHYTHM_LABELS = {"un": "Un seul angle", "pose": "Posé (plans de 6 à 12 s)",
                 "normal": "Normal (3 à 7 s)", "dynamique": "Dynamique (1,5 à 4 s)"}
MODE_LABELS = {"auto": "Automatique", "musique": "Musique (sur les temps)",
               "parole": "Parole (qui parle)"}
RHYTHM_ALIASES = {"pose": "pose", "posé": "pose", "calme": "pose", "lent": "pose",
                  "normal": "normal", "moyen": "normal", "auto": "normal",
                  "dynamique": "dynamique", "rapide": "dynamique", "energique": "dynamique",
                  "énergique": "dynamique", "un": "un", "aucun": "un", "un seul angle": "un"}


def normalize_rhythm(value) -> str:
    key = str(value or "normal").strip().lower()
    return RHYTHM_ALIASES.get(key, "normal")


def normalize_mode(value) -> str:
    key = str(value or "auto").strip().lower()
    if key.startswith("mus") or key in ("concert", "clip"):
        return "musique"
    if key.startswith("par") or key in ("interview", "podcast", "voix", "dialogue"):
        return "parole"
    return "auto"


# -- analyse ------------------------------------------------------------------------------


@dataclass
class AutoAnalysis:
    """Ce qu'il faut savoir pour monter ; temps en secondes sur la séquence."""

    end_s: float
    angles: list[dict]                            # Timeline.multicam["angles"] (copie)
    beats: list[float] = field(default_factory=list)
    downbeats: list[bool] = field(default_factory=list)
    energy: list[float] = field(default_factory=list)     # par temps, 0..1
    sections: list[float] = field(default_factory=list)   # débuts de parties
    bpm: float = 0.0
    speech: np.ndarray | None = None              # parole/son présent par 1/10 s (bool)
    pause_ratio: float = 0.0
    levels: dict[int, np.ndarray] = field(default_factory=dict)   # dB par 1/10 s (nan dehors)
    quality: dict[int, tuple[float, list[float], list[tuple[float, float]]]] = \
        field(default_factory=dict)               # angle : (fps, intérêt, passages utilisables)
    faces: dict[int, float] = field(default_factory=dict)        # taille moyenne des visages
    motion: dict[int, float] = field(default_factory=dict)       # V0.19.2 : mouvement moyen 0..1
    curves: dict[int, dict] = field(default_factory=dict)        # V0.19.3 : act, face, good
    window: tuple[float, float] | None = None     # V0.19.4 : partie de la séquence où il y a du son
    voices: np.ndarray | None = None              # V0.19.6 : voix (empreinte) par 1/10 s, −1 sinon
    voice_count: int = 0
    laughs: list[tuple[float, float]] = field(default_factory=list)   # V0.19.6 : rires (s)
    mouths: list[np.ndarray] = field(default_factory=list)  # V0.19.6 : bouche par personne

    @property
    def detected_mode(self) -> str:
        """Parole s'il y a des pauses franches ou si les temps sont flous."""

        if not self.beats or self.bpm <= 0:
            return "parole"
        return "parole" if self.pause_ratio >= 0.08 else "musique"

    def energy_at(self, time_s: float) -> float:
        if not self.beats or not self.energy:
            return 0.5
        index = int(np.searchsorted(np.asarray(self.beats), time_s, side="right")) - 1
        return float(self.energy[max(0, min(len(self.energy) - 1, index))])


def levels_db(samples: np.ndarray, rate: int, out_rate: int = LEVEL_RATE) -> np.ndarray:
    hop = max(1, rate // out_rate)
    count = len(samples) // hop
    if count < 1:
        return np.zeros(0, np.float32)
    frames = samples[: count * hop].reshape(count, hop).astype(np.float64)
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    return np.maximum(SILENCE_DB, 20.0 * np.log10(np.maximum(rms, 1e-9))).astype(np.float32)


def place_on_sequence(values: np.ndarray, start_s: float, length: int) -> np.ndarray:
    """Valeurs d'un média (1/10 s) posées sur la séquence (nan hors du média)."""

    out = np.full(length, np.nan, np.float32)
    shift = int(round(start_s * LEVEL_RATE))
    lo, hi = max(0, shift), min(length, shift + len(values))
    if hi > lo:
        out[lo:hi] = values[lo - shift: hi - shift]
    return out


def sound_window(levels: np.ndarray, end_s: float, *, lead_s: float = 1.0,
                 tail_s: float = 2.0, min_gain_s: float = 6.0) -> tuple[float, float] | None:
    """V0.19.4 : (début, fin) de la partie de la séquence où le son principal se fait
    entendre, avec un peu d'air avant et après ; ``None`` si le son couvre (presque)
    toute la séquence ou si on ne trouve rien de net. Une intro vide ou un silence
    de fin n'ont pas leur place dans un montage."""

    values = np.nan_to_num(np.asarray(levels, np.float32), nan=-120.0)
    if values.size < 10 * LEVEL_RATE:
        return None
    loud = float(np.percentile(values, 95))
    if loud < -50.0:
        return None
    present = values > max(-60.0, loud - 35.0)
    # on ignore les petits bruits isolés : 2 s de son continu (à 90 %)
    span = 2 * LEVEL_RATE
    kernel = np.ones(span, np.float32) / span
    firm = np.convolve(present.astype(np.float32), kernel, mode="same") >= 0.9
    where = np.flatnonzero(firm)
    if where.size == 0:
        return None
    first = max(0.0, where[0] / LEVEL_RATE - span / 2 / LEVEL_RATE)
    last = min(end_s, (where[-1] + 1) / LEVEL_RATE + span / 2 / LEVEL_RATE)
    start = max(0.0, first - lead_s)
    stop = min(end_s, last + tail_s)
    if stop - start < 8.0 or (start + (end_s - stop)) < min_gain_s:
        return None
    return round(start, 3), round(stop, 3)


def speech_activity(levels: np.ndarray) -> tuple[np.ndarray, float]:
    """(son présent par 1/10 s, part des pauses franches) d'après le son principal.

    Pause franche : au moins 0,3 s à 12 dB sous le niveau médian. La parole en a
    beaucoup (15 % sur l'interview de test), la musique presque pas (3 % sur le
    concert). Le silence avant le début et après la fin ne compte pas (une caméra
    qui tourne avant le premier morceau)."""

    valid_mask = ~np.isnan(levels)
    valid = levels[valid_mask]
    if valid.size < 10:
        return np.zeros(levels.size, bool), 0.0
    median = float(np.median(valid))
    filled = np.nan_to_num(levels, nan=SILENCE_DB)
    active = filled > median - 12.0
    live = np.flatnonzero(filled > median - 20.0)
    if live.size < 10:
        return active, 0.0
    lo, hi = int(live[0]), int(live[-1]) + 1
    pauses = 0
    run = 0
    for value in active[lo:hi]:
        if not value:
            run += 1
            continue
        if run >= 3:
            pauses += run
        run = 0
    return active, pauses / max(1, hi - lo)


def auto_inputs(project) -> dict | None:
    """Ce qu'``analyze`` doit savoir, lu sur le fil de l'interface (copies) :
    angles, durée, son principal (piste A1) et médias. None : pas multicam."""

    from cuvio.core.models.timeline import AUDIO_TRACK_FIRST

    timeline = project.timeline
    angles = [dict(a) for a in (timeline.multicam or {}).get("angles") or []]
    if not any(a.get("video", True) for a in angles):
        return None
    end_us = max(angle_span(a)[1] for a in angles)
    audio_clips = sorted((c for c in timeline.clips if c.track >= AUDIO_TRACK_FIRST
                          and c.media_id in project.media),
                         key=lambda c: (c.track, c.timeline_start_us))
    main = None
    if audio_clips:
        clip = audio_clips[0]
        main = {"media_id": clip.media_id,
                "offset_s": (clip.timeline_start_us - clip.source_in_us) / 1e6}
    sources = {a["media_id"]: project.media[a["media_id"]] for a in angles
               if a.get("media_id") in project.media}
    if main is not None:
        sources[main["media_id"]] = project.media[main["media_id"]]
    key = (tuple((a.get("media_id"), int(a.get("start_us", 0))) for a in angles),
           main["media_id"] if main else None, round(main["offset_s"], 3) if main else 0)
    preferred = int((timeline.multicam or {}).get("preferred", 0) or 0)
    return {"angles": angles, "end_s": end_us / 1e6, "main_audio": main, "sources": sources,
            "key": key, "preferred": preferred}


def analyze(angles: list[dict], end_s: float, *, main_audio: dict | None,
            sources: dict[str, object], ffmpeg: str,
            progress: Callable[[int, str], None] | None = None,
            cancel: Callable[[], bool] | None = None,
            decode: Callable[[object, int], np.ndarray] | None = None,
            rush_analyzer: Callable[[object], object] | None = None,
            workers: int | None = None, voice_embedder=None, laugh_model=None,
            people_analyzer: Callable[[object], object] | None = None) -> AutoAnalysis:
    """``angles`` : copie de ``Timeline.multicam['angles']`` ; ``main_audio`` :
    {media_id, offset_s} (le son principal posé sur la séquence : temps séquence =
    temps média + offset) ; ``sources`` : media_id → MediaAsset. ``decode`` et
    ``rush_analyzer`` remplacent FFmpeg dans les tests.

    V0.19.3 : les caméras sont écoutées et regardées en parallèle (8 caméras :
    plusieurs FFmpeg à la fois), et on garde, pour chaque caméra, ce qu'il y a à
    voir à chaque instant (mouvement, visages, passages utilisables)."""

    import threading
    from concurrent.futures import ThreadPoolExecutor

    from cuvio.services.multicam import decode_audio

    lock = threading.Lock()
    state = {"done": 0, "total": 1}

    def say(percent: int, text: str) -> None:
        if progress is not None:
            progress(percent, text)

    def step(text: str) -> None:
        with lock:
            state["done"] += 1
            percent = 15 + int(83 * state["done"] / max(1, state["total"]))
        say(min(98, percent), text)

    def stopped() -> bool:
        return cancel is not None and cancel()

    def load(media, rate: int) -> np.ndarray:
        if decode is not None:
            return decode(media, rate)
        if not getattr(media, "has_audio", False):
            return np.zeros(0, np.float32)
        return decode_audio(ffmpeg, media.source_path, rate)

    length = max(1, int(math.ceil(end_s * LEVEL_RATE)))
    result = AutoAnalysis(end_s=end_s, angles=[dict(a) for a in angles])
    # 1. le son principal : musique (temps, mesures, énergie) et pauses
    if main_audio and main_audio.get("media_id") in sources:
        media = sources[main_audio["media_id"]]
        say(3, f"J'écoute le son principal ({getattr(media, 'filename', '')})…")
        samples = load(media, MUSIC_RATE)
        offset = float(main_audio.get("offset_s", 0.0))
        if samples.size > MUSIC_RATE * 2:
            main_levels = place_on_sequence(levels_db(samples, MUSIC_RATE), offset, length)
            result.speech, result.pause_ratio = speech_activity(main_levels)
            result.window = sound_window(main_levels, end_s)
            if not stopped():
                say(10, "Je cherche les temps et les mesures…")
                _music(result, samples, offset)
            virtual = any(a.get("virtual") for a in angles)
            if not stopped() and (virtual or result.detected_mode == "parole"):
                _voices(result, load(media, 16_000), offset, length, say,
                        embedder=voice_embedder, laugh_model=laugh_model, cancel=cancel)
    usable_all = [i for i, a in enumerate(angles) if a.get("video", True)
                  and sources.get(a.get("media_id")) is not None]
    # V0.19.6 : faux multicam : plusieurs angles = la même prise ; on l'écoute
    # et on la regarde une seule fois
    primary: dict[str, int] = {}
    for i in usable_all:
        primary.setdefault(angles[i]["media_id"], i)
    usable = sorted(primary.values())
    state["total"] = 2 * max(1, len(usable))

    def listen(index: int) -> None:
        if stopped():
            return
        angle = angles[index]
        samples = load(sources[angle["media_id"]], LEVEL_DECODE_RATE)
        if samples.size >= LEVEL_DECODE_RATE:
            values = place_on_sequence(levels_db(samples, LEVEL_DECODE_RATE),
                                       int(angle.get("start_us", 0)) / 1e6, length)
            with lock:
                result.levels[index] = values
        step(f"J'ai écouté {angle.get('name', '')}…")

    def look(index: int) -> None:
        if stopped():
            return
        angle = angles[index]
        media = sources[angle["media_id"]]
        try:
            if rush_analyzer is not None:
                rush = rush_analyzer(media)
            else:
                from cuvio.services.music_edit import analyze_rush

                rush = analyze_rush(media, ffmpeg=ffmpeg, cancel=cancel)
        except Exception:  # noqa: BLE001 - l'image est un plus, pas une condition
            rush = None
        if rush is not None and getattr(rush, "interest", None):
            faces = [v for v in (rush.faces or []) if v > 0]
            motion = list(getattr(rush, "motion", None) or [])
            curves = view_curves(rush, int(angle.get("start_us", 0)) / 1e6, end_s)
            with lock:
                result.quality[index] = (float(rush.fps), list(rush.interest),
                                         list(rush.segments))
                result.faces[index] = float(np.mean(faces)) if faces else 0.0
                result.motion[index] = float(np.mean(motion)) if motion else 0.0
                result.curves[index] = curves
        step(f"J'ai regardé {angle.get('name', '')}…")

    if workers is None:
        try:
            from cuvio.services.music_edit import analysis_workers

            workers = analysis_workers()
        except Exception:  # noqa: BLE001
            workers = 2
    say(15, f"J'écoute et je regarde {len(usable)} caméra(s)…")
    with ThreadPoolExecutor(max_workers=max(1, int(workers))) as pool:
        list(pool.map(listen, usable))
        list(pool.map(look, usable))
    # base de taille : l'angle le moins agrandi de la même prise (le plan large)
    smallest: dict[str, float] = {}
    for i in usable_all:
        media_id = angles[i]["media_id"]
        smallest[media_id] = min(smallest.get(media_id, 1e9),
                                 float(angles[i].get("scale_percent", 100.0)))
    raw_faces = dict(result.faces)
    raw_curves = dict(result.curves)
    for i in usable_all:
        p = primary[angles[i]["media_id"]]
        ratio = float(angles[i].get("scale_percent", 100.0)) / max(
            1.0, smallest[angles[i]["media_id"]])
        if not angles[i].get("virtual"):
            ratio = 1.0
        if i == p and abs(ratio - 1.0) < 1e-6:
            continue
        for store in (result.levels, result.quality, result.motion):
            if p in store:
                store[i] = store[p]
        if p in raw_faces:
            result.faces[i] = raw_faces[p] * ratio
        if p in raw_curves:
            base = raw_curves[p]
            result.curves[i] = {"act": base["act"], "good": base["good"],
                                "face": base["face"] * ratio}
    if any(a.get("virtual") for a in angles) and not stopped():
        _people(result, angles, sources, ffmpeg, length, people_analyzer, cancel, say)
    say(100, "Analyse terminée.")
    return result


def _voices(result: AutoAnalysis, samples: np.ndarray, offset: float, length: int, say,
            *, embedder=None, laugh_model=None, cancel=None) -> None:
    """V0.19.6 : qui parle d'après les empreintes de voix (CAM++) et les rires
    (YAMNet) du son principal, posés sur la séquence."""

    from cuvio.services.voice_turns import detect_laughs, voice_turns

    if samples.size < 16_000 * 2:
        return
    say(11, "J'écoute les voix (qui parle)…")
    own = int(math.ceil(samples.size / 16_000 * LEVEL_RATE))
    try:
        voices, count = voice_turns(samples, length=own, embedder=embedder, cancel=cancel)
    except Exception:  # noqa: BLE001 - modèle absent ou annulé : micros des caméras
        voices, count = np.full(own, -1, np.int32), 0
    placed = np.full(length, -1, np.int32)
    shift = int(round(offset * LEVEL_RATE))
    for t in range(max(0, -shift), min(own, length - shift)):
        placed[t + shift] = voices[t]
    result.voices = placed
    result.voice_count = int(count)
    say(13, "J'écoute les rires…")
    laughs = detect_laughs(samples, model=laugh_model, cancel=cancel)
    result.laughs = [(a + offset, b + offset) for a, b in laughs
                     if 0.0 <= a + offset < result.end_s]


def _people(result: AutoAnalysis, angles: list[dict], sources: dict, ffmpeg: str,
            length: int, people_analyzer, cancel, say) -> None:
    """V0.19.6 : faux multicam : mouvement de bouche de chaque personne (pour
    savoir quelle voix est celle de qui)."""

    from cuvio.services import virtual_multicam

    media_id = next((a["media_id"] for a in angles if a.get("virtual")), None)
    media = sources.get(media_id)
    if media is None:
        return
    people = virtual_multicam.cached_people(media_id)
    if people is None:
        say(97, "Je regarde qui bouge les lèvres…")
        try:
            if people_analyzer is not None:
                people = people_analyzer(media)
            else:
                people = virtual_multicam.analyze_people(media, ffmpeg=ffmpeg, cancel=cancel)
        except Exception:  # noqa: BLE001
            people = None
        if people is not None:
            virtual_multicam.remember_people(media_id, people)
    if people is not None:
        result.mouths = people.mouth_at(LEVEL_RATE, length)


VIEW_RATE = 4                    # ce qu'il y a à voir : valeurs par seconde


def view_curves(rush, start_s: float, end_s: float) -> dict:
    """Courbes d'une caméra posées sur la séquence (``VIEW_RATE`` par seconde) :
    mouvement dans l'image, visages, passage utilisable (hors flou, noir, bougé,
    début et fin de prise)."""

    length = max(1, int(math.ceil(end_s * VIEW_RATE)))
    fps = float(getattr(rush, "fps", 4.0) or 4.0)

    def place(values, fill=np.nan) -> np.ndarray:
        out = np.full(length, fill, np.float32)
        data = np.asarray(values or [], np.float32)
        if data.size == 0:
            return out
        times = start_s + np.arange(data.size) / fps
        index = np.round(times * VIEW_RATE).astype(np.int64)
        keep = (index >= 0) & (index < length)
        out[index[keep]] = data[keep]
        # trous (fps différent) : on prolonge la valeur précédente
        filled = out.copy()
        last = np.nan
        lo = max(0, int(round(start_s * VIEW_RATE)))
        hi = min(length, int(round((start_s + data.size / fps) * VIEW_RATE)))
        for k in range(lo, hi):
            if np.isnan(filled[k]):
                filled[k] = last
            else:
                last = filled[k]
        return filled

    act = place(getattr(rush, "motion", None))
    face = place(getattr(rush, "faces", None))
    if np.all(np.isnan(face)):
        face = np.where(np.isnan(act), np.nan, 0.0).astype(np.float32)
    good = np.zeros(length, bool)
    for a, b in getattr(rush, "segments", None) or []:
        lo = max(0, int(math.ceil((start_s + a) * VIEW_RATE)))
        hi = min(length, int(math.floor((start_s + b) * VIEW_RATE)))
        good[lo:hi] = True
    return {"act": act, "face": face, "good": good}


def _music(result: AutoAnalysis, samples: np.ndarray, offset: float) -> None:
    from cuvio.services.music_edit import music_from_samples, music_sections

    try:
        music = music_from_samples(samples)
    except Exception:  # noqa: BLE001
        return
    if len(music.beats) < 8:
        return
    result.bpm = float(music.bpm)
    result.beats = [b + offset for b in music.beats]
    result.downbeats = [music.is_downbeat(i) for i in range(len(music.beats))]
    result.energy = list(music.energy)
    result.sections = [start + offset for start, _name in music_sections(music)[1:]]


# -- plan ------------------------------------------------------------------------------------


@dataclass
class AutoPlan:
    segments: list[tuple[int, int, int]]          # (début µs, fin µs, angle)
    mode: str
    rhythm: str
    notes: list[str] = field(default_factory=list)
    roles: dict = field(default_factory=dict)     # V0.19.2 : principale / large / coupe
    window: tuple[float, float] | None = None     # V0.19.4 : partie gardée (secondes), sinon tout

    def summary(self) -> str:
        count = len(self.segments)
        if not count:
            return "Aucun plan."
        total = (self.segments[-1][1] - self.segments[0][0]) / 1e6
        used = sorted({s[2] for s in self.segments})
        return (f"{count} plans, {total / count:.1f} s en moyenne, {len(used)} angle(s) utilisés "
                f"— {MODE_LABELS.get(self.mode, self.mode).split(' (')[0].lower()}, "
                f"{RHYTHM_LABELS.get(self.rhythm, self.rhythm).split(' (')[0].lower()}")

    def usage(self, angles: list[dict]) -> list[dict]:
        out = []
        for index, angle in enumerate(angles):
            seconds = sum(b - a for a, b, i in self.segments if i == index) / 1e6
            if seconds > 0:
                out.append({"angle": index + 1, "media": angle.get("name"),
                            "plans": sum(1 for *_ab, i in self.segments if i == index),
                            "secondes": round(seconds, 1)})
        return out


def _speakers(analysis: AutoAnalysis, usable: list[int]) -> np.ndarray:
    """Par 1/10 s : l'angle dont le micro entend le plus la parole (−1 sinon)."""

    length = max(1, int(math.ceil(analysis.end_s * LEVEL_RATE)))
    talkers = [i for i in usable if i in analysis.levels]
    if len(talkers) < 2:
        return np.full(length, -1, np.int32)
    active = analysis.speech if analysis.speech is not None and analysis.speech.size == length \
        else np.ones(length, bool)
    raw = np.full((len(talkers), length), np.nan, np.float32)
    for row, index in enumerate(talkers):
        values = analysis.levels[index][:length]
        raw[row, : values.size] = values
    # Chaque caméra a son propre gain : on compare chacune à la moyenne des autres,
    # recentrée au milieu de ses écarts habituels (celui qui parle le plus longtemps
    # ne doit pas devenir le « niveau normal »).
    with np.errstate(all="ignore"):
        mean = np.nanmean(raw, axis=0)
    rel = np.full_like(raw, np.nan)
    for row in range(len(talkers)):
        diff = raw[row] - mean
        mask = active[:length] & ~np.isnan(diff)
        if mask.sum() < 10:
            continue
        low, high = np.percentile(diff[mask], [15, 85])
        rel[row] = diff - (low + high) / 2.0
    filled = np.nan_to_num(rel, nan=-99.0)
    order = np.sort(filled, axis=0)
    top = filled.argmax(axis=0)
    margin = order[-1] - order[-2]
    who = np.where((margin >= 2.5) & active[:length] & (order[-1] > -50),
                   np.asarray(talkers)[top], -1).astype(np.int32)
    # lissage : l'avis majoritaire sur 1 s
    smooth = who.copy()
    half = LEVEL_RATE // 2
    for t in range(length):
        window = who[max(0, t - half): t + half + 1]
        window = window[window >= 0]
        if window.size >= max(3, half):
            values, counts = np.unique(window, return_counts=True)
            smooth[t] = int(values[np.argmax(counts)])
        elif not active[t]:
            smooth[t] = -1
    return smooth


def _voice_map(analysis: AutoAnalysis, usable: list[int]) -> dict[int, int]:
    """V0.19.6 : voix → angle. Faux multicam : la personne dont la bouche bouge
    quand cette voix parle ; vraies caméras : la caméra dont le micro entend
    cette voix plus fort que les autres (par rapport à son niveau habituel)."""

    voices = analysis.voices
    if voices is None or analysis.voice_count < 2:
        return {}
    out: dict[int, int] = {}
    angles = analysis.angles
    tight = {}
    for i in usable:
        angle = angles[i]
        if angle.get("virtual") and angle.get("shot") == "serre" and int(angle.get("person", -1)) >= 0:
            tight[int(angle["person"])] = i
    if tight and analysis.mouths:
        from cuvio.services.virtual_multicam import match_voices

        for voice, person in match_voices(analysis.mouths, voices).items():
            if person in tight:
                out[voice] = tight[person]
        # une voix qu'aucune bouche visible ne suit : quelqu'un hors champ
        # (l'intervieweur) : le plan large pendant qu'il parle
        wide = next((i for i in usable if angles[i].get("shot") == "large"), None)
        if out and wide is not None:
            for voice in (int(v) for v in np.unique(voices) if v >= 0):
                out.setdefault(voice, wide)
        return out
    talkers = [i for i in usable if i in analysis.levels and not angles[i].get("virtual")]
    if len(talkers) < 2:
        return out
    length = voices.size
    raw = np.full((len(talkers), length), np.nan, np.float32)
    for row, index in enumerate(talkers):
        values = analysis.levels[index][:length]
        raw[row, : values.size] = values
    with np.errstate(all="ignore"):
        mean = np.nanmean(raw, axis=0)
    rel = raw - mean
    labels = sorted(int(v) for v in np.unique(voices) if v >= 0)
    table = np.full((len(labels), len(talkers)), np.nan)
    for a, voice in enumerate(labels):
        mask = voices == voice
        for row in range(len(talkers)):
            known = mask & ~np.isnan(rel[row])
            if known.sum() >= 10:
                table[a, row] = float(np.median(rel[row][known]))
    # chaque caméra a son gain : on la compare à sa moyenne sur toutes les voix
    with np.errstate(all="ignore"):
        table = table - np.nanmean(table, axis=0, keepdims=True)
    used: set[int] = set()
    scores = []
    for a, voice in enumerate(labels):
        values = [(-99.0 if np.isnan(v) else float(v)) for v in table[a]]
        order = np.argsort(values)[::-1]
        if len(order) >= 2 and values[order[0]] - values[order[1]] >= 1.5 and values[order[0]] > 0.5:
            scores.append((values[order[0]] - values[order[1]], voice, talkers[int(order[0])]))
    for _gap, voice, angle in sorted(scores, reverse=True):
        if angle in used:
            continue
        out[voice] = angle
        used.add(angle)
    return out


def _who_speaks(analysis: AutoAnalysis, usable: list[int]) -> tuple[np.ndarray, str]:
    """(angle de la personne qui parle par 1/10 s, −1 sinon ; d'où ça vient)."""

    mapping = _voice_map(analysis, usable)
    if mapping and analysis.voices is not None:
        who = np.asarray([mapping.get(int(v), -1) for v in analysis.voices], np.int32)
        length = max(1, int(math.ceil(analysis.end_s * LEVEL_RATE)))
        if who.size < length:
            who = np.concatenate([who, np.full(length - who.size, -1, np.int32)])
        return who[:length], "voix"
    return _speakers(analysis, usable), "micros"


def _voice_changes(voices: np.ndarray | None, min_hold: int = 8) -> list[float]:
    """Temps (s) où une autre voix prend la parole (stable ≥ 0,8 s)."""

    if voices is None:
        return []
    return [t for t, _v in _turns(voices, min_hold)][1:]


def _turns(who: np.ndarray, min_hold: int = 8) -> list[tuple[float, int]]:
    """Changements de personne qui parle (temps, angle), stables ≥ 0,8 s."""

    turns: list[tuple[float, int]] = []
    current = -1
    t = 0
    while t < who.size:
        value = int(who[t])
        if value >= 0 and value != current:
            run = 1
            while t + run < who.size and who[t + run] in (value, -1) and run < min_hold:
                run += 1
            if run >= min_hold:
                turns.append((t / LEVEL_RATE, value))
                current = value
        t += 1
    return turns


def _pauses(speech: np.ndarray | None) -> list[float]:
    """Milieux des pauses ≥ 0,3 s (bons endroits pour couper sans couper un mot)."""

    if speech is None:
        return []
    out = []
    run = 0
    for t, value in enumerate(list(speech) + [True]):
        if not value:
            run += 1
            continue
        if run >= 3:
            out.append((t - run / 2) / LEVEL_RATE)
        run = 0
    return out


def _turn_soon(turn_times: list[float], time_s: float, within: float = 0.6) -> bool:
    return any(abs(time_s - t) <= within for t in turn_times)


def _quality(analysis: AutoAnalysis, index: int, a: float, b: float) -> tuple[float, float]:
    """(intérêt moyen 0..1, part utilisable 0..1) de l'angle sur [a, b] (séquence)."""

    item = analysis.quality.get(index)
    if not item:
        return 0.5, 1.0
    fps, interest, segments = item
    start = int(analysis.angles[index].get("start_us", 0)) / 1e6
    lo, hi = a - start, b - start
    i0 = max(0, int(lo * fps))
    i1 = min(len(interest), max(i0 + 1, int(math.ceil(hi * fps))))
    mean = float(np.mean(interest[i0:i1])) if i1 > i0 else 0.5
    if not segments:
        return mean, 0.0
    good = sum(max(0.0, min(hi, s1) - max(lo, s0)) for s0, s1 in segments)
    return mean, max(0.0, min(1.0, good / max(1e-6, hi - lo)))


def _wide_angle(analysis: AutoAnalysis, usable: list[int], speakers: set[int]) -> int | None:
    """Le plan large : le plus petit visage, sinon un angle qui n'est celui de personne."""

    with_faces = {i: v for i, v in analysis.faces.items() if i in usable}
    if len(with_faces) >= 2 and max(with_faces.values()) > 0.05:
        return min(with_faces, key=with_faces.get)
    others = [i for i in usable if i not in speakers]
    return others[0] if others and speakers else None


# -- V0.19.2 : une vraie logique de montage (musique) ------------------------------------
#
# Retour de Clément sur la V0.19.1 (concert en dynamique) : « trop de passages sur
# le plan du batteur, un plan fixe qui ne bouge pas beaucoup ; si sur une caméra il
# ne se passe pas grand-chose, je la montre, mais pas tout le temps ; là il fait une
# rotation entre les plans ». Un monteur choisit une caméra principale (celle qui
# vit : cadreur qui suit l'action, visages), un plan large pour situer et pour les
# débuts de partie, et des plans de coupe courts (caméras fixes, détails) pour
# relancer, avant de revenir à la principale.

WIDE_SHARE = 0.16
MIN_SHARE = 0.05


def angle_profiles(analysis: AutoAnalysis, usable: list[int], main: int | None = None
                   ) -> dict[int, dict]:
    """Rôle et part du temps d'écran visée de chaque caméra.

    Pertinence = 55 % mouvement dans l'image (relatif à la caméra qui bouge le
    plus), 30 % visages (relatif), 15 % qualité. Part = 0,05 + pertinence³ (une
    caméra deux fois moins vivante est montrée environ huit fois moins) ; le plan
    large garde au moins 16 %, chaque caméra au moins 5 %."""

    if not usable:
        return {}
    motion = {i: analysis.motion.get(i, 0.0) for i in usable}
    faces = {i: analysis.faces.get(i, 0.0) for i in usable}
    quality = {}
    for i in usable:
        item = analysis.quality.get(i)
        quality[i] = float(np.mean(item[1])) if item and item[1] else 0.5
    top_motion = max(motion.values()) or 1.0
    top_face = max(faces.values()) or 1.0
    known = any(motion.values()) or any(faces.values())
    relevance = {}
    for i in usable:
        if not known:
            relevance[i] = 0.6
            continue
        relevance[i] = (0.55 * motion[i] / top_motion + 0.30 * faces[i] / top_face
                        + 0.15 * quality[i])
    # V0.19.3 : plans larges = les caméras aux petits visages (moins de la moitié du
    # plus gros) ; à 8 caméras il y en a souvent plusieurs (face, côté, fond)
    wides: list[int] = []
    if len(usable) >= 3 and max(faces.values()) > 0.05:
        wides = [i for i in usable if faces[i] < 0.5 * top_face and i != main]
        if len(wides) >= len(usable) - 1:              # presque tout est large : le plus large
            wides = [min(wides, key=lambda i: faces[i])]
    others = [i for i in usable if i not in wides]
    hero = main if main in usable else max(others, key=lambda i: relevance[i])
    weight = {i: 0.05 + relevance[i] ** 3 for i in usable}
    if not known:
        weight = {i: 1.0 for i in usable}
    if main in usable:
        weight[main] = max(weight[main], max(weight.values()) * 1.3)
    total = sum(weight.values())
    share = {i: weight[i] / total for i in usable}
    wide_total = sum(share[i] for i in wides)
    if wides and wide_total < WIDE_SHARE:
        rest = sum(share[i] for i in usable if i not in wides) or 1.0
        for i in usable:
            if i in wides:
                share[i] = WIDE_SHARE * (weight[i] / sum(weight[j] for j in wides))
            else:
                share[i] = share[i] * (1 - WIDE_SHARE) / rest
    for i in usable:
        share[i] = max(MIN_SHARE * (4 / max(4, len(usable))), share[i])
    total = sum(share.values())
    out = {}
    for i in usable:
        role = "principale" if i == hero else ("large" if i in wides else "coupe")
        if known and role == "coupe" and relevance[i] >= 0.8 * relevance[hero]:
            role = "principale"                 # deux caméras aussi vivantes : deux principales
        out[i] = {"role": role, "share": share[i] / total, "relevance": round(relevance[i], 3),
                  "motion": round(motion[i], 4), "faces": round(faces[i], 3)}
    return out


def _roles_summary(angles: list[dict], profiles: dict[int, dict]) -> dict:
    def names(role):
        return [angles[i].get("name", f"Angle {i + 1}") for i, p in profiles.items()
                if p["role"] == role]

    return {"principale": names("principale"), "large": names("large"),
            "coupe": names("coupe"),
            "parts_visees": {angles[i].get("name", f"Angle {i + 1}"): round(p["share"], 2)
                             for i, p in profiles.items()}}


def _look(analysis: AutoAnalysis, index: int, a: float, b: float) -> tuple[float, float, float]:
    """(ce qu'il y a à voir 0..1, taille des visages 0..1, part utilisable 0..1) de
    la caméra ``index`` sur [a, b] (secondes de séquence). À voir = mouvement dans
    l'image (60 %) + visages (40 %), en absolu : une caméra fixe sur un batteur
    immobile a peu à montrer, une caméra qui suit la chanteuse beaucoup."""

    curves = analysis.curves.get(index)
    if not curves:
        mean, good = _quality(analysis, index, a, b)
        return mean, analysis.faces.get(index, 0.0), good
    i0 = max(0, int(a * VIEW_RATE))
    i1 = min(len(curves["act"]), max(i0 + 1, int(math.ceil(b * VIEW_RATE))))
    if i1 <= i0:
        return 0.0, 0.0, 0.0
    # V0.19.5 : sommes cumulées (calculées une fois par caméra) : le montage
    # interroge _look des dizaines de milliers de fois (0,5 s de gel à 8 caméras)
    sums = curves.get("_sums")
    if sums is None:
        sums = curves["_sums"] = _curve_sums(curves)
    act_s, act_n, face_s, face_n, good_s = sums
    known = act_n[i1] - act_n[i0]
    if known <= 0:
        return 0.0, 0.0, 0.0
    act_mean = float(act_s[i1] - act_s[i0]) / known
    count_face = face_n[i1] - face_n[i0]
    face_mean = float(face_s[i1] - face_s[i0]) / count_face if count_face > 0 else 0.0
    return (min(1.0, 0.6 * act_mean + 0.4 * min(1.0, face_mean * 2.0)), face_mean,
            float(good_s[i1] - good_s[i0]) / (i1 - i0))


def _curve_sums(curves: dict) -> tuple:
    def cum(values) -> np.ndarray:
        return np.concatenate(([0.0], np.cumsum(values, dtype=np.float64)))

    act = np.asarray(curves["act"], np.float64)
    face = np.asarray(curves["face"], np.float64)
    act_known = ~np.isnan(act)
    face_known = ~np.isnan(face)
    return (cum(np.where(act_known, act, 0.0)), cum(act_known), cum(np.where(face_known, face, 0.0)),
            cum(face_known), cum(np.asarray(curves["good"], bool)))


def _first_bad(analysis: AutoAnalysis, index: int, a: float, b: float) -> float | None:
    """Premier instant inutilisable (flou, noir, bougé, caméra masquée) dans [a, b]."""

    curves = analysis.curves.get(index)
    if not curves:
        return None
    i0 = max(0, int(math.ceil(a * VIEW_RATE)))
    i1 = min(len(curves["good"]), int(b * VIEW_RATE))
    bad = np.flatnonzero(~curves["good"][i0:i1])
    return (i0 + int(bad[0])) / VIEW_RATE if bad.size else None


def _plan_music(analysis: AutoAnalysis, usable: list[int], rhythm: str, rng: random.Random,
                preferred: int, main: int | None, start_s: float = 0.0,
                stop_s: float | None = None) -> AutoPlan:
    """Musique, V0.19.3 : le choix d'un monteur, instant par instant.

    1. **Quelle caméra ?** Ce qu'il y a à voir maintenant sur chaque caméra
       (mouvement, visages : celle où il se passe quelque chose gagne), son rôle
       (principale, plan large, plan de coupe), son temps d'écran visé (selon sa
       pertinence, pas à parts égales), un changement de grosseur de plan franc
       (pas deux plans qui se ressemblent), le plan large au début d'une partie,
       pas deux plans de coupe d'affilée, pas d'aller-retour entre deux caméras
       quand il y en a d'autres, jamais une caméra floue, noire ou masquée.
    2. **Combien de temps ?** Selon le rythme, l'énergie de la musique et le
       rôle ; on coupe avant que l'image devienne inutilisable.
    3. **Où couper ?** Sur un temps (1er temps de mesure, début de partie), de
       préférence quand il se passe quelque chose ailleurs (couper sur l'action)
       ou que l'image actuelle s'éteint."""

    angles = analysis.angles
    end_s = analysis.end_s if stop_s is None else stop_s
    shortest, longest = RHYTHMS[rhythm]
    profiles = angle_profiles(analysis, usable, main)
    beats = analysis.beats
    strength = []
    for k, beat in enumerate(beats):
        value = 1.0 if (k < len(analysis.downbeats) and analysis.downbeats[k]) else 0.35
        if any(abs(beat - s) < 0.15 for s in analysis.sections):
            value += 0.8
        strength.append(value)
    times = np.asarray(beats)
    used = {i: 0.0 for i in usable}
    segments: list[tuple[float, float, int]] = []
    previous, before_previous = -1, -1
    average = (shortest + longest) / 2
    heroes = [i for i in usable if profiles[i]["role"] == "principale"]
    top_relevance = max((profiles[i]["relevance"] for i in usable), default=1.0) or 1.0
    size = {i: profiles[i]["faces"] for i in usable}
    # une coupe sur deux quitte la caméra principale : pour qu'elle garde sa part
    # du temps d'écran, ses plans sont plus longs et les plans de coupe plus courts
    hero_share = min(0.85, max(0.5, sum(profiles[i]["share"] for i in heroes)))
    length_factor = {"principale": 2.0 * hero_share, "large": 2.0 * (1.0 - hero_share) * 1.15,
                     "coupe": 2.0 * (1.0 - hero_share) * 0.9}
    if len(heroes) >= 2:
        # plusieurs caméras principales : on passe de l'une à l'autre, plus besoin
        # d'allonger leurs plans pour compenser les plans de coupe
        length_factor = {"principale": 1.05, "large": 0.9, "coupe": 0.75}
    t = start_s
    guard = 0
    while end_s - t > 0.05 and guard < 20000:
        guard += 1
        need = min(shortest * 0.6, end_s - t)
        covering = [i for i in usable
                    if covers(angles[i], int(round(t * 1e6)), int(round((t + need) * 1e6)))]
        if not covering:
            starts = [angle_span(angles[i])[0] / 1e6 for i in usable
                      if angle_span(angles[i])[0] / 1e6 > t + 1e-6]
            t = min(starts) if starts else end_s
            previous = -1
            continue
        energy = analysis.energy_at(t)
        section = t < start_s + 0.05 or any(abs(t - s) < 0.3 for s in analysis.sections)
        now = {i: _look(analysis, i, t, min(end_s, t + average)) for i in covering}
        entry = {i: _look(analysis, i, t, min(end_s, t + 0.75))[2] for i in covering}
        best_look = max(v[0] for v in now.values()) or 1e-6
        # on n'entre jamais dans une image inutilisable (flou, noir, mouvement
        # brusque, caméra masquée) quand une autre caméra est utilisable
        clean = [i for i in covering if entry[i] >= 0.8 and i != previous]
        scored = []
        for i in covering:
            if i == previous and len(covering) > 1:
                continue
            if clean and i not in clean:
                continue
            profile = profiles[i]
            role = profile["role"]
            show, face, good = now[i]
            score = rng.uniform(0.0, 0.3)
            score += 1.4 * show / best_look                       # ce qui se passe maintenant
            score += 0.9 * profile["relevance"] / top_relevance   # ce que la caméra vaut
            deficit = (profile["share"] * (t + average) - used[i]) / average
            score += 0.7 * max(-2.0, min(2.0, deficit))           # temps d'écran visé
            if entry[i] < 0.8 or good < 0.6:
                score -= 2.5                                       # on n'entre pas dans un flou
            if previous >= 0 and previous in size:
                gap = abs(size[i] - size[previous])
                score += 0.3 if gap >= 0.15 else (-0.5 if gap < 0.06 else 0.0)
            if role == "large":
                score += (1.4 if section else 0.0) + 0.5 * (1.0 - energy)
            elif role == "principale":
                score += 0.4 * energy
                if previous >= 0 and previous not in heroes:
                    score += 0.6                                   # après un plan de coupe
            else:
                score -= 0.2
                if previous >= 0 and previous not in heroes:
                    score -= 0.8                                   # pas deux plans de coupe
            if i == before_previous and len(covering) > 2:
                score -= 0.35                                      # pas d'aller-retour
            if not segments and i == preferred and main is None and not section:
                score += 0.4
            scored.append((score, i))
        choice = max(scored)[1] if scored else covering[0]
        role = profiles[choice]["role"]
        factor = length_factor[role] * (1.0 + rng.uniform(-0.12, 0.12))
        target = (longest - (longest - shortest) * (energy ** 0.9)) * factor
        angle_end = angle_span(angles[choice])[1] / 1e6
        hard_end = min(end_s, angle_end)
        bad = _first_bad(analysis, choice, t + 0.5, t + longest * factor * 1.2)
        if bad is not None and bad - t >= 0.6:
            hard_end = min(hard_end, bad)
        lo = t + max(0.8, shortest * factor * 0.7)
        hi = min(hard_end, t + longest * factor * 1.15)
        if lo > hi:
            lo = hi
        best, best_score = None, -1e9
        if times.size:
            i0 = int(np.searchsorted(times, lo))
            i1 = int(np.searchsorted(times, hi, side="right"))
            for k in range(i0, i1):
                c = float(times[k])
                score = strength[k] - 0.9 * abs(c - (t + target)) / max(1.0, longest - shortest)
                # couper sur l'action : il se passe quelque chose ailleurs, ou ici ça s'éteint
                here_after = _look(analysis, choice, c, c + 1.5)[0]
                elsewhere = max((_look(analysis, j, c, c + 1.5)[0] for j in usable
                                 if j != choice and covers(angles[j], int(c * 1e6),
                                                           int((c + 0.8) * 1e6))), default=0.0)
                score += 0.8 * max(0.0, min(1.0, (elsewhere - here_after) * 2.0))
                if score > best_score:
                    best, best_score = c, score
        if best is None and times.size:
            # pas de temps dans la fenêtre (image qui devient inutilisable) : le
            # dernier temps avant, s'il laisse un plan d'au moins 0,6 s
            k = int(np.searchsorted(times, hi, side="right")) - 1
            if k >= 0 and times[k] >= t + 0.6:
                best = float(times[k])
        nxt = best if best is not None else min(hard_end, t + target)
        nxt = min(nxt, hard_end)
        if end_s - nxt < shortest * 0.6 and covers(angles[choice], int(round(t * 1e6)),
                                                    int(round(end_s * 1e6))) and                 _first_bad(analysis, choice, nxt, end_s) is None:
            nxt = end_s
        if nxt - t < 0.3:
            nxt = min(end_s, angle_end, t + max(0.3, target))
        if segments and segments[-1][2] == choice and abs(segments[-1][1] - t) < 1e-6:
            segments[-1] = (segments[-1][0], nxt, choice)
        else:
            segments.append((t, nxt, choice))
        used[choice] += nxt - t
        before_previous, previous = previous, choice
        t = nxt
    out = [(int(round(a * 1e6)), int(round(b * 1e6)), i) for a, b, i in segments if b > a]
    roles = _roles_summary(angles, profiles)
    notes = []
    if roles["principale"]:
        notes.append("Caméra principale : " + ", ".join(roles["principale"])
                     + (" ; plan large : " + ", ".join(roles["large"]) if roles["large"] else "")
                     + (" ; plans de coupe (montrés moins souvent) : " + ", ".join(roles["coupe"])
                        if roles["coupe"] else "") + ".")
    return AutoPlan(out, "musique", rhythm, notes, roles)


def plan(analysis: AutoAnalysis, *, rhythm: str = "normal", mode: str = "auto",
         preferred: int = 0, variant: int = 0, main: int | None = None,
         trim: bool = True) -> AutoPlan:
    """Le montage : liste de plans (début, fin, angle) qui recouvrent la séquence."""

    from cuvio.services.multicam_edit import plan_segments

    rhythm = normalize_rhythm(rhythm)
    mode = normalize_mode(mode)
    if mode == "auto":
        mode = analysis.detected_mode
    angles = analysis.angles
    end_s = analysis.end_s
    if RHYTHMS.get(rhythm) is None:
        segs = plan_segments(angles, preferred, int(round(end_s * 1e6)))
        return AutoPlan(segs, mode, rhythm)
    shortest, longest = RHYTHMS[rhythm]
    usable = [i for i, a in enumerate(angles) if a.get("video", True)]
    notes: list[str] = []
    rng = random.Random(1009 * variant + 17)
    start_s = 0.0
    keep_window = analysis.window if trim else None
    if keep_window is not None:
        start_s, end_s = float(keep_window[0]), float(keep_window[1])
    if mode == "musique" and analysis.beats:
        result = _plan_music(analysis, usable, rhythm, rng, preferred, main, start_s, end_s)
        result.window = keep_window
        return result

    # -- points de coupe possibles (temps, force)
    candidates: list[tuple[float, float]] = []
    who = np.zeros(0, np.int32)
    wide: int | None = None
    if mode == "musique" and analysis.beats:
        section_starts = analysis.sections
        for k, beat in enumerate(analysis.beats):
            strength = 1.0 if (k < len(analysis.downbeats) and analysis.downbeats[k]) else 0.35
            if any(abs(beat - s) < 0.15 for s in section_starts):
                strength += 0.8
            candidates.append((beat, strength))
    elif mode == "musique":
        notes.append("Pas de rythme net dans le son : coupes régulières.")
    laughs = analysis.laughs if mode == "parole" else []
    if mode == "parole":
        who, source = _who_speaks(analysis, usable)
        turns = _turns(who)
        for time_s, _angle in turns:
            candidates.append((max(0.0, time_s - 0.1), 1.6))
        candidates += [(t, 0.6) for t in _pauses(analysis.speech)]
        speakers = {a for _t, a in turns}
        wide = _wide_angle(analysis, usable, speakers)
        if turns and source == "voix":
            notes.append(f"Qui parle : reconnu à la voix ({analysis.voice_count} voix).")
        elif not turns and analysis.voice_count >= 2:
            # V0.19.6 : les voix sont reconnues mais pas qui les filme : on coupe
            # au moins quand la voix change
            candidates += [(max(0.0, t - 0.1), 1.4) for t in _voice_changes(analysis.voices)]
            notes.append(f"Je reconnais {analysis.voice_count} voix mais pas quelle caméra "
                         "filme qui : je coupe quand la voix change.")
        elif not turns:
            notes.append("Je n'arrive pas à savoir qui parle d'après les micros des caméras : "
                         "je coupe pendant les pauses.")
        for a_s, b_s in laughs:
            candidates.append((max(0.0, a_s), 1.5))
            candidates.append((b_s, 0.9))
        if laughs:
            notes.append(f"{len(laughs)} rire(s) : plan large ou réaction pendant les rires.")
    # les débuts et fins de caméra sont des coupes obligatoires
    forced = sorted({round(p / 1e6, 4) for i in usable for p in angle_span(angles[i])
                     if start_s + 0.05 < p / 1e6 < end_s - 0.05})
    candidates.sort()
    times = np.asarray([c[0] for c in candidates]) if candidates else np.zeros(0)

    # -- découpage
    cuts = [start_s]
    t = start_s
    cutaway = False          # parole : un plan sur celui qui parle, puis un plan de coupe court
    while end_s - t > shortest * 0.75:
        if mode == "musique":
            energy = analysis.energy_at(t)
            target = longest - (longest - shortest) * (energy ** 0.9)
        elif mode == "parole":
            target = shortest * 1.05 if cutaway else (shortest + longest) / 2 * 1.15
        else:
            target = (shortest + longest) / 2
        target *= 1.0 + rng.uniform(-0.15, 0.15)
        lo, hi = t + shortest, t + longest
        if mode == "parole":
            lo = t + max(1.2, shortest * 0.6)          # on suit celui qui parle
        best, best_score = None, -1e9
        if times.size:
            i0 = int(np.searchsorted(times, lo))
            i1 = int(np.searchsorted(times, hi, side="right"))
            for c_time, strength in candidates[i0:i1]:
                score = strength - 0.9 * abs(c_time - (t + target)) / max(1.0, longest - shortest)
                if score > best_score:
                    best, best_score = c_time, score
        nxt = best if best is not None else t + target
        if mode == "parole":
            cutaway = False if best is not None and best_score > 1.0 and \
                any(abs(nxt - c) < 1e-6 and f >= 1.6 for c, f in candidates) else not cutaway
        nxt = min(nxt, end_s)
        if end_s - nxt < shortest * 0.75:
            nxt = end_s
        cuts.append(nxt)
        t = nxt
    if len(cuts) == 1 or cuts[-1] < end_s:
        cuts.append(end_s)
    # un bout trop court à côté d'une coupe obligatoire (début ou fin d'une
    # caméra) : la coupe libre disparaît
    forced_set = set(forced) | {round(start_s, 4), round(end_s, 4)}
    cuts = sorted(set(round(c, 4) for c in cuts) | forced_set)
    kept = list(cuts)
    for c in cuts:
        if c in forced_set:
            continue
        k = kept.index(c)
        if kept[k] - kept[k - 1] < 0.4 or kept[k + 1] - kept[k] < 0.4:
            kept.pop(k)
    # V0.19.1 : un bout trop court (caméras qui démarrent à 0,7 s d'écart) rejoint
    # son voisin quand une caméra filme les deux
    tiny = max(1.0, shortest * 0.5)
    changed = True
    while changed and len(kept) > 2:
        changed = False
        for k in range(len(kept) - 1):
            a, b = kept[k], kept[k + 1]
            if b - a >= tiny:
                continue
            for lo, hi, drop in ((a, kept[k + 2] if k + 2 < len(kept) else None, k + 1),
                                 (kept[k - 1] if k > 0 else None, b, k)):
                if lo is None or hi is None or drop in (0, len(kept) - 1):
                    continue
                if any(covers(angles[i], int(round(lo * 1e6)), int(round(hi * 1e6)))
                       for i in usable):
                    kept.pop(drop)
                    changed = True
                    break
            if changed:
                break
    cuts = kept

    turn_times = [c for c, f in candidates if f >= 1.6]

    # -- choix des angles
    segments: list[tuple[float, float, int]] = []
    last_used = {i: -1e9 for i in usable}
    previous = -1
    before_previous = -1
    average = max(1.0, (shortest + longest) / 2)
    section_set = analysis.sections if mode == "musique" else []
    for a, b in zip(cuts, cuts[1:]):
        if b - a <= 0.02:
            continue
        options = [i for i in usable
                   if covers(angles[i], int(round(a * 1e6)), int(round(b * 1e6)))]
        if not options:
            continue
        speaking = -1
        quick = False
        if who.size:
            window = who[int(a * LEVEL_RATE): max(int(a * LEVEL_RATE) + 1, int(b * LEVEL_RATE))]
            known = window[window >= 0]
            if known.size:
                values, counts = np.unique(known, return_counts=True)
                speaking = int(values[np.argmax(counts)])
                changes = int(np.sum(known[1:] != known[:-1]))
                quick = changes >= 2 and (b - a) < 2.5 * average
        scored = []
        faces = [analysis.faces.get(i, 0.0) for i in options]
        tightest = max(options, key=lambda i: analysis.faces.get(i, 0.0)) \
            if max(faces, default=0.0) > 0.05 else None
        energy = analysis.energy_at(a) if mode == "musique" else 0.5
        for i in options:
            score = rng.uniform(0.0, 0.7)
            mean, good = _quality(analysis, i, a, b)
            score += 1.2 * mean
            if good < 0.7:
                score -= 3.0 * (0.7 - good) / 0.7 + 1.0
            score += 0.7 * min(1.0, (a - last_used[i]) / (4 * average))
            if i == before_previous:
                score -= 0.25
            face = analysis.faces.get(i, 0.0)
            if mode == "musique" and tightest is not None:
                # fort : plans serrés (visages) ; calme : plans larges
                score += 0.6 * (energy - 0.5) * (1.0 if i == tightest else -0.5)
            if mode == "parole" and speaking < 0 and tightest is not None and i == tightest:
                score += 0.4                       # le plan principal : face à la personne
            if not segments and i == preferred:
                score += 2.0
            if mode == "parole":
                if quick and wide is not None and i == wide:
                    score += 2.5
                elif speaking >= 0 and i == speaking:
                    score += 3.0
                elif speaking >= 0 and wide is not None and i == wide:
                    score += 1.2                   # plan de coupe : le plan large
                elif speaking >= 0 and wide is not None and _turn_soon(turn_times, b):
                    score -= 1.0                   # il va parler : pas sa réaction juste avant
            if laughs:
                laughing = sum(max(0.0, min(b, l1) - max(a, l0)) for l0, l1 in laughs)
                if laughing >= 0.4 * (b - a):
                    # V0.19.6 : on rit : le plan large, sinon la réaction d'un autre
                    if wide is not None and i == wide:
                        score += 3.0
                    elif speaking >= 0 and i != speaking:
                        score += 1.5
            if section_set and any(abs(a - s) < 0.15 for s in section_set) and face:
                score += 0.8 * (1.0 - min(1.0, face * 3))
            if i == previous and len(options) > 1:
                score -= 100.0
            scored.append((score, i))
        choice = max(scored)[1]
        if segments and segments[-1][2] == choice and abs(segments[-1][1] - a) < 1e-6:
            segments[-1] = (segments[-1][0], b, choice)
        else:
            segments.append((a, b, choice))
        before_previous, previous = previous, choice
        last_used[choice] = b
    out = [(int(round(a * 1e6)), int(round(b * 1e6)), i) for a, b, i in segments]
    return AutoPlan(out, mode, rhythm, notes, window=keep_window)


_CACHE: dict = {}


def cached_analysis(key) -> AutoAnalysis | None:
    return _CACHE.get(key)


def remember_analysis(key, analysis: AutoAnalysis) -> None:
    if len(_CACHE) > 6:
        _CACHE.pop(next(iter(_CACHE)))
    _CACHE[key] = analysis


def run_analysis(inputs: dict, *, ffmpeg: str, progress=None, cancel=None, decode=None,
                 rush_analyzer=None, **hooks) -> AutoAnalysis:
    """``analyze`` avec mémoire : un autre rythme ou une autre version est immédiat."""

    found = cached_analysis(inputs["key"]) if decode is None else None
    if found is not None:
        return found
    result = analyze(inputs["angles"], inputs["end_s"], main_audio=inputs["main_audio"],
                     sources=inputs["sources"], ffmpeg=ffmpeg, progress=progress,
                     cancel=cancel, decode=decode, rush_analyzer=rush_analyzer, **hooks)
    if not (cancel is not None and cancel()) and decode is None:
        remember_analysis(inputs["key"], result)
    return result


__all__ = ["AutoAnalysis", "AutoPlan", "RHYTHMS", "auto_inputs", "run_analysis", "RHYTHM_LABELS", "MODE_LABELS", "analyze",
           "plan", "normalize_rhythm", "normalize_mode", "levels_db", "speech_activity"]
