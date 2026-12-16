"""Expertise de montage (V0.18.13).

Demande de Clément : « une analyse plus approfondie de Claude sur le montage
lui-même », par exemple « tel clip, je ne sais pas quoi faire pour le rendre
plus dynamique, quels effets rajouter ? », ou « on m'a dit que cette vidéo
n'était pas assez dynamique, que faire pour l'améliorer ? ». Bref : l'œil d'un
monteur.

``review_edit`` relit la timeline (sa structure). ``expert_review`` regarde ce
qu'il y a DANS les plans, seconde par seconde, en temps de la timeline :

- le mouvement de l'image (analyse des rushs), le volume du son, la parole
  (mots datés de la transcription), les visages ;
- ce que le montage ajoute : coupes, zooms et animations, effets, sons,
  inserts, titres, transitions ;
- d'où une courbe d'énergie, les temps morts, les plans figés, les blancs
  entre les phrases, les pics (rire, cri, geste) laissés sans ponctuation,
  l'accroche et la fin.

Il rend un diagnostic chiffré (notes sur 10 et les vraies causes, dans l'ordre),
puis une ordonnance : des options classées, chacune avec le moment, le pourquoi
(en mots de monteur) et l'appel d'outil prêt à lancer. Claude explique, propose,
et n'applique que ce que l'utilisateur choisit.

Tout est calculé ici sans interface : ``diagnose`` est une fonction pure,
testable sans FFmpeg (les mesures des rushs lui sont données).
"""

from __future__ import annotations

import math
import re
from collections import Counter

import numpy as np

from cuvio.claude_connector.review import LIMITS

GOALS = ("dynamique", "emotion", "clarte", "humour", "retention")

# Styles où les bruitages de ponctuation et les zooms vifs ne vont pas.
CALM_STYLES = {"cinematique", "documentaire", "podcast_interview", "evenement_souvenir"}
ACTION_STYLES = {"vlog_fun", "cinematique", "gaming", "evenement_souvenir", "clip_musical",
                 "short_viral", "promo_produit"}
SHORT_STYLES = {"short_viral", "meme_humour", "reaction_commentaire", "promo_produit"}

# Zooms de ponctuation, à faire tourner (jamais deux fois le même d'affilée).
PUNCH_ROTATION = ("punch_in", "zoom_rebond", "zoom_visage", "zoom_brutal", "zoom_battement")

STATIC_MOTION = 0.16          # mouvement moyen d'un plan « figé » (0..1)
ACTION_MOTION = 0.55          # seconde de vraie action (geste brusque, course…)

PRINCIPLES = [
    "Entrer tard, sortir tôt : chaque plan commence sur l'action ou le premier mot et se "
    "coupe dès que l'information est passée.",
    "Le rythme, c'est la variation : alterner plans courts et plus longs, serrés et larges. "
    "Des plans tous de la même longueur endorment, même s'ils sont courts.",
    "Un changement toutes les 2-3 s en format court, 4-6 s en vlog : coupe, zoom, son, "
    "texte ou insert. Au-delà, l'œil décroche.",
    "Les blancs entre les phrases sont le premier tueur de rythme : on garde 0,1 s de "
    "respiration, pas plus.",
    "L'accroche se joue en 1 à 3 s : le moment le plus fort ou une question d'abord, le "
    "contexte ensuite.",
    "Couper dans le mouvement : une coupe pendant un geste se voit moins et donne de l'élan.",
    "Un effet doit servir un moment (une chute, une révélation, une réaction) ; le même "
    "effet partout devient du bruit.",
    "Le son fait la moitié du rythme : un whoosh sur un changement de lieu, un impact sur une "
    "chute, la musique qui s'arrête net avant la punchline.",
]

_STOP = set("""alors aussi avec avoir bien cette comme dans donc elle elles encore était faire
fait juste leur leurs mais même moins nous parce pour quand quoi sans sont tout toute tous
très vous voilà voila était être avait avez avons ouais genre truc chose choses quelque
quelqu vraiment comment pourquoi encore depuis après avant plus peut peux pouvez""".split())


def _sec(us) -> float:
    return round(float(us) / 1e6, 2)


def _digits(values, top: float | None = None) -> str:
    if not len(values):
        return ""
    data = np.asarray(values, dtype=np.float32)
    top = float(top if top else (np.percentile(data, 98) or 1.0)) or 1.0
    return "".join(str(int(v)) for v in np.clip(np.round(data / top * 9), 0, 9))


def _source_second(clip, timeline_s: float) -> float:
    if clip.is_freeze_frame:
        return clip.freeze_source_us / 1e6
    offset = timeline_s * 1e6 - clip.timeline_start_us
    return (clip.source_in_us + offset * clip.speed_percent / 100.0) / 1e6


def _value(series, source_s: float) -> float:
    if not series:
        return 0.0
    index = int(source_s)
    if 0 <= index < len(series):
        return float(series[index])
    return 0.0


def timeline_words(project, reports: dict) -> list[tuple[float, float, str, str]]:
    """Mots dits, en temps de la timeline : (début, fin, mot, clip_id). Depuis la
    transcription des rushs ; à défaut, les sous-titres (découpés en mots)."""

    timeline = project.timeline
    words: list[tuple[float, float, str, str]] = []
    for clip in timeline.clips:
        report = reports.get(clip.media_id)
        speech = getattr(report, "speech", None) if report is not None else None
        if not speech or clip.muted or clip.is_freeze_frame:
            continue
        lo, hi = clip.source_in_us / 1e6, clip.source_out_us / 1e6
        speed = max(1.0, clip.speed_percent) / 100.0
        for sentence in speech.get("phrases", []):
            items = sentence.get("mots") or [[sentence.get("texte", ""), sentence["debut"],
                                             sentence["fin"]]]
            for text, start, end in items:
                if end <= lo or start >= hi:
                    continue
                a = clip.timeline_start_us / 1e6 + (max(start, lo) - lo) / speed
                b = clip.timeline_start_us / 1e6 + (min(end, hi) - lo) / speed
                words.append((round(a, 2), round(b, 2), str(text).strip(), clip.id))
    if not words:
        for cue in project.subtitles:
            tokens = str(cue.text).split()
            if not tokens:
                continue
            span = (cue.end_us - cue.start_us) / 1e6 / len(tokens)
            for i, token in enumerate(tokens):
                a = cue.start_us / 1e6 + i * span
                words.append((round(a, 2), round(a + span, 2), token, ""))
    words.sort()
    return words


def _keywords(words, start: float, end: float, count: int = 3) -> list[str]:
    found: list[str] = []
    for a, _b, text, _clip in words:
        if a < start or a >= end:
            continue
        plain = re.sub(r"[^\w'-]", "", text.casefold())
        if len(plain) < 5 or plain in _STOP or plain in found:
            continue
        found.append(plain)
    found.sort(key=len, reverse=True)
    return found[:count]


class _Plan:
    """Ordonnance : options classées, chacune prête à lancer."""

    def __init__(self, goal: str) -> None:
        self.goal = goal
        self.items: list[dict] = []

    BOOST = {
        "dynamique": {"resserrer": 2, "plans_figes": 2, "accroche": 1, "rythme": 2, "sons": 1},
        "emotion": {"mouvement": 2, "musique": 2, "ralenti": 2, "resserrer": -1, "sons": -2},
        "clarte": {"titres": 2, "resserrer": 1, "sous_titres": 2, "illustrer": 2, "sons": -1},
        "humour": {"reactions": 2, "sons": 2, "resserrer": 1, "plans_figes": 1},
        "retention": {"accroche": 3, "resserrer": 2, "rythme": 1, "illustrer": 1},
    }

    def add(self, kind: str, weight: float, at, what: str, why: str, call=None,
            *, alternatives=None) -> None:
        weight += self.BOOST.get(self.goal, {}).get(kind, 0)
        item = {"type": kind, "poids": weight,
                "temps": None if at is None else round(float(at), 2),
                "quoi": what, "pourquoi": why}
        if call:
            item["appel"] = call
        if alternatives:
            item["autres_options"] = alternatives
        self.items.append(item)

    def ranked(self, limit: int = 14) -> list[dict]:
        ordered = sorted(self.items, key=lambda i: (-i["poids"], i["temps"] is None,
                                                    i["temps"] or 0))[:limit]
        for rank, item in enumerate(ordered, 1):
            weight = item.pop("poids")
            item["priorite"] = "forte" if weight >= 6 else "moyenne" if weight >= 3.5 else "bonus"
            item["rang"] = rank
        return ordered


def diagnose(project, reports: dict, *, style: str = "vlog_fun", goal: str = "dynamique",
             clip_id: str | None = None, start_s: float | None = None,
             end_s: float | None = None, feedback: str = "") -> dict:
    timeline = project.timeline
    media = project.media
    duration = timeline.duration_us / 1e6
    if duration <= 0:
        return {"note": "Timeline vide : rien à expertiser."}
    style = style if style in LIMITS else "vlog_fun"
    goal = goal if goal in GOALS else "dynamique"
    limits = LIMITS[style]
    is_video = timeline.is_video_track
    base_track = timeline.video_track_ids[0]
    focus = None
    if clip_id:
        focus = next((c for c in timeline.clips if c.id == clip_id), None)
        if focus is None:
            raise ValueError(f"clip_id inconnu : {clip_id}")
        start_s, end_s = focus.timeline_start_us / 1e6, focus.timeline_end_us / 1e6
    lo = max(0.0, float(start_s or 0.0))
    hi = min(duration, float(end_s if end_s is not None else duration))
    if hi - lo < 0.5:
        raise ValueError("intervalle trop court (0,5 s au moins).")
    n = max(1, int(math.ceil(hi - lo)))

    main = sorted((c for c in timeline.clips if c.track == base_track),
                  key=lambda c: c.timeline_start_us)
    upper = [c for c in timeline.clips if is_video(c.track) and c.track != base_track]
    audio = [c for c in timeline.clips if not is_video(c.track)]
    sounds = [c for c in audio if c.duration_us < 15_000_000]
    music = [c for c in audio if c.duration_us >= 15_000_000]

    def inside(c) -> bool:
        return c.timeline_end_us / 1e6 > lo and c.timeline_start_us / 1e6 < hi

    scope_main = [c for c in main if inside(c)]

    # -- mesures seconde par seconde (temps de la timeline) --------------------------------
    motion = np.zeros(n, np.float32)
    loud = np.zeros(n, np.float32)
    faces = np.zeros(n, np.float32)
    talk = np.zeros(n, np.float32)
    events = np.zeros(n, np.float32)
    measured = np.zeros(n, bool)
    owner: list = [None] * n
    for i in range(n):
        t = lo + i + 0.5
        clip = next((c for c in main if c.timeline_start_us / 1e6 <= t < c.timeline_end_us / 1e6),
                    None)
        owner[i] = clip
        if clip is None:
            continue
        report = reports.get(clip.media_id)
        if report is None:
            continue
        source = _source_second(clip, t)
        if getattr(report, "visual_done", False):
            measured[i] = True
            motion[i] = _value(report.motion, source)
            faces[i] = _value(report.faces, source)
        if not clip.muted:
            loud[i] = _value(getattr(report, "loudness", []), source)
        over = [c for c in upper if c.timeline_start_us / 1e6 <= t < c.timeline_end_us / 1e6]
        if over:                               # un insert change l'image
            motion[i] = max(motion[i], 0.35)

    words = timeline_words(project, reports)
    for a, b, _text, _clip in words:
        for i in range(max(0, int(a - lo)), min(n, int(math.ceil(b - lo)))):
            talk[i] = 1.0

    marks: list[tuple[float, str]] = []

    def mark(at_s: float, label: str) -> None:
        if lo <= at_s < hi:
            marks.append((at_s, label))
            events[min(n - 1, int(at_s - lo))] += 1

    for prev, nxt in zip(main, main[1:]):
        mark(nxt.timeline_start_us / 1e6, "coupe")
    for clip in timeline.clips:
        if not is_video(clip.track):
            continue
        for name, keys in clip.property_keyframes.items():
            if name in ("scale_percent", "position_x", "position_y", "rotation_degrees") \
                    or name.startswith("effect:"):
                for key in keys[:1] + keys[1:2]:
                    mark((clip.timeline_start_us + int(key.time_us)) / 1e6, "mouvement")
        if clip.speed_percent != 100 or clip.is_freeze_frame:
            mark(clip.timeline_start_us / 1e6, "vitesse")
        for effect in clip.effects:
            mark(clip.timeline_start_us / 1e6, "effet")
    for clip in upper:
        mark(clip.timeline_start_us / 1e6, "insert")
    for clip in sounds:
        mark(clip.timeline_start_us / 1e6, "son")
    for title in timeline.title_clips:
        mark(title.timeline_start_us / 1e6, "titre")
    starts = {c.id: c.timeline_start_us for c in timeline.clips}
    for transition in getattr(timeline, "transitions", []) or []:
        at = starts.get(transition.incoming_clip_id)
        if at is not None:
            mark(at / 1e6, "transition")

    # énergie : ce qui bouge à l'image, ce qui se passe au montage, la voix
    speech_level = float(np.median(loud[talk > 0])) if np.any(talk > 0) and np.any(loud > 0) \
        else float(np.median(loud[loud > 0])) if np.any(loud > 0) else 0.0
    loud_n = np.clip(loud / (speech_level * 1.6), 0, 1) if speech_level > 0 else loud * 0
    edit_density = np.convolve(np.clip(events, 0, 2), np.ones(3) / 2.0, mode="same")
    energy = np.clip(0.45 * np.clip(motion / 0.5, 0, 1) + 0.35 * np.clip(edit_density, 0, 1)
                     + 0.20 * loud_n, 0, 1)

    plan = _Plan(goal)
    findings: list[dict] = []

    def finding(severity: float, text: str) -> None:
        findings.append({"gravite": severity, "cause": text})

    # -- 1. blancs entre les phrases -------------------------------------------------------
    gap_min = 0.35 if style in SHORT_STYLES else 0.5 if style not in CALM_STYLES else 0.9
    gaps: list[list[float]] = []
    for (a1, b1, _t1, c1), (a2, _b2, _t2, c2) in zip(words, words[1:]):
        if c1 and c1 == c2 and a2 - b1 >= gap_min and lo <= b1 and a2 <= hi:
            gaps.append([round(b1 + 0.08, 2), round(a2 - 0.08, 2)])
    # silence avant le premier mot d'un plan
    first_word: dict[str, float] = {}
    for a, _b, _t, c in words:
        first_word.setdefault(c, a)
    for clip in scope_main:
        start = clip.timeline_start_us / 1e6
        if clip.id in first_word and first_word[clip.id] - start >= max(0.6, gap_min + 0.2):
            gaps.append([round(start, 2), round(first_word[clip.id] - 0.1, 2)])
    gaps = sorted(g for g in gaps if g[1] - g[0] >= 0.2)
    dead_air = round(sum(b - a for a, b in gaps), 2)
    if gaps:
        share = dead_air / max(1.0, hi - lo)
        finding(3 + 12 * share, f"{dead_air:.1f} s de blancs entre les phrases "
                f"({len(gaps)} pause(s), {share * 100:.0f} % du passage)")
        plan.add("resserrer", 4 + min(4, dead_air * 1.5), gaps[0][0],
                 f"retirer {len(gaps)} blanc(s) entre les phrases ({dead_air:.1f} s au total)",
                 "les pauses font retomber l'énergie à chaque phrase ; on garde 0,1 s de "
                 "respiration pour que ça reste naturel",
                 {"outil": "cut_ranges", "params": {"ranges": gaps[:30]}},
                 alternatives=["remove_silences action=speed_up : accélère les blancs au lieu "
                               "de les couper (garde la continuité de l'image)"])
    elif not words:
        finding(0, "parole pas encore transcrite : les blancs entre les phrases ne sont pas "
                "mesurés (analyze_rushes transcribe=true)")

    # -- 2. rythme des plans ---------------------------------------------------------------
    lengths = [c.duration_us / 1e6 for c in scope_main]
    low, high = limits["plan_moyen"]
    average = float(np.mean(lengths)) if lengths else 0.0
    spread = float(np.std(lengths) / average) if len(lengths) >= 2 and average > 0 else 0.0
    cuts_per_min = (len(scope_main) - 1) / max(0.25, (hi - lo) / 60) if scope_main else 0.0
    if average > high and focus is None:
        finding(2 + 2 * (average - high), f"plans de {average:.1f} s en moyenne (pour "
                f"« {style} » : {low:g} à {high:g} s)")
    if len(lengths) >= 5 and spread < 0.3 and focus is None:
        finding(3, f"rythme régulier : les plans durent tous ~{average:.1f} s, l'œil s'habitue")
        plan.add("rythme", 4, None, "casser la régularité : quelques plans très courts (0,5-1 s : "
                 "réaction, détail, insert) entre des plans plus longs",
                 "un rythme métronome endort même s'il est rapide ; c'est la variation qui "
                 "donne l'impression de vitesse",
                 alternatives=["music_beats puis couper sur les temps forts",
                               "make_highlights pour trouver les moments à insérer"])

    # -- 3. temps morts (rien ne bouge, rien ne se passe) ----------------------------------
    calm_max = limits["calme_max"] if focus is None else min(limits["calme_max"], 2.5)
    dead: list[tuple[float, float]] = []
    run = 0
    for i in range(n + 1):
        quiet = i < n and events[i] == 0 and motion[i] < 0.25
        if quiet:
            run += 1
            continue
        if run >= calm_max:
            dead.append((lo + i - run, lo + i))
        run = 0
    if dead:
        total = sum(b - a for a, b in dead)
        finding(2 + 6 * total / max(1.0, hi - lo), f"{len(dead)} temps mort(s) : {total:.0f} s "
                "où l'image ne bouge pas et où le montage n'ajoute rien")

    # -- 4. plans figés : quoi mettre dedans -----------------------------------------------
    used_recipes = Counter(r for c in timeline.clips for r in c.applied_recipes)
    rotation = [k for k in PUNCH_ROTATION if used_recipes[k] == 0] + \
        sorted(PUNCH_ROTATION, key=lambda k: used_recipes[k])
    rotation_index = 0
    used_accents: list[float] = []
    peaks_all: list[float] = []
    static_count = 0
    for clip in scope_main:
        a, b = max(lo, clip.timeline_start_us / 1e6), min(hi, clip.timeline_end_us / 1e6)
        idx = [i for i in range(n) if a <= lo + i + 0.5 < b]
        if not idx:
            continue
        clip_motion = float(np.mean(motion[idx])) if measured[idx].any() else None
        animated = any(name in ("scale_percent", "position_x", "position_y")
                       for name in clip.property_keyframes) or bool(clip.applied_recipes)
        name = media[clip.media_id].filename if clip.media_id in media else "?"
        # pics : volume nettement au-dessus de la voix (rire, cri, chute), ou mot appuyé
        clip_loud = loud_n[idx]
        peaks = [lo + idx[k] + 0.5 for k in range(len(idx))
                 if clip_loud[k] >= 0.85 and clip_loud[k] == clip_loud[max(0, k - 1):k + 2].max()]
        peaks_all += peaks
        if (b - a) >= 2.5 and not animated and (clip_motion is None or clip_motion < STATIC_MOTION):
            static_count += 1
            if static_count > 6:
                continue
            accent = peaks[0] if peaks else (a + min(1.2, (b - a) / 3))
            used_accents.extend(peaks[:2])
            effect = rotation[rotation_index % len(rotation)]
            rotation_index += 1
            items = [{"effect": effect, "time": round(accent, 2)}]
            if (b - a) >= 5 and len(peaks) >= 2:
                second = rotation[rotation_index % len(rotation)]
                rotation_index += 1
                items.append({"effect": second, "time": round(peaks[1], 2)})
            push = {"outil": "animate_clip", "params": {"items": [{
                "clip_id": clip.id, "keyframes": [
                    {"time": round(a, 2), "scale": 100, "easing": "douce"},
                    {"time": round(b - 0.05, 2), "scale": 110}]}]}}
            slow = goal == "emotion" or style in CALM_STYLES
            why = ("plan fixe sans mouvement à l'image" if clip_motion is not None
                   else "plan sans zoom ni animation") + \
                  f" ({b - a:.1f} s) : un zoom sur le mot fort relance l'attention " \
                  "sans couper la phrase"
            alternatives = [
                (f"zooms de ponctuation : {effect} à {accent:.1f} s (apply_effect)" if slow else
                 f"poussée lente sur tout le plan 100 → 110 % : animate_clip clip_id={clip.id} "
                 "(émotion, tension)"),
                "auto_zoom (onglet IA) : zooms doux qui suivent le visage pendant la parole",
                f"le couper en deux à une pause et alterner 100 % / 115 % (zoom_alterne)",
            ]
            if (b - a) >= limits["plan_max"]:
                keys = _keywords(words, a, b)
                alternatives.insert(0, "illustrer ce qui est dit (insert 2-3 s sur V2) : "
                                    f"search_visuals query=« {' '.join(keys) or 'le sujet'} »"
                                    " puis add_visual")
            if slow:
                plan.add("plans_figes", 4 + min(3, (b - a) / 2), a,
                         f"« {name[:40]} » ({a:.1f}–{b:.1f} s) : poussée lente 100 → 110 %",
                         f"plan fixe de {b - a:.1f} s : un rapprochement lent et continu fait "
                         "monter la tension ou l'émotion sans casser le moment",
                         push, alternatives=alternatives)
            else:
                plan.add("plans_figes", 4 + min(3, (b - a) / 2), accent,
                         f"« {name[:40]} » ({a:.1f}–{b:.1f} s) : {effect} à {accent:.1f} s"
                         + (f" puis {items[1]['effect']} à {items[1]['time']:.1f} s"
                            if len(items) > 1 else ""),
                         why, {"outil": "apply_effect", "params": {"items": items}},
                         alternatives=alternatives)
    if static_count:
        finding(2 + static_count, f"{static_count} plan(s) figé(s) de plus de 2,5 s, sans zoom "
                "ni mouvement")

    # -- 5. réactions laissées sans ponctuation --------------------------------------------
    ponctuated = [at for at, label in marks if label in ("son", "mouvement", "effet", "insert")]
    lonely = [p for p in peaks_all if not any(abs(p - q) < 0.8 for q in ponctuated + used_accents)]
    if style not in CALM_STYLES:
        for at in lonely[:3]:
            plan.add("reactions", 3.5, at,
                     f"pic de son à {at:.1f} s (rire, cri, mot appuyé) sans rien à l'image",
                     "c'est un temps fort : un zoom brusque et un petit son le font exister",
                     {"outil": "apply_effect", "params": {"items": [
                         {"effect": "zoom_brutal", "time": round(at - 0.1, 2),
                          "with_sound": True}]}},
                     alternatives=["impact (flash + secousse) si c'est une chute",
                                   "search_sounds « vine boom » / « rire » puis add_sound",
                                   "speed_effect arret_sur_image 0,6 s + titre (moment drôle)"])

    # -- 6. accroche ------------------------------------------------------------------------
    if lo <= 0.5 and focus is None:
        first = next((a for a, _b, _t, _c in words), None)
        hook_events = [at for at, _l in marks if at <= 3.0]
        hook_energy = float(np.mean(energy[:min(3, n)]))
        weak = (first is not None and first > 1.0) or (len(hook_events) < 2 and hook_energy < 0.4)
        if weak:
            window = 3
            best = None
            if n > 8:
                scores = np.convolve(energy, np.ones(window) / window, mode="valid")
                start_index = 5
                if len(scores) > start_index:
                    best = start_index + int(np.argmax(scores[start_index:]))
            finding(4, "accroche lente : " + (f"premier mot à {first:.1f} s" if first and first > 1
                                              else "peu de choses dans les 3 premières secondes"))
            call = None
            already = any(g[0] <= 0.05 for g in gaps)
            if first is not None and first > 0.6 and not already:
                call = {"outil": "cut_ranges", "params": {"ranges": [[0.0, round(first - 0.1, 2)]]}}
            plan.add("accroche", 5, 0.0,
                     "ouvrir sur l'action : " + (f"couper le début muet (0–{first - 0.1:.1f} s)"
                                                 if call else
                                                 "le début muet part avec « resserrer » ; puis un "
                                                 "titre-question ou le moment fort à 0 s"
                                                 if already else
                                                 "un titre-question ou le moment fort à 0 s"),
                     "on décide en 1 à 3 s si on reste : la première image doit déjà raconter "
                     "quelque chose",
                     call,
                     alternatives=([f"remonter le passage le plus intense ({lo + best:.0f}–"
                                    f"{lo + best + window:.0f} s) en ouverture (teaser), puis le "
                                    "contexte"] if best is not None else [])
                     + ["add_title à 0 s : une question ou une promesse (« Il ne s'attendait "
                        "pas à ça… »)"])

    # -- 7. changements de lieu sans son ---------------------------------------------------
    sound_times = [c.timeline_start_us / 1e6 for c in sounds]
    silent_cuts = []
    for prev, nxt in zip(main, main[1:]):
        at = nxt.timeline_start_us / 1e6
        if prev.media_id != nxt.media_id and lo <= at < hi \
                and not any(abs(at - s) < 0.4 for s in sound_times):
            silent_cuts.append(round(at, 2))
    minutes = max(0.25, (hi - lo) / 60)
    if silent_cuts and style not in ("podcast_interview",):
        plan.add("sons", 2.5 + min(2, len(silent_cuts) / 2), silent_cuts[0],
                 f"{len(silent_cuts)} changement(s) de plan sans son : whoosh discret "
                 "sur les plus importants",
                 "le son porte la coupe : un passage audible donne de l'élan au changement de "
                 "lieu ou de sujet (à −14 dB, pas plus)",
                 {"outil": "search_sounds", "params": {"query": "whoosh"},
                  "ensuite": {"outil": "add_sound", "params": {"items": [
                      {"sound_id": "<id de search_sounds>", "time": round(t - 0.15, 2),
                       "volume_db": -14} for t in silent_cuts[:4]]}}})
    if len(sounds) / minutes > 10:
        finding(3, f"{len(sounds)} sons pour {hi - lo:.0f} s : trop chargé, plus rien ne ressort")

    # -- 8. action à exploiter -------------------------------------------------------------
    if style in ACTION_STYLES and measured.any():
        action = [lo + i + 0.5 for i in range(n) if motion[i] >= ACTION_MOTION
                  and (i == 0 or motion[i] >= motion[i - 1]) and (i == n - 1 or motion[i] >= motion[i + 1])]
        if action and not any(label == "vitesse" for _a, label in marks):
            at = action[0]
            plan.add("ralenti", 2.5, at, f"geste rapide à {at:.1f} s : ralenti_dramatique ou "
                     "coupe dans le mouvement",
                     "un ralenti sur UNE action (pas trois) crée un sommet ; couper pendant le "
                     "geste rend la coupe invisible",
                     {"outil": "speed_effect", "params": {"kind": "ralenti_dramatique",
                                                          "time": round(at, 2)}},
                     alternatives=["vérifie la rampe avec preview_range autour du geste"])

    # -- 9. musique, texte, sous-titres -----------------------------------------------------
    if not music and focus is None and style not in ("tuto", "podcast_interview",
                                                     "reaction_commentaire"):
        finding(3, "pas de musique : rien ne porte le rythme entre les phrases")
        plan.add("musique", 4, None, "une musique sous tout le montage, baissée sous la voix",
                 "la musique tient le tempo et l'émotion ; sans elle chaque silence s'entend",
                 {"outil": "search_audio", "params": {"query": "upbeat vlog" if goal != "emotion"
                                                      else "emotional piano",
                                                      "kind": "musique"},
                  "ensuite": {"outil": "add_music", "params": {"audio_id": "<audio_id>",
                                                               "duck": True}}},
                 alternatives=["music_beats ensuite : caler coupes et zooms sur les temps"])
    titles = [t for t in timeline.title_clips if inside(t)]
    if not titles and words and style not in CALM_STYLES:
        keys = _keywords(words, lo, hi, 4)
        if keys:
            first_key = next((a for a, _b, t, _c in words
                              if re.sub(r"[^\w'-]", "", t.casefold()) == keys[0]), lo + 1)
            plan.add("titres", 3, first_key,
                     f"mots-clés en gros à l'écran ({', '.join(keys)})",
                     "le texte donne un second rythme à l'image et garde ceux qui regardent "
                     "sans le son",
                     {"outil": "add_title", "params": {"items": [
                         {"text": keys[0].upper(), "start": round(first_key, 2),
                          "duration": 1.2}]}})
    if not project.subtitles and focus is None and style in SHORT_STYLES | {"vlog_fun",
                                                                         "storytime"}:
        plan.add("sous_titres", 3, None, "sous-titres animés (mots-clés en couleur)",
                 "en vertical, la majorité regarde sans le son : les sous-titres sont le "
                 "rythme de lecture",
                 {"outil": "make_subtitles", "params": {"style": "hormozi"}})

    # -- 10. trop d'effets / effet répété --------------------------------------------------
    total_recipes = sum(used_recipes.values())
    if total_recipes >= 5:
        key, count = used_recipes.most_common(1)[0]
        if count / total_recipes > 0.4:
            finding(2.5, f"« {key} » = {count} effets sur {total_recipes} : l'effet ne surprend "
                    "plus")
            plan.add("rythme", 3, None, f"remplacer la moitié des « {key} » par d'autres "
                     "ponctuations", "un effet répété devient du bruit de fond",
                     alternatives=["zoom_rebond, zoom_visage, secousse, flash_blanc, "
                                   "fuite_lumiere sur une coupe"])
    crossfades = len(getattr(timeline, "transitions", []) or [])
    if crossfades >= 3 and goal in ("dynamique", "retention") and style not in CALM_STYLES:
        finding(2, f"{crossfades} transitions : en montage dynamique, les fondus ralentissent")

    # -- notes ------------------------------------------------------------------------------
    def score(value: float) -> float:
        return round(float(max(0.0, min(10.0, value))), 1)

    pacing = 10.0
    if lengths and focus is None:
        if average > high:
            pacing -= min(4.0, (average - high) * 1.2)
        if len(lengths) >= 5 and spread < 0.3:
            pacing -= 1.5
    pacing -= min(4.0, dead_air / max(1.0, hi - lo) * 25)
    picture = 10.0 - min(6.0, static_count * 1.5) - (2.0 if dead else 0.0)
    if measured.any():
        picture -= max(0.0, 0.25 - float(np.mean(motion))) * 8
    sound_score = 10.0 - (3.0 if not music and style not in ("tuto", "podcast_interview")
                          else 0.0) - min(3.0, len(lonely) * 1.0) - (2.0 if len(sounds) / minutes > 10
                                                                     else 0.0)
    hook = 10.0 - (4.0 if any("accroche" in f["cause"] for f in findings) else 0.0)
    dressing = 10.0 - (2.5 if not titles else 0.0) - (2.0 if not project.subtitles
                                                      and style in SHORT_STYLES else 0.0)
    notes = {"rythme": score(pacing), "image": score(picture), "son": score(sound_score),
             "habillage": score(dressing)}
    if focus is None and lo <= 0.5:
        notes["accroche"] = score(hook)
    notes["global"] = score(sum(notes.values()) / len(notes))

    findings.sort(key=lambda f: -f["gravite"])
    causes = [f["cause"] for f in findings if f["gravite"] > 0][:6]
    infos = [f["cause"] for f in findings if f["gravite"] <= 0]

    weak_windows = []
    if n >= 4:
        smooth = np.convolve(energy, np.ones(3) / 3, mode="same")
        order = np.argsort(smooth)
        for index in order:
            at = lo + int(index)
            if smooth[index] > 0.3 or any(abs(at - w) < 3 for w in weak_windows):
                continue
            weak_windows.append(at)
            if len(weak_windows) >= 3:
                break

    target = "le clip" if focus is not None else (
        "le passage" if (start_s or end_s) else "le montage")
    lecture = (f"{target.capitalize()} : {notes['global']:.1f}/10 en dynamisme. "
               + (f"D'abord : {causes[0]}." if causes else "Rien de bloquant.")
               + (f" Ensuite : {causes[1]}." if len(causes) > 1 else ""))
    result = {
        "cible": ({"clip_id": focus.id, "media": media[focus.media_id].filename
                   if focus.media_id in media else "?"} if focus is not None else None),
        "intervalle": [round(lo, 2), round(hi, 2)],
        "style": style, "objectif": goal,
        "avis_recu": feedback or None,
        "lecture_du_monteur": lecture,
        "notes_sur_10": notes,
        "causes": causes,
        "mesures": {
            "plans": len(scope_main), "plan_moyen_s": round(average, 2),
            "plan_moyen_vise_s": [low, high],
            "coupes_par_minute": round(cuts_per_min, 1),
            "variation_des_plans": round(spread, 2),
            "blancs_entre_phrases_s": dead_air,
            "evenements_par_minute": round(len(marks) / minutes, 1),
            "sons": len([c for c in sounds if inside(c)]), "musique": bool(music),
            "titres": len(titles), "sous_titres": len(project.subtitles),
            "image_analysee": bool(measured.any()), "parole_datee": bool(words),
        },
        "par_seconde": {
            "depuis": round(lo, 2),
            "note": "un chiffre par seconde : 0 faible, 9 fort",
            "energie": _digits(energy, 1.0),
            "mouvement_image": _digits(motion, 0.6) if measured.any() else "",
            "volume": _digits(loud_n, 1.0) if np.any(loud_n) else "",
            "parole": "".join(str(int(v)) for v in talk) if words else "",
            "montage": "".join(str(int(min(9, v))) for v in events),
        },
        "moments_les_plus_plats": [round(w, 1) for w in weak_windows],
        "temps_morts": [[round(a, 1), round(b, 1)] for a, b in dead[:8]],
        "options": plan.ranked(),
        "comment_repondre": (
            "Explique le diagnostic en mots simples (2-3 phrases, les vraies causes d'abord), "
            "puis propose les options par priorité avec le pourquoi. N'applique que ce que "
            "l'utilisateur choisit (ou tout s'il te le demande), une option = un appel. Les "
            "« <…> » sont à remplir (search_sounds / search_audio d'abord). Après : "
            "preview_range sur le passage et expert_review de nouveau pour comparer les notes."),
        "principes": PRINCIPLES,
    }
    if infos:
        result["a_savoir"] = infos
    return result


class ClaudeExpert:
    """Outil ``expert_review`` : mesure les rushs manquants (tâche de fond), puis
    ``diagnose``."""

    def __init__(self, editor) -> None:
        self.editor = editor
        self.window = editor.window
        editor.handlers["expert_review"] = self.expert_review

    def expert_review(self, params: dict, reply) -> None:
        from cuvio.claude_connector import analysis
        from cuvio.claude_connector.editing import ToolError
        from cuvio.core.models import Project

        editor = self.editor
        editor.use_sequence(params)
        controller = self.window.controller
        if not controller.project.timeline.clips:
            raise ToolError("Timeline vide : rien à expertiser.")
        goal = str(params.get("goal") or "dynamique")
        if goal not in GOALS:
            raise ToolError("goal : " + ", ".join(GOALS))
        style = str(params.get("style") or "vlog_fun")
        if style not in LIMITS:
            raise ToolError("style inconnu ; styles : " + ", ".join(sorted(LIMITS)))
        clip_id = params.get("clip_id")
        timeline = controller.project.timeline
        if clip_id and not any(c.id == clip_id for c in timeline.clips):
            raise ToolError(f"clip_id inconnu : {clip_id} (get_timeline)")
        # copie du projet : la tâche de fond ne touche pas au projet ouvert
        project = Project.from_dict(controller.project.to_dict(include_sequences=False))
        used = {c.media_id for c in project.timeline.clips}
        medias = [m for mid, m in project.media.items() if mid in used and not m.is_image
                  and (m.has_video or m.has_audio) and m.is_online]
        ffmpeg = controller.export_engine.tools.ffmpeg
        reports = editor._reports

        def work(job) -> dict:
            found = {}
            for index, media in enumerate(medias, 1):
                if job.cancel.is_set():
                    break
                report = editor._report(media)
                if not report.visual_done or (media.has_audio and not report.loudness):
                    job.message = f"Je regarde et j'écoute {media.filename}…"
                    fresh = analysis.visual_report(media, ffmpeg=ffmpeg,
                                                   cancel=job.cancel.is_set)
                    fresh.speech = report.speech
                    report = fresh
                reports[media.id] = report
                found[media.id] = report
                job.progress = round(index / max(1, len(medias)) * 90)
            job.message = "Diagnostic…"
            try:
                return diagnose(project, found, style=style, goal=goal, clip_id=clip_id,
                                start_s=params.get("start"), end_s=params.get("end"),
                                feedback=str(params.get("feedback") or ""))
            except ValueError as exc:
                raise RuntimeError(str(exc)) from exc

        job = editor.jobs.start("expertise", "Expertise du montage", work)
        editor.get_job({"job_id": job.id, "wait": 45}, reply)


__all__ = ["ClaudeExpert", "diagnose", "timeline_words", "GOALS", "PRINCIPLES"]
