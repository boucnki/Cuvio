"""Personnes dans les sous-titres (V0.13.3).

Fonctions sans interface : appliquer le résultat de la reconnaissance des
voix aux sous-titres (un sous-titre ne mélange jamais deux personnes),
garder les noms donnés par l'utilisateur d'une reconnaissance à l'autre,
colorer le texte par personne, suivre les autres langues.
"""

from __future__ import annotations

import re
from uuid import uuid4

from cuvio.core.models import SPEAKER_COLORS, Speaker, SubtitleCue

Owner = tuple[int, int]   # (sous-titre, mot ; -1 = tout le sous-titre)


def detection_units(cues: list[SubtitleCue]) -> tuple[list[tuple[int, int]], list[str], list[Owner]]:
    """Mots (temps de Whisper), ou sous-titre entier s'il n'a pas ses mots."""

    units: list[tuple[int, int]] = []
    texts: list[str] = []
    owners: list[Owner] = []
    for cue_index, cue in enumerate(cues):
        if cue.words_match_text():
            for word_index, word in enumerate(cue.words):
                units.append((word.start_us, word.end_us))
                texts.append(word.text)
                owners.append((cue_index, word_index))
        else:
            units.append((cue.start_us, cue.end_us))
            texts.append(cue.text)
            owners.append((cue_index, -1))
    return units, texts, owners


def _next_id(used: set[str]) -> str:
    number = 1
    while f"p{number}" in used:
        number += 1
    return f"p{number}"


def _label_names(cues, owners, unit_speakers, units, existing: list[Speaker]) -> dict[int, Speaker]:
    """Étiquette de la reconnaissance → personne (ancienne si elle correspond)."""

    known = {speaker.id: speaker for speaker in existing}
    overlap: dict[tuple[int, str], int] = {}
    first_seen: dict[int, int] = {}
    for (cue_index, _word), label, (start, end) in zip(owners, unit_speakers, units):
        if label < 0:
            continue
        first_seen.setdefault(label, start)
        previous = cues[cue_index].speaker
        if previous in known:
            key = (label, previous)
            overlap[key] = overlap.get(key, 0) + max(1, end - start)
    mapping: dict[int, Speaker] = {}
    taken: set[str] = set()
    for (label, speaker_id), _amount in sorted(overlap.items(), key=lambda item: -item[1]):
        if label in mapping or speaker_id in taken:
            continue
        mapping[label] = known[speaker_id]
        taken.add(speaker_id)
    used_ids = set(known)
    used_colors = {speaker.color for speaker in mapping.values()}
    used_names = {speaker.name for speaker in mapping.values()}
    for label in sorted(first_seen, key=first_seen.get):
        if label in mapping:
            continue
        speaker_id = _next_id(used_ids)
        used_ids.add(speaker_id)
        color = next((c for c in SPEAKER_COLORS if c not in used_colors), SPEAKER_COLORS[0])
        used_colors.add(color)
        number = len(mapping) + 1
        while f"Personne {number}" in used_names:
            number += 1
        name = f"Personne {number}"
        used_names.add(name)
        mapping[label] = Speaker(speaker_id, name, color)
    return mapping


def apply_detection(
    cues: list[SubtitleCue],
    owners: list[Owner],
    unit_speakers: list[int],
    units: list[tuple[int, int]],
    *,
    existing: list[Speaker],
    max_lines: int = 2,
) -> tuple[list[SubtitleCue], list[Speaker]]:
    """Nouveaux sous-titres (coupés aux changements de personne) et personnes."""

    from cuvio.services.transcription_service import _caption_text, _join_tokens

    mapping = _label_names(cues, owners, unit_speakers, units, existing)
    per_cue: dict[int, list[tuple[int, int, int]]] = {}
    for (cue_index, word_index), label, (start, end) in zip(owners, unit_speakers, units):
        per_cue.setdefault(cue_index, []).append((word_index, label, max(1, end - start)))
    result: list[SubtitleCue] = []
    for cue_index, cue in enumerate(cues):
        items = per_cue.get(cue_index, [])
        if not items:
            result.append(cue)
            continue
        if items[0][0] < 0:                      # sous-titre sans ses mots
            label = items[0][1]
            speaker = mapping[label].id if label in mapping else cue.speaker
            result.append(SubtitleCue(
                id=cue.id, start_us=cue.start_us, end_us=cue.end_us, text=cue.text,
                words=list(cue.words), look=dict(cue.look), speaker=speaker))
            continue
        labels = [label for _word, label, _length in sorted(items)]
        # Mot inconnu : la personne du mot d'avant (ou d'après).
        for index in range(len(labels)):
            if labels[index] < 0 and index > 0:
                labels[index] = labels[index - 1]
        for index in range(len(labels) - 2, -1, -1):
            if labels[index] < 0:
                labels[index] = labels[index + 1]
        runs: list[tuple[int, int, int]] = []   # (début, fin exclue, étiquette)
        for index, label in enumerate(labels):
            if runs and runs[-1][2] == label:
                runs[-1] = (runs[-1][0], index + 1, label)
            else:
                runs.append((index, index + 1, label))
        for position, (first, last, label) in enumerate(runs):
            words = cue.words[first:last]
            start = cue.start_us if position == 0 else words[0].start_us
            end = cue.end_us if position == len(runs) - 1 else cue.words[runs[position + 1][0]].start_us
            speaker = mapping[label].id if label in mapping else cue.speaker
            if len(runs) == 1:
                result.append(SubtitleCue(
                    id=cue.id, start_us=cue.start_us, end_us=cue.end_us, text=cue.text,
                    words=list(cue.words), look=dict(cue.look), speaker=speaker))
                continue
            result.append(SubtitleCue(
                id=cue.id if position == 0 else str(uuid4()),
                start_us=start, end_us=max(start + 1_000, end),
                text=_caption_text(_join_tokens(w.text for w in words), max_lines),
                words=list(words), look=dict(cue.look), speaker=speaker))
    used = {cue.speaker for cue in result if cue.speaker}
    order: list[str] = []
    for cue in sorted(result, key=lambda c: c.start_us):
        if cue.speaker in used and cue.speaker not in order:
            order.append(cue.speaker)
    by_id = {speaker.id: speaker for speaker in mapping.values()}
    by_id.update({speaker.id: speaker for speaker in existing if speaker.id not in by_id})
    speakers = [by_id[speaker_id] for speaker_id in order if speaker_id in by_id]
    return result, _renumbered(speakers)


_DEFAULT_NAME = re.compile(r"^Personne \d+$")


def _renumbered(speakers: list[Speaker]) -> list[Speaker]:
    """« Personne 1, 2… » dans l'ordre d'apparition (V0.13.4).

    Après une nouvelle reconnaissance, les noms par défaut gardaient leur
    ancien numéro (« Personne 1 » et « Personne 4 » pour deux personnes).
    Les noms donnés à la main ne changent pas.
    """

    custom = {speaker.name for speaker in speakers if not _DEFAULT_NAME.match(speaker.name)}
    number = 0
    result = []
    for speaker in speakers:
        if _DEFAULT_NAME.match(speaker.name):
            number += 1
            while f"Personne {number}" in custom:
                number += 1
            speaker = Speaker(speaker.id, f"Personne {number}", speaker.color)
        result.append(speaker)
    return result


def speaking_time(cues: list[SubtitleCue]) -> dict[str, int]:
    totals: dict[str, int] = {}
    for cue in cues:
        if cue.speaker:
            spoken = sum(w.end_us - w.start_us for w in cue.words) if cue.words \
                else cue.end_us - cue.start_us
            totals[cue.speaker] = totals.get(cue.speaker, 0) + spoken
    return totals


def colorized(cues: list[SubtitleCue], speakers: list[Speaker], enabled: bool) -> list[SubtitleCue]:
    """Couleur du texte de chaque sous-titre = couleur de sa personne.

    Désactivé : la couleur posée par une personne est retirée (une couleur
    choisie à la main pour un sous-titre, différente, reste)."""

    colors = {speaker.id: list(speaker.rgba) for speaker in speakers}
    palette = [list(Speaker("x", "x", value).rgba) for value in SPEAKER_COLORS]
    palette += list(colors.values())
    result = []
    for cue in cues:
        look = {key: (dict(value) if isinstance(value, dict) else value)
                for key, value in cue.look.items()}
        style = dict(look.get("style") or {})
        current = style.get("fill_rgba")
        if enabled and cue.speaker in colors:
            style["fill_rgba"] = colors[cue.speaker]
        elif current is not None and [round(float(v), 3) for v in current] in [
                [round(v, 3) for v in color] for color in palette]:
            style.pop("fill_rgba", None)
        if style:
            look["style"] = style
        else:
            look.pop("style", None)
        if look == cue.look:
            result.append(cue)
        else:
            result.append(SubtitleCue(
                id=cue.id, start_us=cue.start_us, end_us=cue.end_us, text=cue.text,
                words=list(cue.words), look=look, speaker=cue.speaker))
    return result


def follow_speakers(target: list[SubtitleCue], source: list[SubtitleCue]) -> list[SubtitleCue]:
    """Autre langue (mêmes temps) : chaque sous-titre prend la personne qui
    parle le plus longtemps pendant lui dans la piste d'origine."""

    result = []
    for cue in target:
        best, best_overlap = cue.speaker, 0
        for other in source:
            if not other.speaker:
                continue
            overlap = min(cue.end_us, other.end_us) - max(cue.start_us, other.start_us)
            if overlap > best_overlap:
                best, best_overlap = other.speaker, overlap
        if best == cue.speaker:
            result.append(cue)
        else:
            result.append(SubtitleCue(
                id=cue.id, start_us=cue.start_us, end_us=cue.end_us, text=cue.text,
                words=list(cue.words), look=dict(cue.look), speaker=best))
    return result


def with_speaker(cues: list[SubtitleCue], cue_ids: set[str], speaker_id: str) -> list[SubtitleCue]:
    return [
        SubtitleCue(id=cue.id, start_us=cue.start_us, end_us=cue.end_us, text=cue.text,
                    words=list(cue.words), look=dict(cue.look), speaker=speaker_id)
        if cue.id in cue_ids else cue
        for cue in cues
    ]


def replaced_speaker(cues: list[SubtitleCue], old: str, new: str) -> list[SubtitleCue]:
    return with_speaker(cues, {cue.id for cue in cues if cue.speaker == old}, new)


# -- Dialogues (V1.11.0) -------------------------------------------------------
DIALOGUE_DASH = "–"
DIALOGUE_MAX_GAP_US = 600_000
DIALOGUE_MAX_WORDS = 8
DIALOGUE_MAX_SPAN_US = 6_000_000
OVERLAP_MAX_SPAN_US = 8_000_000


def is_dialogue(cue: SubtitleCue) -> bool:
    lines = [line.strip() for line in cue.text.split("\n") if line.strip()]
    return len(lines) >= 2 and all(line.startswith(DIALOGUE_DASH) for line in lines)


def overlapped_ranges(units: list[tuple[int, int]], overlap: list[bool]) -> list[tuple[int, int]]:
    return [(int(a), int(b)) for (a, b), flag in zip(units, overlap or []) if flag]


def _touches(cue: SubtitleCue, ranges: list[tuple[int, int]]) -> bool:
    return any(a < cue.end_us and b > cue.start_us for a, b in ranges)


def _one_line(text: str) -> str:
    return " ".join(str(text).replace("\n", " ").split())


def dialogue_cues(cues: list[SubtitleCue], *, overlaps: list[tuple[int, int]] | None = None,
                  max_gap_us: int = DIALOGUE_MAX_GAP_US, max_words: int = DIALOGUE_MAX_WORDS,
                  max_span_us: int = DIALOGUE_MAX_SPAN_US) -> list[SubtitleCue]:
    """Deux personnes qui se répondent vite, ou qui parlent en même temps : un seul
    sous-titre, une ligne chacune précédée d'un tiret (« – Tu viens ? / – J'arrive. »).

    Comme à la télévision : la réplique courte n'est plus perdue (affichée 0,4 s) et
    on lit les deux voix ensemble quand elles se superposent."""

    from cuvio.core.models import SubtitleWord

    ordered = sorted(cues, key=lambda cue: (cue.start_us, cue.end_us))
    overlaps = list(overlaps or [])
    result: list[SubtitleCue] = []
    index = 0
    while index < len(ordered):
        first = ordered[index]
        second = ordered[index + 1] if index + 1 < len(ordered) else None
        if second is None or not first.speaker or not second.speaker \
                or first.speaker == second.speaker or is_dialogue(first) or is_dialogue(second):
            result.append(first)
            index += 1
            continue
        together = _touches(first, overlaps) or _touches(second, overlaps) \
            or second.start_us < first.end_us
        short = (len(first.text.split()) <= max_words and len(second.text.split()) <= max_words
                 and second.start_us - first.end_us <= max_gap_us
                 and second.end_us - first.start_us <= max_span_us)
        if not (short or (together and second.end_us - first.start_us <= OVERLAP_MAX_SPAN_US)):
            result.append(first)
            index += 1
            continue
        text = (f"{DIALOGUE_DASH} {_one_line(first.text)}\n"
                f"{DIALOGUE_DASH} {_one_line(second.text)}")
        words: list[SubtitleWord] = []
        if first.words_match_text() and second.words_match_text():
            for cue in (first, second):
                start = cue.words[0].start_us
                words.append(SubtitleWord(DIALOGUE_DASH, start, start + 1_000))
                words.extend(cue.words)
        look = {key: (dict(value) if isinstance(value, dict) else value)
                for key, value in first.look.items()}
        style = dict(look.get("style") or {})
        style.pop("fill_rgba", None)          # deux personnes : pas la couleur d'une seule
        if style:
            look["style"] = style
        else:
            look.pop("style", None)
        result.append(SubtitleCue(
            id=first.id, start_us=first.start_us, end_us=max(first.end_us, second.end_us),
            text=text, words=words, look=look, speaker=""))
        index += 2
    return result


__all__ = [
    "DIALOGUE_DASH",
    "apply_detection",
    "dialogue_cues",
    "is_dialogue",
    "overlapped_ranges",
    "colorized",
    "detection_units",
    "follow_speakers",
    "replaced_speaker",
    "speaking_time",
    "with_speaker",
]
