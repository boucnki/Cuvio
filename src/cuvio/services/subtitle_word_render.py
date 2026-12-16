"""Word-by-word subtitle images (V0.4.8.4).

The native renderer draws one style for a whole text: it has no per-word
colours.  Every word effect is therefore built from complete renders of the
caption that share EXACTLY the same geometry:

* ``base``   — the caption with its style (what « none » shows);
* variants   — the same style with another fill colour (accent, grey…);
* ``probe``  — white text with every effect made invisible but still
  reserved (alpha 1/4096), so its canvas, margins and glyph positions are
  identical to ``base``.  Its ink tells where each word is.

Each state image is a per-word mix of those renders (plus a drawn pill for
karaoke).  Monitor and export use the same PNG, so they stay identical.
"""
from __future__ import annotations

import json
import threading
from collections import OrderedDict
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from cuvio.core.models import ProjectSettings, TitleClip
from cuvio.core.text_segmentation import split_graphemes

INVISIBLE_ALPHA = 1.0 / 4096.0
_EFFECT_COLOR_FIELDS = (
    "outline_rgba", "shadow_rgba", "background_rgba", "extrusion_rgba",
    "glow_rgba", "secondary_outline_rgba", "decoration_line_rgba",
)
_INK_THRESHOLD = 40


@dataclass(frozen=True)
class WordBox:
    line: int
    ink: tuple[int, int, int, int]      # x0, y0, x1, y1 (exclusive)
    region: tuple[int, int, int, int]   # x0, y0, x1, y1 owned by the word


@dataclass(frozen=True)
class CaptionGeometry:
    width: int
    height: int
    words: tuple[WordBox, ...]
    # Column profile of each word (for typewriter letter boundaries).
    letter_edges: tuple[tuple[int, ...], ...]


class _RenderMemo:
    """Small LRU of full renders shared by the states of one caption."""

    def __init__(self, capacity: int = 10) -> None:
        self.capacity = capacity
        self._items: OrderedDict[str, Any] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: str, factory):
        with self._lock:
            if key in self._items:
                self._items.move_to_end(key)
                return self._items[key]
        value = factory()
        with self._lock:
            self._items[key] = value
            self._items.move_to_end(key)
            while len(self._items) > self.capacity:
                self._items.popitem(last=False)
        return value


# Renders shared by the states of the captions being prepared in parallel
# (V0.4.9.1: 24 instead of 10, the export composes several captions at once).
_MEMO = _RenderMemo(capacity=24)
_GEOMETRY = _RenderMemo(capacity=64)


def _plain(title: TitleClip, style=None) -> TitleClip:
    return TitleClip(
        id="subtitle-word-render",
        text=title.text,
        timeline_start_us=0,
        duration_us=max(1_000, title.duration_us),
        track=0,
        style=deepcopy(style if style is not None else title.style),
    )


def _render_key(renderer, title: TitleClip, settings: ProjectSettings) -> str:
    return json.dumps(
        [
            getattr(renderer, "identity", ""),
            settings.width,
            settings.height,
            title.text,
            title.style.to_dict(),
        ],
        sort_keys=True,
        ensure_ascii=False,
    )


def _render(renderer, title: TitleClip, settings: ProjectSettings):
    key = _render_key(renderer, title, settings)
    return _MEMO.get(key, lambda: renderer.render(title, settings))


def _with_fill(title: TitleClip, rgba) -> TitleClip:
    style = deepcopy(title.style)
    style.fill_rgba = tuple(float(v) for v in rgba)
    style.fill_gradient_enabled = False
    return _plain(title, style)


def probe_clip(title: TitleClip) -> TitleClip:
    style = deepcopy(title.style)
    for name in _EFFECT_COLOR_FIELDS:
        red, green, blue, alpha = getattr(style, name)
        if alpha > 0.0:
            setattr(style, name, (red, green, blue, INVISIBLE_ALPHA))
    style.fill_rgba = (1.0, 1.0, 1.0, 1.0)
    style.fill_gradient_enabled = False
    return _plain(title, style)


def _array(texture):
    import numpy as np

    return np.frombuffer(texture.bgra_premultiplied, dtype=np.uint8)[
        : texture.width * texture.height * 4
    ].reshape(texture.height, texture.width, 4)


def _runs(mask) -> list[tuple[int, int]]:
    runs: list[tuple[int, int]] = []
    start = None
    for index, value in enumerate(mask):
        if value and start is None:
            start = index
        elif not value and start is not None:
            runs.append((start, index))
            start = None
    if start is not None:
        runs.append((start, len(mask)))
    return runs


def _group_runs(runs, groups: int) -> list[tuple[int, int]]:
    """Merge ink runs into ``groups`` clusters split at the widest gaps."""

    if groups <= 1 or len(runs) <= 1:
        return [(runs[0][0], runs[-1][1])] if runs else []
    if len(runs) < groups:
        return []
    gaps = sorted(
        range(1, len(runs)),
        key=lambda index: runs[index][0] - runs[index - 1][1],
        reverse=True,
    )[: groups - 1]
    cuts = sorted(gaps)
    clusters, begin = [], 0
    for cut in [*cuts, len(runs)]:
        clusters.append((runs[begin][0], runs[cut - 1][1]))
        begin = cut
    return clusters


def _display_lines(title: TitleClip) -> list[list[str]]:
    text = title.text
    case = title.style.text_case
    if case == "uppercase":
        text = text.upper()
    elif case == "lowercase":
        text = text.lower()
    return [line.split() for line in text.split("\n") if line.split()]


def caption_geometry(probe_texture, title: TitleClip) -> CaptionGeometry | None:
    """Word boxes measured on the probe render (exact native layout)."""

    import numpy as np

    alpha = _array(probe_texture)[:, :, 3]
    width, height = probe_texture.width, probe_texture.height
    lines = _display_lines(title)
    if not lines:
        return None
    ink = alpha > _INK_THRESHOLD
    row_runs = _runs(ink.any(axis=1))
    if not row_runs:
        return None
    # V0.13.9 : le texte a été coupé automatiquement en plus de lignes que
    # son « \n » (sous-titre trop large) : les mots sont retrouvés ligne par
    # ligne (avant, toute l'image comptait pour une ligne : surlignage et
    # pastille du karaoké à cheval sur deux lignes).
    automatic = _wrapped_geometry(alpha, ink, lines, width, height)
    if automatic is not None:
        return automatic
    bands = _group_runs(row_runs, len(lines))
    if len(bands) != len(lines):
        # Lines touching each other (or an automatic wrap): even split.
        top, bottom = row_runs[0][0], row_runs[-1][1]
        step = (bottom - top) / len(lines)
        bands = [
            (round(top + step * index), round(top + step * (index + 1)))
            for index in range(len(lines))
        ]
    band_limits = [0]
    for (_a, end), (start, _b) in zip(bands, bands[1:]):
        band_limits.append((end + start) // 2)
    band_limits.append(height)

    boxes: list[WordBox] = []
    edges: list[tuple[int, ...]] = []
    for line_index, (words, (y0, y1)) in enumerate(zip(lines, bands)):
        columns = ink[y0:y1].any(axis=0)
        column_runs = _runs(columns)
        if not column_runs:
            return None
        clusters = _group_runs(column_runs, len(words))
        if len(clusters) != len(words):
            # Not enough visible gaps: share the line ink by character count.
            left, right = column_runs[0][0], column_runs[-1][1]
            lengths = [len(word) + (1 if index else 0) for index, word in enumerate(words)]
            total = max(1, sum(lengths))
            clusters, cursor = [], float(left)
            for index, length in enumerate(lengths):
                span = (right - left) * length / total
                begin = cursor + (span * (1 / length) if index else 0.0)
                clusters.append((round(begin), round(cursor + span)))
                cursor += span
        region_top, region_bottom = band_limits[line_index], band_limits[line_index + 1]
        for word_index, (x0, x1) in enumerate(clusters):
            left = 0 if word_index == 0 else (clusters[word_index - 1][1] + x0) // 2
            right = (
                width
                if word_index == len(clusters) - 1
                else (x1 + clusters[word_index + 1][0]) // 2
            )
            boxes.append(
                WordBox(
                    line_index,
                    (int(x0), int(y0), int(x1), int(y1)),
                    (int(left), int(region_top), int(right), int(region_bottom)),
                )
            )
            edges.append(
                _letter_edges(ink[y0:y1, x0:x1], words[word_index], int(x0))
            )
    return CaptionGeometry(width, height, tuple(boxes), tuple(edges))


def _wrapped_geometry(alpha, ink, lines, width: int, height: int) -> CaptionGeometry | None:
    from cuvio.core.subtitle_lines import word_boxes_and_lines

    words = [word for line in lines for word in line]
    found = word_boxes_and_lines(alpha, len(words), threshold=_INK_THRESHOLD + 1)
    if found is None:
        return None
    boxes, lines_of, bands = found
    if len(bands) <= len(lines):
        return None
    limits = [0]
    for (_a, end), (start, _b) in zip(bands, bands[1:]):
        limits.append((end + start) // 2)
    limits.append(height)
    result: list[WordBox] = []
    edges: list[tuple[int, ...]] = []
    for index, (x0, y0, x1, y1) in enumerate(boxes):
        line = lines_of[index]
        previous = index > 0 and lines_of[index - 1] == line
        following = index + 1 < len(boxes) and lines_of[index + 1] == line
        left = (boxes[index - 1][2] + x0) // 2 if previous else 0
        right = (x1 + boxes[index + 1][0]) // 2 if following else width
        result.append(WordBox(line, (x0, y0, x1, y1),
                              (left, limits[line], right, limits[line + 1])))
        edges.append(_letter_edges(ink[y0:y1, x0:x1], words[index], int(x0)))
    return CaptionGeometry(width, height, tuple(result), tuple(edges))


def _letter_edges(ink, word: str, offset: int) -> tuple[int, ...]:
    """x where each grapheme ends (typewriter), snapped to quiet columns."""

    import numpy as np

    graphemes = split_graphemes(word)
    count = len(graphemes)
    width = ink.shape[1]
    if count <= 1 or width <= 1:
        return (offset + width,)
    runs = _runs(ink.any(axis=0))
    if len(runs) == count:  # every letter is its own island: exact
        edges = [
            (runs[index][1] + runs[index + 1][0]) // 2 for index in range(count - 1)
        ]
    else:
        weights = [0.55 if g in "ilI.,'’!:;|" else 1.25 if g in "mwMW" else 1.0
                   for g in graphemes]
        total = sum(weights)
        density = ink.sum(axis=0)
        edges, cumulative = [], 0.0
        tolerance = max(2, round(width / count * 0.3))
        for weight in weights[:-1]:
            cumulative += weight
            guess = round(width * cumulative / total)
            low, high = max(1, guess - tolerance), min(width - 1, guess + tolerance)
            if high > low:
                guess = low + int(np.argmin(density[low:high]))
            edges.append(guess)
    edges = sorted(max(0, min(width, edge)) for edge in edges)
    return tuple(offset + edge for edge in [*edges, width])


def _pill(width: int, height: int, box: tuple[int, int, int, int], rgba, font_px: float):
    """Rounded karaoke pill (premultiplied BGRA array)."""

    import numpy as np
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QColor, QImage, QPainter

    image = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(0)
    x0, y0, x1, y1 = box
    pad_x, pad_y = font_px * 0.14, font_px * 0.08
    rect = QRectF(x0 - pad_x, y0 - pad_y, (x1 - x0) + 2 * pad_x, (y1 - y0) + 2 * pad_y)
    radius = min(rect.height() / 2.0, font_px * 0.28)
    painter = QPainter(image)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor.fromRgbF(*[float(v) for v in rgba]))
        painter.drawRoundedRect(rect, radius, radius)
    finally:
        painter.end()
    data = np.frombuffer(image.constBits(), np.uint8).reshape(height, image.bytesPerLine())
    return data[:, : width * 4].reshape(height, width, 4).copy()


def _copy_region(target, source, region) -> None:
    x0, y0, x1, y1 = region
    target[y0:y1, x0:x1] = source[y0:y1, x0:x1]


def _clear_region(target, region, from_x: int | None = None) -> None:
    x0, y0, x1, y1 = region
    if from_x is not None:
        x0 = max(x0, from_x)
    if x1 > x0:
        target[y0:y1, x0:x1] = 0


def render_subtitle_state(renderer, title: TitleClip, settings: ProjectSettings):
    """Render one word-by-word state of a caption (see module doc)."""

    import numpy as np

    from cuvio.services.title_texture_cache import RenderedTitleTexture

    spec = dict(title._subtitle_render or {})
    if spec.get("engine") == "layout":
        # V0.4.9.4: one texture per word, placed by Cuvio.
        from cuvio.services.subtitle_word_layout import render_layout_state

        return render_layout_state(renderer, title, settings)
    plain = _plain(title)
    base = _render(renderer, plain, settings)
    effect = str(spec.get("effect", "none"))
    state = dict(spec.get("state") or {})
    colors = dict(spec.get("colors") or {})
    probe_title = probe_clip(title)
    probe = _render(renderer, probe_title, settings)
    if (probe.width, probe.height) != (base.width, base.height):
        return base
    geometry = _GEOMETRY.get(
        _render_key(renderer, probe_title, settings), lambda: caption_geometry(probe, plain)
    )
    if geometry is None or not geometry.words:
        return base
    words = geometry.words
    output = _array(base).copy()

    def variant(rgba):
        return _array(_render(renderer, _with_fill(plain, rgba), settings))

    if effect == "highlight":
        active = int(state.get("active", 0))
        if 0 <= active < len(words):
            _copy_region(output, variant(colors.get("accent", (1, 1, 0, 1))), words[active].region)
    elif effect == "emphasis":
        target = spec.get("emphasis")
        if state.get("lit") and isinstance(target, int) and 0 <= target < len(words):
            _copy_region(output, variant(colors.get("accent", (1, 1, 0, 1))), words[target].region)
    elif effect == "pending":
        active = int(state.get("active", 0))
        grey = variant(colors.get("pending", (0.6, 0.6, 0.6, 1)))
        for box in words[active + 1:]:
            _copy_region(output, grey, box.region)
    elif effect == "reveal":
        active = int(state.get("active", 0))
        for box in words[active + 1:]:
            _clear_region(output, box.region)
    elif effect == "typewriter":
        current = int(state.get("word", 0))
        shown = int(state.get("chars", 0))
        for box in words[current + 1:]:
            _clear_region(output, box.region)
        if 0 <= current < len(words):
            edges = geometry.letter_edges[current]
            box = words[current]
            if shown <= 0:
                _clear_region(output, box.region)
            elif shown < len(edges):
                _clear_region(output, box.region, from_x=edges[shown - 1])
    elif effect == "karaoke":
        active = int(state.get("active", 0))
        if 0 <= active < len(words):
            text_rgba = colors.get("pill_text")
            if text_rgba and list(text_rgba) != list(title.style.fill_rgba):
                _copy_region(output, variant(text_rgba), words[active].region)
            font_px = title.style.font_size_px * max(1.0, float(base.raster_scale))
            pill = _pill(
                base.width, base.height, words[active].ink,
                colors.get("pill", (0, 0.28, 0.78, 1)), font_px,
            ).astype(np.float32)
            text = output.astype(np.float32)
            output = np.clip(
                text + pill * (1.0 - text[:, :, 3:4] / 255.0), 0, 255
            ).round().astype(np.uint8)
    return RenderedTitleTexture(
        base.width,
        base.height,
        np.ascontiguousarray(output).tobytes(),
        base.backend,
        base.raster_scale,
    )


__all__ = [
    "CaptionGeometry",
    "WordBox",
    "caption_geometry",
    "probe_clip",
    "render_subtitle_state",
    "subtitle_word_boxes",
]


def subtitle_word_boxes(renderer, title: TitleClip, settings: ProjectSettings):
    """V0.13.9 : où est chaque mot dans l'image d'un sous-titre.

    Renvoie ``(largeur, hauteur, [(x0, y0, x1, y1), …])`` en pixels de l'image
    rendue (un mot par mot du texte, dans l'ordre), ou ``None``. Mise en page
    par mot : positions exactes ; sinon, mesure sur le rendu « sonde » (texte
    blanc sans contour, ombre ni fond).
    """

    spec = dict(getattr(title, "_subtitle_render", None) or {})
    if spec.get("engine") == "layout":
        from cuvio.services.subtitle_word_layout import render_layout_state

        result = render_layout_state(renderer, title, settings, boxes_only=True)
        if not result:
            return None
        return result["width"], result["height"], list(result["boxes"])
    from cuvio.core.subtitle_lines import word_boxes_from_alpha

    plain = _plain(title)
    probe = _render(renderer, probe_clip(plain), settings)
    count = sum(len(line) for line in _display_lines(plain))
    boxes = word_boxes_from_alpha(_array(probe)[:, :, 3], count)
    if boxes is None:
        return None
    return probe.width, probe.height, boxes
