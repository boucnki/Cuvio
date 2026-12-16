"""Word layout engine for subtitles (V0.4.9.4).

The native renderer gives one style to a whole text.  To show a keyword
twice as big, in Black Italic, or each word fading on its own, every word is
rendered on its own by the SAME renderer (DirectWrite on Windows) and Cuvio
places the words itself:

* each word texture is measured with a probe render (effects invisible but
  reserved, so the canvas is identical) → its ink box and letter edges;
* « H <word> » gives the baseline of that exact canvas, so words of
  different sizes share one baseline;
* « H H\\nH » in the text style gives the word gap and the line pitch;
* lines wrap at the style maximum width and shrink if a word cannot fit;
* the style background is drawn once per line, the karaoke pill per word.

A state (see ``engines.subtitle_render._layout_states``) lists the look of
every word: colour mix, opacity, visible part (typewriter), colour sweep and
pill.  Player and export use the same composed PNG, so they stay identical.
"""
from __future__ import annotations

import threading

import json
from copy import deepcopy
from dataclasses import dataclass

from cuvio.core.models import ProjectSettings, TitleClip
from cuvio.core.text_segmentation import split_graphemes
from cuvio.services.subtitle_word_render import (
    _RenderMemo, _array, _letter_edges, _runs, probe_clip,
)

_INK = 40
# Share of the line pitch above the baseline (the rest is below).
_ASCENT_SHARE = 0.78
_SPRITES = _RenderMemo(capacity=600)
_METRICS = _RenderMemo(capacity=64)
_WIDE_FACTOR = 2.5
_BACKGROUNDS = _RenderMemo(capacity=8)


@dataclass(frozen=True)
class WordSprite:
    pixels: dict          # colour key -> (h, w, 4) uint8 premultiplied BGRA
    ink_left: int         # ink box, in sprite coordinates
    ink_right: int
    ink_top: int
    ink_bottom: int
    baseline: int
    letter_edges: tuple[int, ...]
    raster_scale: float
    backend: str

    @property
    def width(self) -> int:
        return next(iter(self.pixels.values())).shape[1]

    @property
    def height(self) -> int:
        return next(iter(self.pixels.values())).shape[0]


def _clip(text: str, style) -> TitleClip:
    return TitleClip(
        id="subtitle-word-layout", text=text, timeline_start_us=0,
        duration_us=1_000_000, track=0, style=style,
    )


def _key(renderer, settings: ProjectSettings, text: str, style, extra="") -> str:
    return json.dumps(
        [getattr(renderer, "identity", ""), settings.width, settings.height, text,
         style.to_dict(), extra],
        sort_keys=True, ensure_ascii=False,
    )


def _word_style(base, attribute, fit: float):
    """Style of one word: size, weight, italic; background drawn per line."""

    scale, weight, italic = (list(attribute) + [1.0, 0, None])[:3]
    style = deepcopy(base)
    style.font_size_px = max(4.0, base.font_size_px * float(scale) * fit)
    if weight:
        style.font_weight = int(weight)
    if italic is not None:
        style.italic = bool(italic)
    style.maximum_width_percent = 100.0
    red, green, blue, _alpha = style.background_rgba
    style.background_rgba = (red, green, blue, 0.0)
    style.clamp()
    return style


def _with_fill(style, rgba):
    style = deepcopy(style)
    values = [float(value) for value in rgba]
    style.fill_rgba = tuple(values[:4])
    # Eight values: a left → right gradient (Dégradé karaoké, V0.4.9.6).
    style.fill_gradient_enabled = len(values) >= 8
    if len(values) >= 8:
        style.fill_gradient_rgba = tuple(values[4:8])
        style.fill_gradient_angle_degrees = 0.0
    return style


def _ink_box(texture):
    alpha = _array(texture)[:, :, 3] > _INK
    rows = alpha.any(axis=1).nonzero()[0]
    columns = alpha.any(axis=0).nonzero()[0]
    if not len(rows):
        return None, alpha
    return (int(columns[0]), int(rows[0]), int(columns[-1]) + 1, int(rows[-1]) + 1), alpha


def _baseline(renderer, settings, text: str, style) -> int | None:
    """Bottom of the « H » in « H <text> »: the baseline of that canvas."""

    texture = renderer.render(probe_clip(_clip(f"H {text}", style)), settings)
    alpha = _array(texture)[:, :, 3] > _INK
    runs = _runs(alpha.any(axis=0))
    if not runs:
        return None
    # First vertical run only: robust even if the word wrapped below.
    rows = _runs(alpha[:, runs[0][0]:runs[0][1]].any(axis=1))
    return int(rows[0][1]) if rows else None


def _narrow_settings(settings, word: str, style) -> ProjectSettings:
    """Canvas just wide enough for « H <word> » (a full-width canvas per word
    made 4K captions 3× slower: blur and scans run on every pixel)."""

    graphemes = len(split_graphemes(word)) + 2
    estimate = style.font_size_px * (0.78 * graphemes + 1.5) + style.letter_spacing_px * graphemes
    narrow = deepcopy(settings)
    narrow.width = max(64, min(int(settings.width * _WIDE_FACTOR), int(estimate * 1.25) + 16))
    return narrow


def _overflows(ink, width: int, style) -> bool:
    """A word cut at the canvas edge, or broken over two lines."""

    return bool(
        ink[0] <= 1 or ink[2] >= width - 1
        or (ink[3] - ink[1]) > style.font_size_px * 1.8
    )


def _sprite(renderer, settings, word: str, style, colors: dict, keys) -> WordSprite | None:
    base_key = _key(renderer, settings, word, style)

    def measure(render_settings):
        clip = _clip(word, style)
        full = renderer.render(clip, render_settings)
        probe = renderer.render(probe_clip(clip), render_settings)
        if (probe.width, probe.height) != (full.width, full.height):
            return None
        ink, alpha = _ink_box(probe)
        if ink is None:
            return None
        return full, ink, alpha

    def geometry():
        render_settings = _narrow_settings(settings, word, style)
        measured = measure(render_settings)
        if measured is not None and _overflows(
            measured[1], measured[0].width, style
        ) and render_settings.width < settings.width * _WIDE_FACTOR:
            render_settings = deepcopy(settings)
            render_settings.width = int(settings.width * _WIDE_FACTOR)
            measured = measure(render_settings)
        if measured is None:
            return None
        full, ink, alpha = measured
        baseline = _baseline(renderer, render_settings, word, style)
        if baseline is None:
            baseline = ink[3]
        visible = _array(full)[:, :, 3] > 0
        rows = visible.any(axis=1).nonzero()[0]
        columns = visible.any(axis=0).nonzero()[0]
        left = min(ink[0], int(columns[0])) if len(columns) else ink[0]
        right = max(ink[2], int(columns[-1]) + 1) if len(columns) else ink[2]
        top = min(ink[1], int(rows[0])) if len(rows) else ink[1]
        bottom = max(ink[3], int(rows[-1]) + 1) if len(rows) else ink[3]
        edges = _letter_edges(alpha[ink[1]:ink[3], ink[0]:ink[2]], word, ink[0] - left)
        return {
            "settings": render_settings,
            "crop": (left, top, right, bottom),
            "size": (full.width, full.height),
            "ink": (ink[0] - left, ink[1] - top, ink[2] - left, ink[3] - top),
            "baseline": baseline - top,
            "edges": tuple(edges),
            "raster": float(full.raster_scale),
            "backend": full.backend,
            "base": _array(full)[top:bottom, left:right].copy(),
        }

    data = _SPRITES.get(base_key, geometry)
    if data is None:
        return None
    left, top, right, bottom = data["crop"]
    pixels = {}
    for key in keys:
        if key == "base":
            pixels[key] = data["base"]
            continue
        rgba = colors.get(key)
        if rgba is None:
            pixels[key] = data["base"]
            continue
        variant_style = _with_fill(style, rgba)

        def variant(variant_style=variant_style):
            texture = renderer.render(_clip(word, variant_style), data["settings"])
            if (texture.width, texture.height) != data["size"]:
                return data["base"]
            return _array(texture)[top:bottom, left:right].copy()

        pixels[key] = _SPRITES.get(
            _key(renderer, settings, word, variant_style, ["variant", data["crop"]]), variant
        )
    ink_left, ink_top, ink_right, ink_bottom = data["ink"]
    return WordSprite(
        pixels, ink_left, ink_right, ink_top, ink_bottom, data["baseline"],
        data["edges"], data["raster"], data["backend"],
    )


def _metrics(renderer, settings, style) -> tuple[float, float]:
    """(word gap, line pitch) of the text style, measured on « H H\\nH »."""

    def measure():
        font_px = style.font_size_px
        fallback = (font_px * 0.3, font_px * 1.2 * style.line_spacing_multiplier)
        texture = renderer.render(probe_clip(_clip("H H\nH", style)), settings)
        alpha = _array(texture)[:, :, 3] > _INK
        bands = _runs(alpha.any(axis=1))
        if len(bands) != 2:
            return fallback
        first = alpha[bands[0][0]:bands[0][1]]
        columns = _runs(first.any(axis=0))
        if len(columns) != 2:
            return fallback
        gap = float(columns[1][0] - columns[0][1])
        pitch = float(bands[1][1] - bands[0][1])
        if gap <= 0 or pitch <= 0:
            return fallback
        return (gap, pitch)

    return _METRICS.get(_key(renderer, settings, "H H\nH", style, "metrics"), measure)


def _lines(title: TitleClip) -> list[list[str]]:
    return [line.split() for line in title.text.split("\n") if line.split()]


# Coupes de lignes déjà décidées : tous les états d'un même sous-titre (rendus
# en parallèle) retombent sur les mêmes lignes, même à quelques pixels près.
_WRAP_MEMO: dict[tuple, list[list[int]]] = {}
_WRAP_LOCK = threading.Lock()


def _greedy_wrap(indices, ink_width, spacing, maximum_width) -> list[list[int]]:
    lines: list[list[int]] = []
    current: list[int] = []
    width = 0.0
    for index in indices:
        extra = ink_width(index) + (spacing(current[-1], index) if current else 0.0)
        if current and width + extra > maximum_width:
            lines.append(current)
            current, width = [index], float(ink_width(index))
        else:
            current.append(index)
            width += extra
    if current:
        lines.append(current)
    return lines


def _balanced_wrap(indices, words, ink_width, spacing, maximum_width, count: int):
    """Les ``count`` lignes les plus harmonieuses d'une ligne trop large.

    Chaque ligne tient dans la largeur ; on préfère des lignes de largeurs
    proches, un retour à la ligne après une ponctuation ou avant « et / mais /
    qui… », jamais après « le / de / pour… », et pas de mot seul à la fin.
    """

    from cuvio.services.transcription_service import _line_cut_cost

    n = len(indices)
    texts = [words[i] for i in indices]

    def width_of(first: int, last: int) -> float:
        span = indices[first:last + 1]
        return (
            sum(ink_width(i) for i in span)
            + sum(spacing(a, b) for a, b in zip(span, span[1:]))
        )

    best: tuple[float, list[int]] | None = None

    def search(start: int, remaining: int, cuts: list[int]) -> None:
        nonlocal best
        if remaining == 1:
            widths_ok = width_of(start, n - 1) <= maximum_width or start == n - 1
            if not widths_ok:
                return
            breaks = cuts + [n]
            first = 0
            widths = []
            for stop in breaks:
                widths.append(width_of(first, stop - 1))
                first = stop
            cost = (max(widths) - min(widths)) / max(1.0, maximum_width) * 12.0
            first = 0
            sizes = []
            for stop in breaks:
                sizes.append(stop - first)
                first = stop
            if len(sizes) > 1 and sizes[-1] == 1 and sizes[-2] > 1:
                cost += 4.0
            if len(sizes) > 1 and sizes[0] == 1 and sizes[1] > 1:
                cost += 1.5
            cost += sum(_line_cut_cost(texts, stop) for stop in cuts)
            if best is None or cost < best[0] - 1e-9:
                best = (cost, breaks)
            return
        for stop in range(start + 1, n - remaining + 2):
            if width_of(start, stop - 1) > maximum_width and stop - 1 > start:
                break
            search(stop, remaining - 1, cuts + [stop])

    search(0, count, [])
    if best is None:
        return None
    lines, first = [], 0
    for stop in best[1]:
        lines.append(indices[first:stop])
        first = stop
    return lines


def wrap_source_lines(source_lines, words, ink_width, spacing, maximum_width):
    """Lignes du sous-titre : les retours à la ligne du texte sont gardés ;
    une ligne qui dépasse la largeur est recoupée avec le moins de lignes
    possible, équilibrées."""

    lines: list[list[int]] = []
    cursor = 0
    for source in source_lines:
        indices = list(range(cursor, cursor + len(source)))
        cursor += len(source)
        greedy = _greedy_wrap(indices, ink_width, spacing, maximum_width)
        if 2 <= len(greedy) and len(indices) <= 14:
            balanced = _balanced_wrap(
                indices, words, ink_width, spacing, maximum_width, len(greedy))
            if balanced is not None:
                greedy = balanced
        lines.extend(greedy)
    return lines


def _layout(renderer, settings, title, attributes, keys_per_word, colors, fit,
            gap_scale: float = 1.0):
    """Sprites + positions (relative to the block centre) for one fit."""

    base = deepcopy(title.style)
    raster_scale = None
    source_lines = _lines(title)
    # Each word gets a canvas just wide enough (wider than the frame if it
    # must: it is measured whole, then the caption shrinks to fit).
    words = [word for line in source_lines for word in line]
    sprites = []
    for index, word in enumerate(words):
        style = _word_style(base, attributes[index], fit)
        sprite = _sprite(renderer, settings, word, style, colors, keys_per_word[index])
        if sprite is None:
            return None
        if raster_scale is None:
            raster_scale = sprite.raster_scale
        sprites.append(sprite)
    text_style = _word_style(base, [1.0, 0, None], fit)
    gap, pitch = _metrics(renderer, _narrow_settings(settings, 'H H', text_style), text_style)
    gap *= gap_scale  # « Mot en boîte » needs room between the boxes
    maximum_width = settings.width * base.maximum_width_percent / 100.0 * (raster_scale or 1.0)

    def scale_of(index: int) -> float:
        return float(attributes[index][0])

    def ink_width(index: int) -> int:
        return sprites[index].ink_right - sprites[index].ink_left

    def spacing(left: int, right: int) -> float:
        return gap * (scale_of(left) + scale_of(right)) / 2.0

    # Wrap each source line at the maximum width (V0.13.8 : une ligne trop
    # large est recoupée en lignes équilibrées, pas mot après mot).
    # Les coupes se décident avec la taille MAXIMALE de chaque mot sur tout le
    # sous-titre (mot clé qui grandit) : les lignes ne changent pas d'une
    # image à l'autre, plus de mot qui saute d'une ligne à l'autre.
    wrap_scales = list((getattr(title, "_subtitle_render", None) or {}).get("wrap_scales") or [])

    def target_scale(index: int) -> float:
        return float(wrap_scales[index]) if index < len(wrap_scales) else scale_of(index)

    def wrap_width(index: int) -> float:
        own = scale_of(index)
        return ink_width(index) * (target_scale(index) / own if own > 0 else 1.0)

    def wrap_spacing(left: int, right: int) -> float:
        return gap * (target_scale(left) + target_scale(right)) / 2.0

    memo_key = (
        tuple(words), tuple(len(line) for line in source_lines), tuple(wrap_scales),
        round(maximum_width, 1), round(float(fit), 3), base.font_family, base.font_weight,
        round(float(base.font_size_px), 2), round(float(base.letter_spacing_px), 2),
        base.text_case, round(gap, 1),
    )
    with _WRAP_LOCK:
        lines = _WRAP_MEMO.get(memo_key)
        if lines is None:
            lines = wrap_source_lines(source_lines, words, wrap_width, wrap_spacing, maximum_width)
            if len(_WRAP_MEMO) > 1024:
                _WRAP_MEMO.clear()
            _WRAP_MEMO[memo_key] = lines
    lines = [list(line) for line in lines]
    widths = [
        sum(ink_width(i) for i in line) + sum(spacing(a, b) for a, b in zip(line, line[1:]))
        for line in lines
    ]
    return {
        "sprites": sprites, "lines": lines, "widths": widths, "gap": gap,
        "pitch": pitch, "maximum_width": maximum_width, "spacing": spacing,
        "scale_of": scale_of, "raster": raster_scale or 1.0,
    }


def render_layout_state(renderer, title: TitleClip, settings: ProjectSettings,
                        boxes_only: bool = False):
    """Compose one laid-out caption state (see module doc).

    ``boxes_only`` (V0.13.9) : rien n'est dessiné ; renvoie la taille de
    l'image et la boîte d'encre de chaque mot (choix d'un mot dans le lecteur),
    ou ``None``.
    """

    import numpy as np

    from cuvio.services.title_texture_cache import RenderedTitleTexture

    spec = dict(title._subtitle_render or {})
    words = [word for line in _lines(title) for word in line]
    attributes = list(spec.get("attrs") or [])
    states = [list(state) for state in (spec.get("state") or [])]
    colors = {key: tuple(value) for key, value in dict(spec.get("colors") or {}).items()}
    if not words or len(attributes) != len(words) or len(states) != len(words):
        if boxes_only:
            return None
        return renderer.render(_clip(title.text, deepcopy(title.style)), settings)
    keys_per_word = []
    for state in states:
        keys = {"base", str(state[0]), str(state[1])}
        if state[5]:
            keys.add(str(state[5]))
        keys_per_word.append(sorted(keys))

    # Boxes around every word need a wider word gap (V0.4.9.6).
    gap_scale = float(spec.get("gap_scale") or 1.0)
    plan = _layout(
        renderer, settings, title, attributes, keys_per_word, colors, 1.0, gap_scale
    )
    if plan is None:
        if boxes_only:
            return None
        return renderer.render(_clip(title.text, deepcopy(title.style)), settings)
    widest = max(plan["widths"])
    if widest > plan["maximum_width"] > 0:
        # A word wider than the frame allows: shrink the whole caption.
        fitted = _layout(
            renderer, settings, title, attributes, keys_per_word, colors,
            plan["maximum_width"] / widest * 0.98, gap_scale,
        )
        if fitted is not None:
            plan = fitted
    # V0.4.9.8: a caption too tall for the frame (long « Pile », long SRT
    # text) shrinks until it fits around its position, with a 4 % margin.
    fit = plan["maximum_width"] / widest * 0.98 if widest > plan["maximum_width"] > 0 else 1.0
    for _attempt in range(3):
        tall = sum(plan["pitch"] * max(plan["scale_of"](i) for i in line) for line in plan["lines"])
        centre_y = settings.height / 2.0 + float(title.position_y)
        room = 2.0 * min(centre_y, settings.height - centre_y) - settings.height * 0.08
        room = max(settings.height * 0.15, room) * plan["raster"]
        if tall <= room:
            break
        fit *= room / tall * 0.97
        fitted = _layout(
            renderer, settings, title, attributes, keys_per_word, colors, fit, gap_scale,
        )
        if fitted is None:
            break
        plan = fitted
    sprites, lines, widths = plan["sprites"], plan["lines"], plan["widths"]
    pitch, maximum_width, spacing = plan["pitch"], plan["maximum_width"], plan["spacing"]
    raster = plan["raster"]
    style = title.style

    # Baselines (block top at 0), then centre the block.
    line_scales = [max(plan["scale_of"](i) for i in line) for line in lines]
    baselines = [pitch * _ASCENT_SHARE * line_scales[0]]
    for previous, current in zip(line_scales, line_scales[1:]):
        baselines.append(
            baselines[-1] + pitch * ((1 - _ASCENT_SHARE) * previous + _ASCENT_SHARE * current)
        )
    block_height = baselines[-1] + pitch * (1 - _ASCENT_SHARE) * line_scales[-1]
    centre = block_height / 2.0

    placements = []   # (word index, x, y) of the sprite top-left, centre-relative
    line_boxes = []   # (left, top, right, bottom) of each line, centre-relative
    for line, width, baseline, line_scale in zip(lines, widths, baselines, line_scales):
        if style.alignment == "left":
            left = -maximum_width / 2.0
        elif style.alignment == "right":
            left = maximum_width / 2.0 - width
        else:
            left = -width / 2.0
        cursor = left
        for position, index in enumerate(line):
            sprite = sprites[index]
            if position:
                cursor += spacing(line[position - 1], index)
            placements.append((index, cursor - sprite.ink_left, baseline - centre - sprite.baseline))
            cursor += sprite.ink_right - sprite.ink_left
        line_boxes.append((
            left, baseline - centre - pitch * _ASCENT_SHARE * line_scale,
            left + width, baseline - centre + pitch * (1 - _ASCENT_SHARE) * line_scale,
        ))

    background = style.background_rgba[3] > 0.0
    pad_x = style.background_padding_x_px * raster if background else 0.0
    pad_y = style.background_padding_y_px * raster if background else 0.0
    extras = [_extras(state) for state in states]
    shaped = any(extra[2] for extra in extras)
    pill_pad = pitch * max(float(a[0]) for a in attributes) * (0.34 if shaped else 0.2)

    # Visual pop / tilt (V0.4.9.6): drawn around the word centre, it never
    # moves the other words.
    transforms = {}
    for index, x, y in placements:
        scale, angle = extras[index][0], extras[index][1]
        if float(states[index][3]) > 0.0 and (abs(scale - 1.0) > 1e-3 or abs(angle) > 1e-3):
            transforms[index] = _transform_geometry(sprites[index], x, y, scale, angle)

    half_width = maximum_width / 2.0 + 2.0
    half_height = 2.0
    for index, x, y in placements:
        sprite = sprites[index]
        left, top, right, bottom = x, y, x + sprite.width, y + sprite.height
        if index in transforms:
            left, top, right, bottom = transforms[index]["box"]
        half_width = max(half_width, abs(left), abs(right))
        half_height = max(half_height, abs(top), abs(bottom))
    for left, top, right, bottom in line_boxes:
        reach_x = max(pad_x, pill_pad)
        reach_y = max(pad_y, pill_pad)
        half_width = max(half_width, abs(left - reach_x), abs(right + reach_x))
        half_height = max(half_height, abs(top - reach_y), abs(bottom + reach_y))
    width = 2 * (int(half_width) + 2)
    height = 2 * (int(half_height) + 2)
    origin_x, origin_y = width / 2.0, height / 2.0

    if boxes_only:
        boxes = {}
        for index, x, y in placements:
            sprite = sprites[index]
            boxes[index] = (
                int(round(origin_x + x + sprite.ink_left)), int(round(origin_y + y + sprite.ink_top)),
                int(round(origin_x + x + sprite.ink_right)), int(round(origin_y + y + sprite.ink_bottom)),
            )
        return {"width": width, "height": height,
                "boxes": [boxes[index] for index in range(len(words))]}

    canvas = np.zeros((height, width, 4), np.float32)
    pills = [
        (index, float(states[index][7])) for index in range(len(words))
        if float(states[index][7]) > 0.0
    ]
    shapes = [
        (index, extras[index][2], extras[index][3], extras[index][4])
        for index in range(len(words))
        if extras[index][2] and float(states[index][3]) > 0.0
    ]
    if background or pills or shapes:
        canvas = _paint_shapes(
            canvas, background, line_boxes, pad_x, pad_y, style, raster,
            pills, placements, sprites, colors, origin_x, origin_y,
            pitch, attributes, shapes,
        )

    for index, x, y in placements:
        sprite = sprites[index]
        source, target, mix, opacity, visible, sweep_key, sweep, _pill = states[index][:8]
        opacity = float(opacity)
        if opacity <= 0.0:
            continue
        pixels = sprite.pixels[str(source)].astype(np.float32)
        mix = float(mix)
        if mix > 0.0:
            pixels = pixels * (1.0 - mix) + sprite.pixels[str(target)].astype(np.float32) * mix
        sweep = float(sweep)
        if sweep_key and sweep > 0.0:
            edge = sprite.ink_left + sweep * (sprite.ink_right - sprite.ink_left)
            feather = max(1.0, 0.04 * (sprite.ink_right - sprite.ink_left))
            columns = np.arange(sprite.width, dtype=np.float32)
            weight = np.clip((edge - columns) / feather + 0.5, 0.0, 1.0)
            if sweep >= 1.0:
                weight[:] = 1.0
            weight = weight[None, :, None]
            pixels = pixels * (1.0 - weight) + sprite.pixels[str(sweep_key)].astype(np.float32) * weight
        visible = float(visible)
        if visible < 1.0:
            graphemes = max(1, len(split_graphemes(words[index])))
            shown = round(visible * graphemes)
            if shown <= 0:
                continue
            edges = sprite.letter_edges
            if shown < len(edges):
                pixels[:, max(0, int(edges[shown - 1])):] = 0.0
        if opacity < 1.0:
            pixels *= opacity
        if index in transforms:
            geometry = transforms[index]
            pixels = _transform_pixels(pixels, geometry)
            left = int(round(origin_x + geometry["image_left"]))
            top = int(round(origin_y + geometry["image_top"]))
        else:
            left = int(round(origin_x + x))
            top = int(round(origin_y + y))
        _over(canvas, pixels, left, top)

    return RenderedTitleTexture(
        width, height,
        np.ascontiguousarray(np.clip(canvas, 0, 255).round().astype(np.uint8)).tobytes(),
        sprites[0].backend, raster,
    )


def _extras(state) -> tuple[float, float, str, float, float]:
    """[visual scale, tilt, shape, drawn part, active mix] (V0.4.9.6)."""

    extra = list(state[8:13]) + [1.0, 0.0, "", 0.0, 0.0][len(state[8:13]):]
    return (float(extra[0]), float(extra[1]), str(extra[2] or ""),
            float(extra[3]), float(extra[4]))


def _transform_geometry(sprite, x: float, y: float, scale: float, angle: float) -> dict:
    """Where a scaled / tilted word lands (centre of its ink stays put)."""

    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QTransform

    transform = QTransform()
    transform.rotate(angle)
    transform.scale(scale, scale)
    rect = transform.mapRect(QRectF(0, 0, sprite.width, sprite.height))
    # Pivot on the baseline (V0.4.9.7): a growing or popping word stays
    # standing on the line instead of floating up and down.
    centre_x = (sprite.ink_left + sprite.ink_right) / 2.0
    centre_y = float(sprite.baseline)
    mapped_x, mapped_y = transform.map(centre_x, centre_y)
    # Transformed image: its top-left is rect.topLeft() in the mapped space.
    image_left = x + centre_x - (mapped_x - rect.left())
    image_top = y + centre_y - (mapped_y - rect.top())
    return {
        "transform": transform, "angle": angle, "scale": scale,
        "image_left": image_left, "image_top": image_top,
        "box": (image_left, image_top, image_left + rect.width() + 2,
                image_top + rect.height() + 2),
    }


def _transform_pixels(pixels, geometry):
    """Scale / rotate premultiplied BGRA pixels with Qt (smooth)."""

    import numpy as np
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage

    data = np.ascontiguousarray(np.clip(pixels, 0, 255).round().astype(np.uint8))
    height, width = data.shape[:2]
    image = QImage(data.data, width, height, width * 4, QImage.Format.Format_ARGB32_Premultiplied)
    result = image.transformed(geometry["transform"], Qt.TransformationMode.SmoothTransformation)
    result = result.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    return _qimage_array(result, result.width(), result.height())


def _over(canvas, pixels, left: int, top: int) -> None:
    height, width = canvas.shape[:2]
    x0, y0 = max(0, left), max(0, top)
    x1 = min(width, left + pixels.shape[1])
    y1 = min(height, top + pixels.shape[0])
    if x1 <= x0 or y1 <= y0:
        return
    source = pixels[y0 - top:y1 - top, x0 - left:x1 - left]
    region = canvas[y0:y1, x0:x1]
    region *= 1.0 - source[:, :, 3:4] / 255.0
    region += source


def _qimage_array(image, width: int, height: int):
    import numpy as np

    data = np.frombuffer(image.constBits(), np.uint8).reshape(height, image.bytesPerLine())
    return data[:, : width * 4].reshape(height, width, 4).astype(np.float32)


def _background_layer(width, height, line_boxes, pad_x, pad_y, style, raster,
                      origin_x, origin_y):
    """Line backgrounds as one shape (same for every state of a caption)."""

    key = json.dumps([
        width, height, [[round(v, 2) for v in box] for box in line_boxes],
        round(pad_x, 2), round(pad_y, 2), list(style.background_rgba),
        round(style.background_radius_px * raster, 2),
    ])

    def paint():
        from PySide6.QtCore import QRectF, Qt
        from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath

        image = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(0)
        painter = QPainter(image)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setPen(Qt.PenStyle.NoPen)
            radius = style.background_radius_px * raster
            path = QPainterPath()
            for left, top, right, bottom in line_boxes:
                part = QPainterPath()
                part.addRoundedRect(
                    QRectF(origin_x + left - pad_x, origin_y + top - pad_y,
                           right - left + 2 * pad_x, bottom - top + 2 * pad_y),
                    radius, radius,
                )
                path = path.united(part)
            painter.setBrush(QColor.fromRgbF(*[float(v) for v in style.background_rgba]))
            painter.drawPath(path)
        finally:
            painter.end()
        return _qimage_array(image, width, height)

    return _BACKGROUNDS.get(key, paint)


def _paint_shapes(canvas, background, line_boxes, pad_x, pad_y, style, raster,
                  pills, placements, sprites, colors, origin_x, origin_y,
                  pitch=0.0, attributes=(), shapes=()):
    """Line backgrounds, karaoke pills and word shapes, under the words."""

    height, width = canvas.shape[:2]
    if background:
        canvas = _background_layer(
            width, height, line_boxes, pad_x, pad_y, style, raster, origin_x, origin_y
        ).copy()
    if not pills and not shapes:
        return canvas
    from PySide6.QtCore import QPointF, QRectF, Qt
    from PySide6.QtGui import QColor, QImage, QPainter, QPolygonF

    image = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(0)
    painter = QPainter(image)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        positions = {index: (x, y) for index, x, y in placements}
        rgba = list(colors.get("pill", (0.0, 0.28, 0.78, 1.0)))
        for index, alpha in pills:
            sprite = sprites[index]
            x, y = positions[index]
            # Same height for every word of a size (« un » as tall as « faut »).
            size = pitch * float(attributes[index][0])
            baseline = origin_y + y + sprite.baseline
            pad_h = size * 0.12
            rect = QRectF(
                origin_x + x + sprite.ink_left - pad_h, baseline - size * 0.66,
                sprite.ink_right - sprite.ink_left + 2 * pad_h, size * 0.86,
            )
            corner = min(rect.height() / 2.0, size * 0.28)
            painter.setBrush(QColor.fromRgbF(rgba[0], rgba[1], rgba[2], rgba[3] * alpha))
            painter.drawRoundedRect(rect, corner, corner)
        for index, kind, drawn, active in shapes:
            _paint_word_shape(
                painter, kind, drawn, active, sprites[index], positions[index],
                pitch * float(attributes[index][0]), colors, origin_x, origin_y,
                QColor, QPointF, QPolygonF, QRectF,
            )
    finally:
        painter.end()
    shapes = _qimage_array(image, width, height)
    return shapes + canvas * (1.0 - shapes[:, :, 3:4] / 255.0)


def _mixed(colors, rest_key, active_key, active, fallback):
    rest = list(colors.get(rest_key, fallback))[:4]
    hot = list(colors.get(active_key, rest))[:4]
    return [r + (h - r) * active for r, h in zip(rest, hot)]


def _paint_word_shape(painter, kind, drawn, active, sprite, position, size, colors,
                      origin_x, origin_y, QColor, QPointF, QPolygonF, QRectF):
    """Box, marker band or underline of one word (V0.4.9.6)."""

    x, y = position
    baseline = origin_y + y + sprite.baseline
    ink_left = origin_x + x + sprite.ink_left
    ink_width = float(sprite.ink_right - sprite.ink_left)
    if kind == "boxes":
        pad_h = size * 0.26
        rect = QRectF(ink_left - pad_h, baseline - size * 0.76,
                      ink_width + 2 * pad_h, size * 1.02)
        corner = rect.height() * 0.3
        painter.setBrush(QColor.fromRgbF(*_mixed(colors, "box", "box_active", active,
                                                 (1.0, 1.0, 1.0, 1.0))))
        painter.drawRoundedRect(rect, corner, corner)
    elif kind == "marker" and drawn > 0.0:
        # Felt-tip band, slightly taller than the word and a bit slanted.
        pad_h = size * 0.10
        left = ink_left - pad_h
        length = (ink_width + 2 * pad_h) * min(1.0, drawn)
        top = baseline - size * 0.66
        bottom = baseline + size * 0.10
        slant = size * 0.05
        polygon = QPolygonF([
            QPointF(left, top + slant), QPointF(left + length, top),
            QPointF(left + length, bottom - slant), QPointF(left, bottom),
        ])
        painter.setBrush(QColor.fromRgbF(*list(colors.get("marker", (1.0, 0.88, 0.3, 0.9)))[:4]))
        painter.drawPolygon(polygon)
    elif kind == "underline" and drawn > 0.0:
        thickness = max(2.0, size * 0.075)
        top = baseline + size * 0.14
        rect = QRectF(ink_left, top, ink_width * min(1.0, drawn), thickness)
        painter.setBrush(QColor.fromRgbF(*list(colors.get("underline", (1.0, 0.9, 0.0, 1.0)))[:4]))
        painter.drawRoundedRect(rect, thickness / 2.0, thickness / 2.0)


__all__ = ["WordSprite", "render_layout_state"]
