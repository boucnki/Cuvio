"""V1.12.0 : carte d'ennui — où le spectateur risque de décrocher.

Clément : « Cuvio colore la timeline selon les moments où l'attention risque de
chuter : silence, plan fixe trop long, voix monotone, répétition. Il propose
ensuite de raccourcir ou d'ajouter un plan ou un son à ces endroits. »

Cuvio réutilise l'écoute du best of (son du montage, rires, mouvement des
plans) et la lit autrement : chaque seconde reçoit un **risque** (0 = ça tient,
1 = on décroche) à partir de :

- **blancs** : plus de 0,9 s sans voix ni son (rouge à partir de 1,6 s) ;
- **plan figé** : rien ne change à l'image (coupe, titre, zoom, transition)
  depuis plus de 6 s et l'image bouge peu (rouge au-delà de 12 s) ;
- **voix plate** : les passages parlés les moins vivants du montage (peu de
  relief ET plus bas que le reste) ;
- **hésitations** : « euh », « bah », mots répétés (« je je »), petites
  phrases reprises (« on va on va ») — d'après les sous-titres mot à mot ;
- **accroche** : rien ne se passe dans les 2 premières secondes.

Ce qui retient l'attention fait baisser le risque : rires, mots de réaction,
effets / sons / titres déjà posés, action à l'image.

Chaque zone a une correction prête :
- ``couper`` : retire le blanc (en gardant 0,15 s de respiration) ou les
  hésitations ;
- ``zoom`` : coupe le plan figé au plus calme et resserre la seconde moitié
  (faux changement de plan, comme les youtubeurs) ;
- ``zoom_lent`` : poussée lente (+8 %) pendant une voix plate.

Tout le calcul est pur (testable sans Qt ni FFmpeg) ; la mesure du son et du
mouvement vient de :mod:`cuvio.services.highlights`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import numpy as np

from cuvio.services.highlights import LEVEL_RATE, STRONG_WORDS, Signals

STEP_US = 1_000_000 // LEVEL_RATE

ORANGE = 0.5
RED = 0.72

DEAD_AIR_S = 0.9            # blanc qui se remarque
DEAD_AIR_RED_S = 1.6
BREATH_S = 0.15             # respiration gardée de chaque côté d'un blanc coupé
STATIC_S = 6.0              # plan sans changement (V1.13.0 : 4 s signalait trop)
STATIC_RED_S = 12.0
LOW_MOTION = 0.12           # mouvement « talking head » (voir highlights.motion_per_second)
HOOK_S = 2.0
ZOOM_FACTOR = 1.12          # faux changement de plan
SPLIT_EVERY_S = 4.0         # recoupé toutes les ~4 s : les morceaux ne sont plus « figés »
CHANGE_MOTION = 0.45        # mouvement d'une coupe DANS le rush (le plan change)
SLOW_ZOOM_FACTOR = 1.08

FILLERS = re.compile(r"^(euh+|heu+|euuh+|hum+|hmm+|mmh?|bah|ben|beh|bref|hein)$", re.IGNORECASE)
# Mots qui se répètent normalement (« nous nous », « vous vous », « très très »).
NATURAL_REPEATS = {"nous", "vous", "très", "trop", "non", "oui", "si", "bon", "ah", "oh",
                   "allez", "vite", "beaucoup", "plus", "encore", "là"}

KIND_LABELS = {
    "blanc": "Blanc",
    "plan_fige": "Plan figé",
    "voix_plate": "Voix plate",
    "hesitations": "Hésitations",
    "accroche": "Début lent",
}
FIX_LABELS = {
    "couper": "Couper",
    "zoom": "Faux changement de plan (zoom)",
    "zoom_lent": "Zoom lent",
    "": "",
}


@dataclass
class AttentionZone:
    start_us: int
    end_us: int
    kind: str                       # blanc | plan_fige | voix_plate | hesitations | accroche
    risk: float
    reasons: list[str] = field(default_factory=list)
    fix: str = ""                   # couper | zoom | zoom_lent | ""
    cut_ranges: list[tuple[int, int]] = field(default_factory=list)
    splits: list[int] = field(default_factory=list)   # coupes du faux changement de plan
    fixed: bool = False

    @property
    def split_us(self) -> int | None:
        return self.splits[0] if self.splits else None

    @property
    def level(self) -> str:
        return "rouge" if self.risk >= RED else "orange"

    @property
    def label(self) -> str:
        return KIND_LABELS.get(self.kind, self.kind)

    @property
    def fix_label(self) -> str:
        return FIX_LABELS.get(self.fix, self.fix)

    @property
    def removed_us(self) -> int:
        return sum(b - a for a, b in self.cut_ranges)

    def to_dict(self) -> dict:
        data = {"debut": round(self.start_us / 1e6, 2), "fin": round(self.end_us / 1e6, 2),
                "type": self.kind, "niveau": self.level, "risque": round(self.risk, 2),
                "pourquoi": ", ".join(self.reasons), "correction": self.fix or None}
        if self.cut_ranges:
            data["a_couper"] = [[round(a / 1e6, 2), round(b / 1e6, 2)] for a, b in self.cut_ranges]
        if self.splits:
            data["coupes_a"] = [round(t / 1e6, 2) for t in self.splits]
        return data


@dataclass
class AttentionReport:
    duration_us: int
    risk: np.ndarray                         # risque par seconde (0..1)
    zones: list[AttentionZone] = field(default_factory=list)

    @property
    def score(self) -> int:
        """Attention estimée sur 100 (100 = rien ne fait décrocher)."""

        if self.risk.size == 0:
            return 100
        tail = float(np.mean(np.sort(self.risk)[-max(1, self.risk.size // 4):]))
        value = 100.0 - 70.0 * float(np.mean(self.risk)) - 30.0 * tail
        return int(max(0, min(100, round(value))))

    @property
    def verdict(self) -> str:
        score = self.score
        if score >= 85:
            return "Ça tient du début à la fin."
        if score >= 70:
            return "Quelques passages où l'attention baisse."
        if score >= 50:
            return "Plusieurs passages font décrocher."
        return "Le rythme est lent : beaucoup de passages à resserrer."

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for zone in self.zones:
            out[zone.kind] = out.get(zone.kind, 0) + 1
        return out

    def to_dict(self) -> dict:
        return {"attention_sur_100": self.score, "verdict": self.verdict,
                "duree": round(self.duration_us / 1e6, 2),
                "zones": [z.to_dict() for z in self.zones],
                "rouges": sum(1 for z in self.zones if z.level == "rouge")}


@dataclass
class Word:
    text: str
    start_us: int
    end_us: int


# -- ce qui change à l'image ----------------------------------------------------------------


def visual_changes(project) -> list[int]:
    """Instants où l'image change : coupes et plans posés par-dessus, titres,
    zooms / mouvements animés."""

    timeline = project.timeline
    out: list[int] = []
    for clip in timeline.clips:
        if not timeline.is_video_track(clip.track):
            continue
        out.append(int(clip.timeline_start_us))
        if clip.applied_recipes:
            out.append(int(clip.timeline_start_us) + 1)
        if clip.track != (timeline.video_track_ids[0] if timeline.video_track_ids else clip.track):
            out.append(int(clip.timeline_end_us))
        for name in ("scale_percent", "position_x", "position_y", "rotation_degrees"):
            points = clip.keyframes_for(name) if hasattr(clip, "keyframes_for") else []
            if len(points) >= 2 and len({round(float(p.value), 2) for p in points}) > 1:
                out += [int(clip.timeline_start_us + p.time_us) for p in points]
    for title in getattr(timeline, "title_clips", []) or []:
        out += [int(title.timeline_start_us), int(title.timeline_start_us + title.duration_us)]
    # (les transitions sont sur des coupes, déjà comptées)
    return sorted(set(out))


def sound_events(project) -> list[int]:
    """Bruitages, effets (recettes) : ils réveillent l'attention."""

    timeline = project.timeline
    out = []
    for clip in timeline.clips:
        if clip.applied_recipes:
            out.append(int(clip.timeline_start_us))
        if not timeline.is_video_track(clip.track) and clip.duration_us < 15_000_000:
            out.append(int(clip.timeline_start_us))
    return sorted(set(out))


def words_of(project) -> list[Word]:
    words: list[Word] = []
    for cue in sorted(project.subtitles, key=lambda c: c.start_us):
        for word in cue.words or []:
            text = re.sub(r"[^\w'’-]", "", word.text or "").lower()
            if text and word.end_us > word.start_us:
                words.append(Word(text, int(word.start_us), int(word.end_us)))
    return words


# -- détecteurs ------------------------------------------------------------------------------


def _silent(levels: np.ndarray) -> np.ndarray:
    if levels.size == 0:
        return np.zeros(0, bool)
    loud = float(np.percentile(levels, 90))
    return levels < max(-55.0, loud - 24.0)


def _runs(mask: np.ndarray) -> list[tuple[int, int]]:
    """(début, fin exclue) des suites de ``True``."""

    out = []
    start = None
    for index, value in enumerate(mask.tolist()):
        if value and start is None:
            start = index
        elif not value and start is not None:
            out.append((start, index))
            start = None
    if start is not None:
        out.append((start, mask.size))
    return out


def _motion_at(signals: Signals, a_us: int, b_us: int) -> float:
    if signals.motion is None or not signals.motion.size:
        return 0.0
    a = max(0, int(a_us // 1_000_000))
    b = max(a + 1, int(np.ceil(b_us / 1_000_000)))
    chunk = signals.motion[a:b]
    return float(chunk.mean()) if chunk.size else 0.0


def dead_air(signals: Signals) -> list[AttentionZone]:
    quiet = _silent(signals.levels)
    total = signals.duration_us
    zones = []
    for a, b in _runs(quiet):
        length_s = (b - a) * STEP_US / 1e6
        if length_s < DEAD_AIR_S:
            continue
        start, end = a * STEP_US, min(total, b * STEP_US)
        motion = _motion_at(signals, start, end)
        risk = min(0.95, 0.55 + 0.25 * (length_s - DEAD_AIR_S) / (DEAD_AIR_RED_S - DEAD_AIR_S))
        reasons = [f"{length_s:.1f} s sans voix ni son"]
        if motion > 0.35:
            risk *= 0.6
            reasons.append("mais ça bouge à l'image")
        cut_a = 0 if start <= 300_000 else start + int(BREATH_S * 1e6)
        cut_b = end if end >= total - 300_000 else end - int(BREATH_S * 1e6)
        cuts = [(cut_a, cut_b)] if cut_b - cut_a >= 300_000 else []
        zones.append(AttentionZone(start, end, "blanc", risk, reasons,
                                   "couper" if cuts else "", cuts))
    return zones


def static_shots(signals: Signals, changes_us: list[int], words: list[Word]) -> list[AttentionZone]:
    total = signals.duration_us
    points = sorted({0, total, *[c for c in changes_us if 0 < c < total]})
    zones = []
    for a, b in zip(points, points[1:]):
        length_s = (b - a) / 1e6
        if length_s < STATIC_S:
            continue
        motion = _motion_at(signals, a, b)
        if motion >= LOW_MOTION * 2.5:
            continue
        start = a + int(STATIC_S * 1e6)
        excess = length_s - STATIC_S
        risk = min(0.92, 0.5 + 0.3 * excess / (STATIC_RED_S - STATIC_S))
        if motion > LOW_MOTION:
            risk *= 0.8
        reasons = [f"même image depuis {length_s:.0f} s"]
        if motion <= LOW_MOTION:
            reasons.append("caméra fixe")
        # un changement toutes les ~5 s (au plus calme, entre deux mots)
        count = max(1, int(round(length_s / SPLIT_EVERY_S)) - 1)
        splits = []
        for k in range(1, count + 1):
            near = a + (b - a) * k // (count + 1)
            lo = max(a + 1_000_000, near - 1_500_000)
            hi = min(b - 1_000_000, near + 1_500_000)
            if splits:
                lo = max(lo, splits[-1] + 1_500_000)
            if hi > lo:
                splits.append(quiet_point(signals, words, near, lo, hi))
        zones.append(AttentionZone(start, b, "plan_fige", risk, reasons,
                                   "zoom" if splits else "", splits=splits))
    return zones


def motion_changes(signals: Signals) -> list[int]:
    """Secondes où l'image change d'un coup DANS un rush (vidéo déjà montée,
    caméra qui bouge fort) : le plan n'est plus « figé » après."""

    motion = signals.motion
    if motion is None or motion.size < 3:
        return []
    out = []
    for index in range(motion.size):
        value = float(motion[index])
        if value < CHANGE_MOTION:
            continue
        around = [float(motion[j]) for j in (index - 1, index + 1) if 0 <= j < motion.size]
        if around and value >= 2.0 * max(around):
            out.append(index * 1_000_000 + 500_000)
    return out


def quiet_point(signals: Signals, words: list[Word], near_us: int, lo_us: int, hi_us: int) -> int:
    """Le meilleur endroit pour couper autour de ``near_us`` : entre deux mots
    (le plus grand écart), sinon au plus calme du son."""

    lo_us, hi_us = max(0, lo_us), max(lo_us + 1, hi_us)
    gaps = [((w.end_us + n.start_us) // 2, n.start_us - w.end_us)
            for w, n in zip(words, words[1:]) if lo_us <= w.end_us and n.start_us <= hi_us]
    if gaps:
        # grand écart près du milieu
        best = max(gaps, key=lambda g: g[1] - abs(g[0] - near_us) / 20)
        return int(best[0])
    levels = signals.levels
    a, b = lo_us // STEP_US, min(levels.size, max(lo_us // STEP_US + 1, hi_us // STEP_US))
    if levels.size and b > a:
        window = levels[a:b].astype(np.float64)
        bias = np.abs(np.arange(a, b) * STEP_US - near_us) / 1e6 * 0.8
        return int((a + int(np.argmin(window + bias))) * STEP_US)
    return int(near_us)


def flat_voice(signals: Signals) -> list[AttentionZone]:
    levels = signals.levels
    active = ~_silent(levels)
    if levels.size < 80 or active.sum() < 80:
        return []
    win = 4 * LEVEL_RATE
    voiced_median = float(np.median(levels[active]))
    stats = []
    for start in range(0, levels.size - win + 1, LEVEL_RATE):
        part = levels[start:start + win]
        mask = active[start:start + win]
        if mask.mean() < 0.6:
            continue
        voiced = part[mask]
        stats.append((start, float(np.std(voiced)), float(np.mean(voiced))))
    if len(stats) < 4:
        return []
    spreads = np.array([s[1] for s in stats])
    means = np.array([s[2] for s in stats])
    flat_limit = min(4.5, float(np.percentile(spreads, 20)))
    low_limit = min(voiced_median - 2.0, float(np.percentile(means, 40)))
    marked = np.zeros(levels.size, bool)
    for (start, spread, mean) in stats:
        if spread <= flat_limit and mean <= low_limit:
            marked[start:start + win] = True
    zones = []
    for a, b in _runs(marked):
        if (b - a) < 5 * LEVEL_RATE:
            continue
        zones.append(AttentionZone(a * STEP_US, b * STEP_US, "voix_plate", 0.55,
                                   ["voix sans relief, plus basse que le reste"], "zoom_lent"))
    return zones


def hesitations(words: list[Word]) -> list[AttentionZone]:
    marks: list[tuple[int, int, str]] = []
    for index, word in enumerate(words):
        nxt = words[index + 1] if index + 1 < len(words) else None
        if FILLERS.match(word.text):
            marks.append((word.start_us - 20_000, word.end_us + 20_000, f"« {word.text} »"))
            continue
        if nxt is None or nxt.start_us - word.end_us > 700_000:
            continue
        if word.text == nxt.text and word.text not in NATURAL_REPEATS and len(word.text) > 1:
            marks.append((word.start_us, nxt.start_us, f"« {word.text} {nxt.text} »"))
            continue
        if index + 3 < len(words):
            a, b, c, d = words[index:index + 4]
            if (a.text, b.text) == (c.text, d.text) and d.start_us - b.end_us < 900_000 \
                    and a.text not in NATURAL_REPEATS:
                marks.append((a.start_us, c.start_us, f"« {a.text} {b.text} » répété"))
    marks.sort()
    zones: list[AttentionZone] = []
    for start, end, text in marks:
        start = max(0, start)
        if zones and start - zones[-1].end_us < 3_000_000:
            zone = zones[-1]
            zone.end_us = max(zone.end_us, end)
            zone.reasons.append(text)
            zone.cut_ranges.append((start, end))
        else:
            zones.append(AttentionZone(start, end, "hesitations", 0.5, [text], "couper",
                                       [(start, end)]))
    for zone in zones:
        zone.risk = min(0.9, 0.45 + 0.12 * len(zone.cut_ranges))
        merged: list[tuple[int, int]] = []
        for a, b in sorted(zone.cut_ranges):
            if merged and a <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], b))
            else:
                merged.append((a, b))
        zone.cut_ranges = [(a, b) for a, b in merged if b - a >= 80_000]
        if not zone.cut_ranges:
            zone.fix = ""
    return zones


def slow_start(signals: Signals, words: list[Word], changes_us: list[int],
               events_us: list[int]) -> AttentionZone | None:
    hook = int(HOOK_S * 1e6)
    if signals.duration_us < 6_000_000:
        return None
    quiet = _silent(signals.levels)
    first_sound = next((i * STEP_US for i, q in enumerate(quiet.tolist()) if not q), None)
    first_word = words[0].start_us if words else None
    starts_talking = min(x for x in (first_sound, first_word, signals.duration_us) if x is not None)
    happening = any(0 < c < hook for c in changes_us) or any(e < hook for e in events_us) \
        or _motion_at(signals, 0, hook) > 0.35 \
        or any(s < HOOK_S for s, _e in signals.laughs)
    if starts_talking <= 600_000 or happening:
        return None
    end = min(signals.duration_us, max(hook, starts_talking))
    reasons = [f"rien ne se passe avant {starts_talking / 1e6:.1f} s"]
    cuts = []
    if starts_talking > 500_000:
        cuts = [(0, starts_talking - 150_000)]
    return AttentionZone(0, end, "accroche", 0.85, reasons, "couper" if cuts else "", cuts)


# -- assemblage ------------------------------------------------------------------------------


def _calming(signals: Signals, words_text: list[tuple[int, int, str]], events_us: list[int],
             total_s: int) -> np.ndarray:
    """Facteur par seconde (≤ 1) : ce qui retient l'attention."""

    factor = np.ones(total_s, np.float32)
    for s, e in signals.laughs:
        factor[max(0, int(s) - 1):min(total_s, int(np.ceil(e)) + 1)] *= 0.35
    for start, end, text in words_text:
        if STRONG_WORDS.search(text) or "!" in text:
            factor[max(0, start // 1_000_000):min(total_s, end // 1_000_000 + 1)] *= 0.7
    for at in events_us:
        second = at // 1_000_000
        factor[max(0, second):min(total_s, second + 2)] *= 0.7
    if signals.motion is not None and signals.motion.size:
        motion = np.zeros(total_s, np.float32)
        size = min(total_s, signals.motion.size)
        motion[:size] = signals.motion[:size]
        factor *= np.where(motion > 0.4, 0.6, 1.0).astype(np.float32)
    return factor


def analyze(signals: Signals, *, changes_us: list[int] | None = None,
            events_us: list[int] | None = None, words: list[Word] | None = None) -> AttentionReport:
    total = int(signals.duration_us)
    total_s = max(1, int(np.ceil(total / 1e6)))
    changes_us = list(changes_us if changes_us is not None else signals.cuts_us)
    changes_us = sorted(set(changes_us + motion_changes(signals)))
    events_us = sorted(set((events_us or []) + list(signals.events_us)))
    words = words or []
    zones: list[AttentionZone] = []
    zones += dead_air(signals)
    zones += static_shots(signals, changes_us, words)
    zones += flat_voice(signals)
    zones += hesitations(words)
    hook = slow_start(signals, words, changes_us, events_us)
    if hook is not None:
        zones = [z for z in zones if not (z.kind == "blanc" and z.start_us < hook.end_us
                                          and z.start_us <= 300_000)]
        zones.append(hook)
    calming = _calming(signals, signals.phrases, events_us, total_s)
    risk = np.zeros(total_s, np.float32)
    kept: list[AttentionZone] = []
    for zone in zones:
        a = max(0, zone.start_us // 1_000_000)
        b = min(total_s, max(a + 1, int(np.ceil(zone.end_us / 1e6))))
        relief = float(calming[a:b].mean()) if b > a else 1.0
        if zone.kind not in ("accroche", "hesitations"):
            zone.risk *= relief
            if relief < 0.8:
                zone.reasons.append("en partie sauvé (rires, réaction, effet ou action)")
        if zone.risk < ORANGE * 0.9:
            continue
        zone.risk = round(min(0.98, zone.risk), 3)
        risk[a:b] = np.maximum(risk[a:b], zone.risk)
        kept.append(zone)
    kept.sort(key=lambda z: (z.start_us, -z.risk))
    _avoid_cuts(kept)
    return AttentionReport(total, risk, kept)


def _avoid_cuts(zones: list[AttentionZone]) -> None:
    """Le point de coupe d'un faux changement de plan ne tombe pas dans un
    passage qu'une autre correction retire."""

    removed = [r for z in zones for r in z.cut_ranges]
    for zone in zones:
        moved = []
        for split in zone.splits:
            for a, b in removed:
                if a - 100_000 <= split <= b + 100_000:
                    split = b + 120_000 if b + 120_000 < zone.end_us else a - 120_000
            moved.append(split)
        zone.splits = sorted(set(moved))


def shift_after(zones: list[AttentionZone], at_us: int, removed_us: int) -> None:
    """Après une coupe à ``at_us`` (``removed_us`` retirés), les zones suivantes
    remontent d'autant."""

    if removed_us <= 0:
        return
    for zone in zones:
        if zone.start_us >= at_us:
            zone.start_us -= removed_us
            zone.end_us -= removed_us
            zone.cut_ranges = [(a - removed_us, b - removed_us) for a, b in zone.cut_ranges]
            zone.splits = [t - removed_us for t in zone.splits]


def operations(zones: list[AttentionZone]) -> list[tuple[int, str, AttentionZone, tuple]]:
    """Corrections à faire, de la FIN vers le début (une coupe ne décale jamais
    ce qui reste à corriger)."""

    ops: list[tuple[int, str, AttentionZone, tuple]] = []
    for zone in zones:
        if zone.fixed or not zone.fix:
            continue
        if zone.fix == "couper":
            for a, b in zone.cut_ranges:
                ops.append((a, "couper", zone, (a, b)))
        elif zone.fix == "zoom" and zone.splits:
            # pièce n° k (après la k-ième coupe) : resserrée si k est impair
            for k, at in enumerate(zone.splits, start=1):
                ops.append((at, "zoom", zone, (at, k % 2 == 1)))
        elif zone.fix == "zoom_lent":
            ops.append((zone.start_us, "zoom_lent", zone, (zone.start_us, zone.end_us)))
    ops.sort(key=lambda op: -op[0])
    return ops


def collect_context(project) -> dict:
    """Ce que l'analyse lit du projet (dans le fil de l'interface, rapide)."""

    return {"changes_us": visual_changes(project), "events_us": sound_events(project),
            "words": words_of(project)}


__all__ = ["AttentionZone", "AttentionReport", "Word", "analyze", "collect_context",
           "visual_changes", "sound_events", "words_of", "dead_air", "static_shots",
           "flat_voice", "hesitations", "motion_changes", "slow_start", "quiet_point", "operations",
           "shift_after", "ORANGE", "RED", "KIND_LABELS", "ZOOM_FACTOR", "SLOW_ZOOM_FACTOR"]
