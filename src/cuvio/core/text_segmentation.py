from __future__ import annotations

import unicodedata


def split_graphemes(text: str) -> list[str]:
    """Small dependency-free Unicode grapheme segmenter for title animation.

    It keeps combining marks, variation selectors, skin-tone modifiers,
    regional-indicator pairs and ZWJ emoji sequences attached to their base.
    """

    clusters: list[str] = []
    regional_count = 0
    join_next = False
    for char in str(text):
        code = ord(char)
        combining = bool(unicodedata.combining(char))
        variation = 0xFE00 <= code <= 0xFE0F or 0xE0100 <= code <= 0xE01EF
        modifier = 0x1F3FB <= code <= 0x1F3FF
        regional = 0x1F1E6 <= code <= 0x1F1FF
        if not clusters:
            clusters.append(char)
        elif combining or variation or modifier or code == 0x200D or join_next:
            clusters[-1] += char
        elif regional and regional_count % 2 == 1:
            clusters[-1] += char
        else:
            clusters.append(char)
        if code == 0x200D:
            join_next = True
        else:
            join_next = False
        regional_count = regional_count + 1 if regional else 0
    return clusters


def word_grapheme_spans(text: str) -> list[tuple[int, int]]:
    clusters = split_graphemes(text)
    spans: list[tuple[int, int]] = []
    start: int | None = None
    for index, cluster in enumerate(clusters):
        whitespace = cluster.isspace()
        if not whitespace and start is None:
            start = index
        elif whitespace and start is not None:
            spans.append((start, index))
            start = None
    if start is not None:
        spans.append((start, len(clusters)))
    return spans
