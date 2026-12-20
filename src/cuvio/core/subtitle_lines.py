"""Retours à la ligne d'un sous-titre (V0.13.8).

Un retour à la ligne choisi à la main est un « \\n » dans le texte : la mise en
page le respecte (une ligne trop large est seulement recoupée, équilibrée).
Sans « \\n », Cuvio coupe lui-même, en lignes équilibrées.
"""

from __future__ import annotations

import re

_WORD = re.compile(r"\S+")


def word_spans(text: str) -> list[tuple[int, int]]:
    """Début et fin (dans ``text``) de chaque mot."""

    return [(m.start(), m.end()) for m in _WORD.finditer(text)]


def word_index_at(text: str, position: int) -> int | None:
    """Le mot sous le curseur ; entre deux mots, le suivant (sinon le dernier)."""

    spans = word_spans(text)
    if not spans:
        return None
    position = max(0, min(len(text), int(position)))
    for index, (start, end) in enumerate(spans):
        if position <= end:
            return index
    return len(spans) - 1


def _gap_before(text: str, index: int) -> tuple[int, int]:
    spans = word_spans(text)
    start = spans[index][0]
    previous_end = spans[index - 1][1]
    return previous_end, start


def starts_line(text: str, index: int) -> bool:
    if index <= 0:
        return False
    first, last = _gap_before(text, index)
    return "\n" in text[first:last]


def break_before(text: str, index: int) -> str:
    """Le mot ``index`` commence une nouvelle ligne (et ceux qui le suivent)."""

    spans = word_spans(text)
    if not 0 < index < len(spans) or starts_line(text, index):
        return text
    first, last = _gap_before(text, index)
    return text[:first] + "\n" + text[last:]


def join_before(text: str, index: int) -> str:
    """Le mot ``index`` revient à la fin de la ligne du dessus."""

    spans = word_spans(text)
    if not 0 < index < len(spans) or not starts_line(text, index):
        return text
    first, last = _gap_before(text, index)
    return text[:first] + " " + text[last:]


def without_breaks(text: str) -> str:
    """Retire tous les retours à la ligne : Cuvio équilibre les lignes."""

    return " ".join(text.split())


def move_break(text: str, index: int, direction: int) -> str:
    """Déplace d'un mot le retour à la ligne qui touche le mot ``index``.

    ``direction`` > 0 : le mot descend d'une ligne (il commence la ligne du
    dessous) ; < 0 : le mot monte à la fin de la ligne du dessus.
    """

    if direction > 0:
        return break_before(text, index)
    return join_before(text, index)


def _runs(flags) -> list[tuple[int, int]]:
    runs: list[tuple[int, int]] = []
    start = None
    for index, value in enumerate(flags):
        if value and start is None:
            start = index
        elif not value and start is not None:
            runs.append((start, index))
            start = None
    if start is not None:
        runs.append((start, len(flags)))
    return runs


def word_boxes_from_alpha(alpha, count: int, threshold: int = 48):
    result = word_boxes_and_lines(alpha, count, threshold)
    return None if result is None else result[0]


def word_boxes_and_lines(alpha, count: int, threshold: int = 48):
    """Boîte de chaque mot d'une image de sous-titre (V0.13.9).

    ``alpha`` : tableau (hauteur, largeur) de l'opacité 0-255. Les lignes sont
    les bandes horizontales d'encre (les accents isolés rejoignent leur
    ligne) ; les mots, les morceaux séparés par les ``count - lignes`` plus
    grands espaces. Renvoie [(x0, y0, x1, y1), …] dans l'ordre de lecture,
    ou ``None`` si l'image ne se découpe pas en ``count`` mots (fond derrière
    toute la ligne, mots qui se touchent…).
    """

    import numpy as np

    if count <= 0:
        return None
    mask = np.asarray(alpha) >= threshold
    if not mask.any():
        return None
    bands = _runs(mask.any(axis=1))
    heights = [end - start for start, end in bands]
    tall = max(heights)
    reference = float(np.median([h for h in heights if h >= tall * 0.5]))
    # Accents, points et petits morceaux : rattachés à la bande la plus proche.
    changed = True
    while changed and len(bands) > 1:
        changed = False
        for index, (start, end) in enumerate(bands):
            if end - start >= reference * 0.45:
                continue
            gap_before = start - bands[index - 1][1] if index > 0 else 1 << 30
            gap_after = bands[index + 1][0] - end if index + 1 < len(bands) else 1 << 30
            other = index - 1 if gap_before <= gap_after else index + 1
            lo, hi = sorted((index, other))
            bands[lo:hi + 1] = [(bands[lo][0], bands[hi][1])]
            changed = True
            break
    if count < len(bands):
        return None
    pieces = []      # par bande : morceaux d'encre (x0, x1)
    gaps = []        # (largeur, bande, position du morceau qui suit)
    for band_index, (top, bottom) in enumerate(bands):
        runs = _runs(mask[top:bottom].any(axis=0))
        pieces.append(runs)
        for position in range(1, len(runs)):
            gaps.append((runs[position][0] - runs[position - 1][1], band_index, position))
    needed = count - len(bands)
    if needed > len(gaps):
        return None
    chosen = sorted(gaps, key=lambda gap: -gap[0])[:needed]
    if needed and chosen and chosen[-1][0] <= 0:
        return None
    cuts = {(band, position) for _width, band, position in chosen}
    boxes = []
    lines_of = []
    for band_index, (top, bottom) in enumerate(bands):
        runs = pieces[band_index]
        first = 0
        for position in range(1, len(runs) + 1):
            if position == len(runs) or (band_index, position) in cuts:
                x0, x1 = runs[first][0], runs[position - 1][1]
                rows = np.nonzero(mask[top:bottom, x0:x1].any(axis=1))[0]
                y0 = top + int(rows[0]) if len(rows) else top
                y1 = top + int(rows[-1]) + 1 if len(rows) else bottom
                boxes.append((int(x0), int(y0), int(x1), int(y1)))
                lines_of.append(band_index)
                first = position
    if len(boxes) != count:
        return None
    return boxes, lines_of, bands


# -- Ponctuation (V0.13.10) --------------------------------------------------

_PUNCT = ".,;:\u2026"
_CLOSERS = "\u00bb\"\u201d)]*"
_TRAILING = re.compile(rf"[{re.escape(_PUNCT)}]+(?=[{re.escape(_CLOSERS)}]*$)")
_LEADING = re.compile(rf"^([\u00ab\"\u201c(\[*]*)[{re.escape(_PUNCT)}]+")


_STRONG = "?!\u00bf\u00a1"
_STRONG_TRAILING = re.compile(rf"[{re.escape(_PUNCT + _STRONG)}]+(?=[{re.escape(_CLOSERS)}]*$)")
_STRONG_LEADING = re.compile(rf"^([\u00ab\"\u201c(\[*]*)[{re.escape(_PUNCT + _STRONG)}]+")


def strip_word_punctuation(word: str, strong: bool = False) -> str:
    """Le mot sans virgule, point, point-virgule, deux-points ni « … » à ses bords.

    « 3,5 » ou « site.com » ne changent pas (rien au bord) ; « ? » et « ! »
    restent (ils portent le ton). Un mot qui ne serait que ponctuation est gardé
    tel quel : les mots du sous-titre ne changent jamais de nombre.
    """

    if strong:
        # V1.11.0 : « Aucune ponctuation » : « ? » et « ! » partent aussi, même seuls
        # (« viens ? » en français) : le mot devient vide et n'est plus affiché.
        value = _STRONG_TRAILING.sub("", word)
        value = _STRONG_LEADING.sub(r"\1", value)
        if not any(ch.isalnum() for ch in value) and not any(ch.isalnum() for ch in word):
            stripped = word.strip(_PUNCT + _STRONG + " ")
            return "" if not stripped.strip("*") else word
        return value if value.strip("*") else word
    else:
        value = _TRAILING.sub("", word)
        value = _LEADING.sub(r"\1", value)
    return value if value.strip("*") else word


def strip_punctuation(text: str, strong: bool = False) -> str:
    """``text`` sans ponctuation faible ; retours à la ligne et mots conservés."""

    result = "\n".join(
        " ".join(part for part in (strip_word_punctuation(word, strong)
                                   for word in line.split(" ")) if part or not strong)
        for line in str(text).split("\n")
    )
    return result if result.strip() else str(text)


# -- Lignes telles qu'elles s'affichent (V0.13.10) ---------------------------

def lines_from_text(text: str) -> list[list[int]]:
    """Lignes d'après les retours à la ligne du texte seulement (indices de mots)."""

    lines: list[list[int]] = []
    cursor = 0
    for source in str(text).split("\n"):
        count = len(source.split())
        if count:
            lines.append(list(range(cursor, cursor + count)))
            cursor += count
    return lines


def lines_from_boxes(boxes) -> list[list[int]]:
    """Lignes d'après la position des mots dans l'image (x0, y0, x1, y1) : un
    mot commence une nouvelle ligne s'il est plus bas que le précédent et qu'il
    démarre plus à gauche que la fin de celui-ci."""

    lines: list[list[int]] = []
    previous = None
    for index, (x0, y0, x1, y1) in enumerate(boxes):
        if previous is not None:
            px0, py0, px1, py1 = previous
            height = max(1.0, max(y1 - y0, py1 - py0))
            lower = (y0 + y1) / 2.0 > (py0 + py1) / 2.0 + 0.55 * height
            if lower and x0 < px1:
                lines.append([])
        if not lines:
            lines.append([])
        lines[-1].append(index)
        previous = (x0, y0, x1, y1)
    return lines


def text_from_lines(text: str, lines: list[list[int]]) -> str:
    """Le texte (mots et marques « * » conservés) écrit ligne par ligne."""

    words = str(text).split()
    return "\n".join(" ".join(words[i] for i in line) for line in lines if line)


def move_word(lines: list[list[int]], index: int, direction: int) -> list[list[int]] | None:
    """Déplace le mot ``index`` d'une ligne, sur les lignes réellement affichées.

    Les mots gardent leur ordre : seul un retour à la ligne se décale.
    ``direction`` > 0 (vers le bas) : le mot et ceux qui le suivent sur sa ligne
    passent en tête de la ligne du dessous (qui est créée s'il n'y en a pas).
    ``direction`` < 0 (vers le haut) : le mot et ceux qui le précèdent sur sa
    ligne passent à la fin de la ligne du dessus. ``None`` si rien ne bouge.
    """

    layout = [list(line) for line in lines if line]
    position = next(((n, line.index(index)) for n, line in enumerate(layout)
                     if index in line), None)
    if position is None:
        return None
    n, place = position
    line = layout[n]
    if direction > 0:
        moved, rest = line[place:], line[:place]
        if n + 1 < len(layout):
            layout[n + 1] = moved + layout[n + 1]
            layout[n] = rest
        elif rest:
            layout[n] = rest
            layout.append(moved)
        else:
            return None
    else:
        if n == 0:
            return None
        moved, rest = line[: place + 1], line[place + 1:]
        layout[n - 1] = layout[n - 1] + moved
        layout[n] = rest
    return [line for line in layout if line]


__all__ = [
    "word_boxes_and_lines",
    "word_boxes_from_alpha",
    "break_before", "join_before", "move_break", "starts_line",
    "without_breaks", "word_index_at", "word_spans",
    "lines_from_boxes", "lines_from_text", "move_word", "strip_punctuation",
    "strip_word_punctuation", "text_from_lines",
]
