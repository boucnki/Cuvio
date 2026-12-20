"""V1.12.0 : copier le style d'une vidéo.

Clément : « Tu glisses une vidéo de référence, et Cuvio en extrait le rythme
(durée moyenne des plans, fréquence des transitions, style de sous-titres). Il
l'applique ensuite à tes rushs. »

1. :func:`analyze_reference` regarde la vidéo de référence en tout petit
   (8 images/s, 112 px de large, 3 premières minutes) et l'écoute :

   - **coupes** (saut brusque de l'image), **fondus au noir**, **flashs blancs**,
     **fondus enchaînés** (l'image du milieu est le mélange des deux plans) ;
   - **jump cuts** : coupe entre deux images de la même scène (même lumière, même
     décor) — le style « face caméra » des youtubeurs ;
   - **rythme** : longueur de chaque plan, et comment elle évolue du début à la
     fin (beaucoup de vidéos coupent plus vite dans les premières secondes) ;
   - **pauses** entre les phrases (montage serré ou posé), **fond sonore**
     continu (musique sous la voix) ;
   - **sous-titres incrustés** : une bande de texte qui change souvent, à la
     même hauteur — position, taille, couleur, mot à mot ou par phrases ;
   - **couleurs** (luminosité, saturation, chaleur), mesurées comme
     l'harmonisation des couleurs.

2. :func:`plan_style` traduit ce profil pour le montage ouvert (calcul pur) :
   pauses à raccourcir, plans à recouper avec un faux changement de plan
   (zoom alterné) pour retrouver la longueur des plans de la référence,
   transitions dans la même proportion, sous-titres réglés pareil.

Le montage stylé est une NOUVELLE séquence : l'original reste intact.
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

import numpy as np

FPS = 8
WIDTH = 112
MAX_SECONDS = 180.0
AUDIO_RATE = 16000
LEVEL_RATE = 10

TRANSITION_KINDS = {"fondu_noir": "fade_black", "fondu_enchaine": "crossfade",
                    "flash_blanc": "fade_white"}
TRANSITION_NAMES = {"coupe": "coupe franche", "fondu_noir": "fondu au noir",
                    "fondu_enchaine": "fondu enchaîné", "flash_blanc": "flash blanc"}

Progress = Callable[[float, str], None]
COLOUR_NAMES = {"#ffffff": "blanc", "#ffd400": "jaune", "#3ddc84": "vert", "#ff4d4d": "rouge"}


class StyleError(RuntimeError):
    pass


@dataclass
class CaptionStyle:
    position_y_percent: float
    height_percent: float          # hauteur d'une ligne, en % de l'image
    changes_per_s: float
    word_by_word: bool
    color: str = "#ffffff"
    coverage: float = 0.0          # part des images où il y a du texte

    @property
    def words_per_caption(self) -> int:
        if self.changes_per_s >= 2.2:
            return 1
        if self.changes_per_s >= 1.4:
            return 3
        if self.changes_per_s >= 0.8:
            return 5
        return 0


@dataclass
class StyleProfile:
    name: str
    duration_s: float
    width: int
    height: int
    shots: list[float] = field(default_factory=list)            # longueurs (s), dans l'ordre
    boundaries: list[tuple[float, str]] = field(default_factory=list)   # (temps, type)
    jump_cut_share: float = 0.0
    transition_s: float = 0.5
    pauses: list[float] = field(default_factory=list)
    voice_share: float = 0.0
    sound_bed: bool = False
    look: dict | None = None                                   # luma, saturation, warmth
    captions: CaptionStyle | None = None
    analysed_s: float = 0.0

    # -- lecture -----------------------------------------------------------------------

    @property
    def median_shot(self) -> float:
        return float(np.median(self.shots)) if self.shots else self.analysed_s

    @property
    def cuts_per_minute(self) -> float:
        return 60.0 * len(self.boundaries) / max(1.0, self.analysed_s)

    def transition_shares(self) -> dict[str, float]:
        if not self.boundaries:
            return {}
        out: dict[str, float] = {}
        for _t, kind in self.boundaries:
            out[kind] = out.get(kind, 0) + 1
        return {k: v / len(self.boundaries) for k, v in out.items()}

    @property
    def pause_target(self) -> float | None:
        """Pause gardée entre deux phrases (s), ou None si la référence n'est pas
        assez parlée pour le dire."""

        if self.voice_share < 0.3 or len(self.pauses) < 3:
            return None
        return float(max(0.15, min(1.2, np.percentile(self.pauses, 75))))

    @property
    def format_key(self) -> str:
        ratio = self.width / max(1, self.height)
        if ratio < 0.7:
            return "9:16"
        if ratio < 0.9:
            return "4:5"
        if ratio < 1.15:
            return "1:1"
        return "16:9"

    def shot_target(self, fraction: float) -> float:
        """Longueur de plan visée à cet endroit (0 = début, 1 = fin) : la
        médiane des plans de la référence autour du même endroit."""

        if not self.shots:
            return max(2.0, self.analysed_s)
        starts = np.cumsum([0.0] + self.shots[:-1]) / max(1e-6, self.analysed_s)
        lengths = np.array(self.shots)
        near = np.abs(starts - max(0.0, min(1.0, fraction))) <= 0.15
        if near.sum() < 3:
            order = np.argsort(np.abs(starts - fraction))[:5]
            near = np.zeros(lengths.size, bool)
            near[order] = True
        return float(max(0.6, np.median(lengths[near])))

    def summary(self) -> list[str]:
        lines = [f"Plans de {self.median_shot:.1f} s en moyenne "
                 f"({self.cuts_per_minute:.0f} changements de plan par minute)."]
        if len(self.shots) >= 6:
            first = self.shot_target(0.0)
            later = self.shot_target(0.6)
            if first < later * 0.7:
                lines.append(f"Début plus nerveux : plans de {first:.1f} s au début, "
                             f"{later:.1f} s ensuite.")
        shares = self.transition_shares()
        others = {k: v for k, v in shares.items() if k != "coupe" and v >= 0.04}
        if others:
            lines.append("Transitions : " + ", ".join(
                f"{TRANSITION_NAMES[k]} {round(100 * v)} %" for k, v in
                sorted(others.items(), key=lambda kv: -kv[1])) + ", le reste en coupes franches.")
        else:
            lines.append("Que des coupes franches.")
        if self.jump_cut_share >= 0.3:
            lines.append(f"Jump cuts : {round(100 * self.jump_cut_share)} % des coupes "
                         "restent sur la même scène (style face caméra).")
        target = self.pause_target
        if target is not None:
            lines.append(f"Pauses entre les phrases : {target:.2f} s au plus"
                         + (" (montage très serré)." if target < 0.35 else "."))
        if self.sound_bed:
            lines.append("Fond sonore continu (musique sous la voix).")
        if self.captions is not None:
            c = self.captions
            where = "en haut" if c.position_y_percent < 38 else (
                "au milieu" if c.position_y_percent < 62 else "en bas")
            how = "mot par mot" if c.words_per_caption == 1 else (
                f"{c.words_per_caption} mots à la fois" if c.words_per_caption else "par phrases")
            colour = COLOUR_NAMES.get(c.color, c.color)
            lines.append(f"Sous-titres incrustés {where}, {how}, en {colour}.")
        if self.look:
            lines.append(_look_words(self.look))
        return lines

    def to_dict(self) -> dict:
        data = asdict(self)
        data["boundaries"] = [list(b) for b in self.boundaries]
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "StyleProfile":
        data = dict(data)
        captions = data.pop("captions", None)
        data["boundaries"] = [(float(t), str(k)) for t, k in data.get("boundaries", [])]
        known = {f for f in cls.__dataclass_fields__}
        profile = cls(**{k: v for k, v in data.items() if k in known})
        if captions:
            profile.captions = CaptionStyle(**captions)
        return profile


def _look_words(look: dict) -> str:
    luma, sat, warm = look.get("luma", 110), look.get("saturation", 30), look.get("warmth", 0)
    parts = ["lumineuse" if luma > 125 else ("sombre" if luma < 85 else "lumière normale")]
    parts.append("très saturée" if sat > 42 else ("désaturée" if sat < 18 else "couleurs naturelles"))
    if warm > 8:
        parts.append("chaude")
    elif warm < -8:
        parts.append("froide")
    return "Image " + ", ".join(parts) + "."


# -- lecture de la vidéo de référence ---------------------------------------------------------


def probe(ffmpeg: str, path: str) -> tuple[float, int, int]:
    """(durée s, largeur, hauteur affichées) d'après ``ffmpeg -i``."""

    try:
        done = subprocess.run([ffmpeg, "-hide_banner", "-i", path], capture_output=True,
                              text=True, errors="replace", timeout=30,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as exc:
        raise StyleError(f"Vidéo illisible : {exc}") from exc
    text = done.stderr
    duration = 0.0
    match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
    if match:
        h, m, s = match.groups()
        duration = int(h) * 3600 + int(m) * 60 + float(s)
    video = re.search(r"Stream #[^\n]*Video:[^\n]*?(\d{2,5})x(\d{2,5})", text)
    if not video:
        raise StyleError("Ce fichier n'a pas d'image.")
    width, height = int(video.group(1)), int(video.group(2))
    rotation = re.search(r"rotation of (-?\d+(?:\.\d+)?)", text)
    if rotation and abs(abs(float(rotation.group(1))) - 90) < 1:
        width, height = height, width
    return duration, width, height


def decode_frames(ffmpeg: str, path: str, seconds: float, width: int, height: int) -> np.ndarray:
    """Images RGB (N, h, w, 3) à ``FPS`` images/s."""

    h = max(8, int(round(WIDTH * height / max(1, width) / 2)) * 2)
    command = [ffmpeg, "-v", "error", "-nostdin", "-t", f"{seconds:.2f}", "-i", path, "-an",
               "-vf", f"fps={FPS},scale={WIDTH}:{h}:flags=area,format=rgb24",
               "-f", "rawvideo", "-"]
    try:
        done = subprocess.run(command, capture_output=True, timeout=600,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as exc:
        raise StyleError(f"Images non lues : {exc}") from exc
    size = WIDTH * h * 3
    data = np.frombuffer(done.stdout[: len(done.stdout) // size * size], np.uint8)
    if data.size < size * 4:
        raise StyleError("La vidéo est trop courte ou illisible.")
    return data.reshape(-1, h, WIDTH, 3)


def decode_audio(ffmpeg: str, path: str, seconds: float) -> np.ndarray:
    command = [ffmpeg, "-v", "error", "-nostdin", "-t", f"{seconds:.2f}", "-i", path, "-vn",
               "-ac", "1", "-ar", str(AUDIO_RATE), "-f", "s16le", "-"]
    try:
        done = subprocess.run(command, capture_output=True, timeout=300,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return np.zeros(0, np.float32)
    raw = done.stdout[: len(done.stdout) // 2 * 2]
    return np.frombuffer(raw, np.int16).astype(np.float32) / 32768.0


def levels_db(samples: np.ndarray, rate: int = AUDIO_RATE) -> np.ndarray:
    hop = max(1, rate // LEVEL_RATE)
    count = samples.size // hop
    if count == 0:
        return np.zeros(0, np.float32)
    frames = samples[: count * hop].reshape(count, hop).astype(np.float64)
    return (20 * np.log10(np.sqrt(np.mean(frames * frames, axis=1)) + 1e-9)).astype(np.float32)


# -- coupes et transitions ---------------------------------------------------------------------


def _gray(frames: np.ndarray) -> np.ndarray:
    return (frames[..., 0] * 0.299 + frames[..., 1] * 0.587 + frames[..., 2] * 0.114) \
        .astype(np.float32)


def _hist(gray: np.ndarray, bins: int = 16) -> np.ndarray:
    hist = np.stack([np.histogram(f, bins=bins, range=(0, 256))[0] for f in gray])
    return hist / np.maximum(1, hist.sum(axis=1, keepdims=True))


def find_boundaries(gray: np.ndarray) -> tuple[list[tuple[float, str]], float, float]:
    """(temps, type) des changements de plan, part des jump cuts, durée moyenne
    des transitions (s). ``gray`` : (N, h, w) à ``FPS`` images/s."""

    count = gray.shape[0]
    if count < 3:
        return [], 0.0, 0.5
    diff = np.abs(np.diff(gray, axis=0)).mean(axis=(1, 2)) / 255.0     # diff[i] : i → i+1
    hist = _hist(gray)
    hdist = 0.5 * np.abs(np.diff(hist, axis=0)).sum(axis=1)
    pixels = gray.reshape(count, -1)
    found: list[tuple[int, str, int]] = []      # (indice de l'image d'arrivée, type, longueur)
    jumps = 0

    # fondus au noir / flashs blancs : suites d'images unies
    # (presque) toute l'image noire / blanche : un titre ou un sous-titre peut rester dessus
    means = pixels.mean(axis=1)
    usual = float(np.median(means))
    dark = ((pixels < 28).mean(axis=1) > 0.88) & (means < max(6.0, min(18.0, 0.45 * usual)))
    bright = ((pixels > 225).mean(axis=1) > 0.85) & (means > max(200.0, usual + 40.0))
    for mask, kind in ((dark, "fondu_noir"), (bright, "flash_blanc")):
        index = 0
        while index < count:
            if not mask[index]:
                index += 1
                continue
            end = index
            while end < count and mask[end]:
                end += 1
            if index > 0 and end < count and (kind == "fondu_noir" or end - index <= 4):
                found.append(((index + end) // 2, kind, end - index))
            index = end
    plain = dark | bright

    # coupes franches
    for i in range(diff.size):
        if plain[i] or plain[i + 1]:
            continue
        lo, hi = max(0, i - 4), min(diff.size, i + 5)
        around = np.concatenate([diff[lo:i], diff[i + 1:hi]])
        base = float(np.median(around)) if around.size else 0.0
        big = diff[i] > max(0.07, 3.2 * base) and (hdist[i] > 0.18 or diff[i] > 0.16)
        if not big:
            continue
        # flash : l'image d'après ressemble à celle d'avant → pas une coupe
        if i + 2 < count and np.abs(gray[i + 2] - gray[i]).mean() / 255.0 < diff[i] * 0.35:
            continue
        found.append((i + 1, "coupe", 0))
        if hdist[i] < 0.2 and diff[i] < 0.2:
            jumps += 1

    # fondus enchaînés : passage progressif où l'image du milieu est le mélange
    for span in (4, 6):
        for i in range(0, count - span):
            j = i + span
            steps = diff[i:j]
            if steps.max() > 0.07 or plain[i:j + 1].any():
                continue
            whole = float(np.abs(gray[j] - gray[i]).mean()) / 255.0
            if whole < 0.12 or 0.5 * np.abs(hist[j] - hist[i]).sum() < 0.2:
                continue
            mid = (i + j) // 2
            blend = float(np.abs(gray[mid] - (gray[i] + gray[j]) / 2).mean()) / 255.0
            if blend < 0.35 * whole and steps.min() > 0.008:
                found.append((mid, "fondu_enchaine", span))
    # tri, et un seul changement par ~0,6 s (le plus « fort » des types)
    priority = {"fondu_noir": 3, "flash_blanc": 2, "fondu_enchaine": 1, "coupe": 0}
    found.sort()
    merged: list[tuple[int, str, int]] = []
    gap = int(FPS * 0.6)
    for item in found:
        if merged and item[0] - merged[-1][0] <= gap:
            if priority[item[1]] > priority[merged[-1][1]]:
                merged[-1] = item
            continue
        merged.append(item)
    soft = [length for _i, kind, length in merged if kind != "coupe" and length]
    cuts = sum(1 for _i, kind, _l in merged if kind == "coupe")
    duration = float(np.median(soft)) / FPS if soft else 0.5
    return ([(index / FPS, kind) for index, kind, _l in merged],
            jumps / cuts if cuts else 0.0,
            max(0.2, min(1.5, duration)))


def shots_from(boundaries: list[tuple[float, str]], total_s: float) -> list[float]:
    points = [0.0] + [t for t, _k in boundaries if 0.05 < t < total_s - 0.05] + [total_s]
    return [round(b - a, 3) for a, b in zip(points, points[1:]) if b - a > 0.05]


# -- son -----------------------------------------------------------------------------------------


def pauses_from(levels: np.ndarray) -> tuple[list[float], float, bool]:
    """(pauses entre deux passages sonores, part du temps où ça parle, fond
    continu ?)."""

    if levels.size < LEVEL_RATE * 3:
        return [], 0.0, False
    loud = float(np.percentile(levels, 90))
    floor = float(np.percentile(levels, 10))
    bed = floor > -50.0 and loud - floor < 22.0
    threshold = max(loud - 24.0, floor + 6.0) if bed else max(-55.0, loud - 24.0)
    quiet = levels < threshold
    voice_share = float(1.0 - quiet.mean())
    pauses = []
    run = 0
    started = False
    for value in quiet.tolist():
        if value:
            run += 1
            continue
        if started and run >= 2:
            pauses.append(run / LEVEL_RATE)
        started = True
        run = 0
    return pauses, voice_share, bed


# -- sous-titres incrustés ----------------------------------------------------------------------


def find_captions(frames: np.ndarray, boundaries: list[tuple[float, str]]) -> CaptionStyle | None:
    """Une bande de texte (beaucoup de petits contours nets), toujours à la même
    hauteur, qui change souvent sans que le plan change."""

    gray = _gray(frames)
    count, height, width = gray.shape
    if count < FPS * 3:
        return None
    edges = np.abs(np.diff(gray, axis=2)) > 60.0                  # contours verticaux nets
    centre = edges[:, :, width // 8: width - width // 8]
    density = centre.mean(axis=2)                                  # (N, h)
    rows = []
    for k in range(count):
        line = density[k]
        strong = line > max(0.10, float(np.percentile(line, 92)))
        best = None
        y = 0
        while y < height:
            if not strong[y]:
                y += 1
                continue
            end = y
            while end < height and (strong[end] or (end + 1 < height and strong[end + 1])):
                end += 1
            band = (y, end)
            size = end - y
            if 0.025 * height <= size <= 0.25 * height:
                weight = float(line[y:end].sum())
                if best is None or weight > best[2]:
                    best = (y, end, weight)
            y = end + 1
        rows.append(best)
    present = [r for r in rows if r is not None]
    if len(present) < 0.35 * count:
        return None
    centres = np.array([(r[0] + r[1]) / 2 for r in present])
    middle = float(np.median(centres))
    steady = np.abs(centres - middle) <= 0.07 * height
    if steady.mean() < 0.6:
        return None
    sizes = np.array([r[1] - r[0] for r in present])[steady]
    band_h = float(np.median(sizes))
    top = int(max(0, middle - band_h))
    bottom = int(min(height, middle + band_h))
    # changements du texte quand l'image, elle, ne change pas
    cut_frames = {int(round(t * FPS)) for t, _k in boundaries}
    # contours du texte d'une image à l'autre : un fond qui bouge derrière un
    # texte fixe ne change presque pas ses contours, un nouveau mot si.
    band_edges = edges[:, top:bottom, width // 8: width - width // 8]
    moves = []
    for i in range(count - 1):
        if i + 1 in cut_frames or i in cut_frames:
            continue
        if rows[i] is None or rows[i + 1] is None:
            continue
        a, b = band_edges[i], band_edges[i + 1]
        moves.append(np.logical_xor(a, b).sum() / max(1, int(a.sum() + b.sum()) // 2))
    moves_arr = np.array(moves) if moves else np.zeros(0)
    limit = max(0.15, 3.0 * float(np.median(moves_arr))) if moves_arr.size else 1.0
    changes = int((moves_arr > limit).sum())
    seconds_with_text = len(present) / FPS
    rate = changes / max(1.0, seconds_with_text)
    # couleur : parmi les pixels les plus clairs de la bande, celle qu'on retrouve
    # dans presque toutes les images (le fond, lui, change avec la vidéo)
    presence: dict[int, int] = {}
    samples: dict[int, list[np.ndarray]] = {}
    seen = 0
    for k, r in enumerate(rows):
        if r is None or abs((r[0] + r[1]) / 2 - middle) > 0.07 * height:
            continue
        part = frames[k, r[0]:r[1], width // 8: width - width // 8].reshape(-1, 3).astype(np.int32)
        light = part.max(axis=1)
        top_pixels = part[light >= np.percentile(light, 90)]
        codes = (top_pixels[:, 0] // 64) * 16 + (top_pixels[:, 1] // 64) * 4 + top_pixels[:, 2] // 64
        for code in set(codes.tolist()):
            presence[code] = presence.get(code, 0) + 1
            samples.setdefault(code, []).append(top_pixels[codes == code].mean(axis=0))
        seen += 1
        if seen >= 80:
            break
    colour = "#ffffff"
    if presence:
        best = max(presence, key=lambda c: (presence[c], sum(divmod(c, 16)) + c % 4))
        r_, g_, b_ = np.median(np.array(samples[best]), axis=0)
        if r_ > 170 and g_ > 150 and b_ < 0.65 * g_:
            colour = "#ffd400"
        elif g_ > 160 and r_ < 0.7 * g_ and b_ < 0.8 * g_:
            colour = "#3ddc84"
        elif r_ > 170 and g_ < 0.6 * r_:
            colour = "#ff4d4d"
    return CaptionStyle(position_y_percent=round(100.0 * middle / height, 1),
                        height_percent=round(100.0 * band_h / height, 2),
                        changes_per_s=round(rate, 2), word_by_word=rate >= 2.2,
                        color=colour, coverage=round(len(present) / count, 2))


# -- analyse complète ----------------------------------------------------------------------------


def analyze_reference(path: str | Path, *, ffmpeg: str, measure_look: bool = True,
                      cancel: Callable[[], bool] | None = None,
                      progress: Progress | None = None) -> StyleProfile:
    def step(value: float, text: str) -> None:
        if progress is not None:
            progress(value, text)
        if cancel is not None and cancel():
            raise StyleError("annulé")

    path = str(path)
    step(0.02, "Je lis la vidéo de référence…")
    duration, width, height = probe(ffmpeg, path)
    seconds = min(MAX_SECONDS, duration) if duration > 0 else MAX_SECONDS
    frames = decode_frames(ffmpeg, path, seconds, width, height)
    analysed = frames.shape[0] / FPS
    step(0.45, "Je repère les coupes et les transitions…")
    gray = _gray(frames)
    boundaries, jumps, transition_s = find_boundaries(gray)
    step(0.6, "Je cherche les sous-titres incrustés…")
    captions = find_captions(frames, boundaries)
    del gray
    step(0.7, "J'écoute le rythme de la voix…")
    levels = levels_db(decode_audio(ffmpeg, path, seconds))
    pauses, voice, bed = pauses_from(levels)
    look = None
    if measure_look:
        step(0.85, "Je mesure les couleurs…")
        from cuvio.services import color_match

        times = [analysed * f for f in (0.1, 0.3, 0.5, 0.7, 0.9)]
        stats = color_match.measure(ffmpeg, path, times)
        if stats is not None:
            look = {"luma": round(stats.luma, 2), "saturation": round(stats.saturation, 2),
                    "warmth": round(stats.warmth, 2)}
    step(1.0, "")
    return StyleProfile(name=Path(path).stem, duration_s=round(duration or analysed, 2),
                        width=width, height=height, shots=shots_from(boundaries, analysed),
                        boundaries=boundaries, jump_cut_share=round(jumps, 3),
                        transition_s=round(transition_s, 2), pauses=[round(p, 2) for p in pauses],
                        voice_share=round(voice, 3), sound_bed=bed, look=look,
                        captions=captions, analysed_s=round(analysed, 2))


# -- plan pour le montage ouvert -----------------------------------------------------------------


@dataclass
class StylePlan:
    remove_ranges: list[tuple[int, int]] = field(default_factory=list)   # temps d'origine
    splits_us: list[int] = field(default_factory=list)                  # temps APRÈS retrait
    transitions: list[tuple[int, str]] = field(default_factory=list)    # (coupe après retrait, type)
    transition_us: int = 500_000
    zoom_splits: bool = True
    captions: dict | None = None
    format_key: str | None = None
    colors: dict = field(default_factory=dict)                          # media_id → ColorMatch
    notes: list[str] = field(default_factory=list)

    @property
    def removed_us(self) -> int:
        return sum(b - a for a, b in self.remove_ranges)


def pause_cuts(levels: np.ndarray, target_s: float, total_us: int) -> list[tuple[int, int]]:
    """Ce qu'il faut retirer des silences plus longs que ``target_s`` (on garde
    la moitié de la cible de chaque côté)."""

    from cuvio.services.attention_map import _runs, _silent

    step = 1_000_000 // LEVEL_RATE
    keep = int(target_s * 1e6 / 2)
    out = []
    for a, b in _runs(_silent(levels)):
        start, end = a * step, min(total_us, b * step)
        if (end - start) / 1e6 <= target_s + 0.12:
            continue
        cut_a = 0 if start <= 200_000 else start + keep
        cut_b = total_us if end >= total_us - 200_000 else end - keep
        if cut_b - cut_a >= 100_000:
            out.append((cut_a, cut_b))
    return out


def map_time(t_us: int, removed: list[tuple[int, int]]) -> int | None:
    """Temps après retrait des passages ``removed`` (None s'il tombe dedans)."""

    shift = 0
    for a, b in sorted(removed):
        if t_us >= b:
            shift += b - a
        elif t_us > a:
            return None
    return t_us - shift


def plan_style(profile: StyleProfile, *, total_us: int, base_clips: list[tuple[int, int, str]],
               levels: np.ndarray | None = None, words=None, tighten: bool = True,
               rhythm: bool = True, transitions: bool = True, captions: bool = True,
               fmt: bool = True, current_format: str | None = None) -> StylePlan:
    """``base_clips`` : (début, fin, media_id) des plans de la piste vidéo du bas,
    en temps d'origine."""

    from cuvio.services.attention_map import quiet_point
    from cuvio.services.highlights import Signals

    plan = StylePlan()
    levels = levels if levels is not None else np.zeros(0, np.float32)
    words = words or []
    # 1. pauses
    target = profile.pause_target
    if tighten and target is not None and levels.size:
        plan.remove_ranges = pause_cuts(levels, target, total_us)
        if plan.remove_ranges:
            plan.notes.append(f"{len(plan.remove_ranges)} pause(s) raccourcie(s) à {target:.2f} s "
                              f"({plan.removed_us / 1e6:.1f} s en moins).")
    new_total = total_us - plan.removed_us
    # 2. rythme des plans
    signals = Signals(duration_us=total_us, levels=levels)
    if rhythm and profile.shots:
        too_long = 0
        for start, end, _media in sorted(base_clips):
            cursor = start
            while True:
                where = map_time(cursor, plan.remove_ranges)
                fraction = (where or 0) / max(1, new_total)
                length = profile.shot_target(fraction)
                if (end - cursor) / 1e6 < length * 1.6:
                    break
                wanted = cursor + int(length * 1e6)
                lo = cursor + int(max(0.5, length * 0.7) * 1e6)
                hi = min(end - int(0.6e6), cursor + int(length * 1.35 * 1e6))
                if hi <= lo:
                    break
                point = quiet_point(signals, words, wanted, lo, hi)
                mapped = map_time(point, plan.remove_ranges)
                if mapped is None:
                    # dans une pause retirée : juste après
                    after = [b for a, b in plan.remove_ranges if a < point <= b]
                    point = after[0] + 40_000 if after else point
                    mapped = map_time(point, plan.remove_ranges)
                if mapped is not None and point < end - 400_000:
                    plan.splits_us.append(int(mapped))
                    too_long += 1
                cursor = max(point, cursor + 400_000)
        if too_long:
            plan.notes.append(f"{too_long} coupe(s) ajoutée(s) pour des plans de "
                              f"{profile.median_shot:.1f} s comme la référence, avec un zoom "
                              "alterné (faux changement de plan).")
        else:
            plan.notes.append("Tes plans sont déjà aussi courts que ceux de la référence.")
    # 3. transitions sur les vraies coupes (entre deux plans différents)
    shares = profile.transition_shares()
    if transitions and shares:
        cuts = []
        ordered = sorted(base_clips)
        for (a0, a1, m0), (b0, _b1, m1) in zip(ordered, ordered[1:]):
            if abs(b0 - a1) > 50_000:
                continue
            mapped = map_time(b0, plan.remove_ranges)
            if mapped is not None:
                cuts.append((int(mapped), m0 != m1))
        cuts += [(s, False) for s in plan.splits_us]
        cuts.sort()
        soft = {k: v for k, v in shares.items() if k != "coupe"}
        total_soft = sum(soft.values())
        if cuts and total_soft >= 0.04:
            # les transitions vont d'abord sur les changements de scène
            candidates = [c for c, scene in cuts if scene] or [c for c, _s in cuts]
            wanted = int(round(total_soft * len(cuts)))
            wanted = max(1, min(len(candidates), wanted))
            stride = len(candidates) / wanted
            kinds = []
            for kind, share in sorted(soft.items(), key=lambda kv: -kv[1]):
                kinds += [kind] * max(1, int(round(share / total_soft * wanted)))
            for n in range(wanted):
                at = candidates[min(len(candidates) - 1, int(n * stride + stride / 2))]
                plan.transitions.append((at, TRANSITION_KINDS[kinds[n % len(kinds)]]))
            plan.transition_us = int(profile.transition_s * 1e6)
            plan.notes.append(f"{len(plan.transitions)} transition(s) comme la référence.")
    # 4. sous-titres
    if captions and profile.captions is not None:
        c = profile.captions
        plan.captions = {"position_y_percent": c.position_y_percent,
                         "max_words": c.words_per_caption,
                         "max_lines": 1 if 0 < c.words_per_caption <= 3 else 2,
                         "color": c.color, "height_percent": c.height_percent,
                         "word_by_word": c.words_per_caption == 1}
    # 5. format
    if fmt and current_format and profile.format_key != current_format:
        plan.format_key = profile.format_key
        plan.notes.append(f"Format {profile.format_key} comme la référence.")
    return plan


# -- styles copiés gardés --------------------------------------------------------------------


def library_path() -> Path:
    from cuvio.services.user_styles import user_styles_path

    return user_styles_path().with_name("styles_copies.json")


def load_library() -> list[StyleProfile]:
    try:
        data = json.loads(library_path().read_text(encoding="utf-8"))
        return [StyleProfile.from_dict(item) for item in data if isinstance(item, dict)]
    except (OSError, ValueError, TypeError, KeyError):
        return []


def remember(profile: StyleProfile, keep: int = 12) -> None:
    items = [p for p in load_library() if p.name != profile.name]
    items.insert(0, profile)
    try:
        path = library_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps([p.to_dict() for p in items[:keep]], ensure_ascii=False),
                        encoding="utf-8")
    except OSError:
        pass


__all__ = ["StyleProfile", "CaptionStyle", "StylePlan", "StyleError", "analyze_reference",
           "find_boundaries", "shots_from", "pauses_from", "find_captions", "plan_style",
           "pause_cuts", "map_time", "load_library", "remember", "TRANSITION_KINDS"]
