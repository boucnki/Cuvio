from __future__ import annotations

import json
import threading
from bisect import bisect_left, bisect_right
from collections import OrderedDict
from contextlib import contextmanager
from copy import deepcopy
from fractions import Fraction
from math import ceil
from typing import Any

from cuvio.core.models import Project, SubtitleCue, TitleClip
from cuvio.core.text_segmentation import split_graphemes


SUBTITLE_LAYER_ID_PREFIX = "subtitle:"
# « subtitle:<cue id>~<state> » : one layer per word-by-word state (V0.4.8.4).
SUBTITLE_STATE_SEPARATOR = "~"
WORD_RENDER_CONTRACT = 1
# V0.4.9.4: word layout engine (one texture per word, placed by Cuvio).
WORD_LAYOUT_CONTRACT = 3
# A typewriter caption never needs more distinct images than this.
MAX_TYPEWRITER_STATES = 32

_SCALED_STYLE_FIELDS = (
    "outline_width_px", "shadow_offset_x_px", "shadow_offset_y_px",
    "shadow_blur_px", "background_padding_x_px", "background_padding_y_px",
    "background_radius_px", "letter_spacing_px", "secondary_outline_width_px",
    "extrusion_depth_px", "glow_radius_px", "decoration_line_width_px",
    "decoration_line_offset_px",
)

# Default colours of the word effects (Typulse references).
DEFAULT_ACCENT_RGBA = (0.973, 0.910, 0.0, 1.0)        # #f8e800
DEFAULT_HIGHLIGHT_RGBA = (0.0, 0.282, 0.784, 1.0)      # #0048c8


def subtitle_layer_id(cue: SubtitleCue) -> str:
    """Stable runtime id for a cue without turning it into project title data."""

    return f"{SUBTITLE_LAYER_ID_PREFIX}{cue.id}"


def subtitle_cue_id(layer_id: str) -> str | None:
    """Cue id of a runtime layer id (``subtitle:<cue>`` or ``…~<state>``)."""

    value = str(layer_id or "")
    if not value.startswith(SUBTITLE_LAYER_ID_PREFIX):
        return None
    return value[len(SUBTITLE_LAYER_ID_PREFIX):].split(SUBTITLE_STATE_SEPARATOR, 1)[0]


# ---------------------------------------------------------------------------
# Caption text: « *mot* » marks the emphasised word


def caption_display_text(text: str) -> str:
    """Caption text without the emphasis markers."""

    lines = [" ".join(line.replace("*", "").split()) for line in str(text).split("\n")]
    return "\n".join(line for line in lines if line)


def caption_words(text: str) -> list[str]:
    return caption_display_text(text).split()


# Words that never make a good keyword (V0.4.9.4: automatic keywords).
_STOPWORDS = frozenset("""
a à ai alors as au aussi aux avec avez avoir avons bah ben bien c ça car ce ceci cela celle
celui ces cet cette chez comme comment d dans de des donc dont du elle elles en encore
est et étaient était été être eu eux fait faire fais il ils j je juste l la le les leur
leurs lui m ma mais me même mes moi mon n ne ni nos notre nous on ont ou où oui par pas
peu plus pour pourquoi qu quand que quel quelle qui quoi s sa sans se ses si son sont sur
ta te tes toi ton tous tout toute toutes très trop tu un une vais va vos votre vous vraiment
y voilà ok euh hein
an and are as at be but by for from had has have he her his i if in is it its me my no
not of on or our she so that the their them then there they this to was we were what
when which who will with you your
""".split())
_ELISION = ("l'", "l’", "d'", "d’", "j'", "j’", "qu'", "qu’", "n'", "n’", "s'", "s’",
            "c'", "c’", "m'", "m’", "t'", "t’", "jusqu'", "jusqu’", "lorsqu'", "lorsqu’")


def _keyword_score(word: str) -> float:
    """How strong a displayed word is as a keyword (0 = never)."""

    core = word.strip(".,;:!?…«»\"“”()[]-–—")
    lowered = core.casefold()
    for prefix in _ELISION:
        if lowered.startswith(prefix) and len(lowered) > len(prefix):
            core, lowered = core[len(prefix):], lowered[len(prefix):]
            break
    if not core or lowered in _STOPWORDS:
        return 0.0
    letters = sum(1 for char in core if char.isalpha())
    digits = sum(1 for char in core if char.isdigit())
    if digits:
        return 6.0 + digits  # numbers hit hard: « 3 », « 1000 € »
    if letters < 4:
        return 0.0
    score = float(letters)
    if word.rstrip().endswith("!"):
        score += 2.0
    if core.isupper() and letters > 1:
        score += 1.5
    return score


def caption_keywords(text: str, count: int = 1) -> list[int]:
    """Keyword word indices: the « *mot* » ones, else the ``count`` best."""

    raw = [token for token in str(text).replace("\n", " ").split() if token.replace("*", "")]
    marked = [index for index, token in enumerate(raw) if "*" in token]
    if marked:
        return marked
    if count <= 0:
        return []
    scored = [(_keyword_score(token), index) for index, token in enumerate(raw)]
    best = sorted((item for item in scored if item[0] > 0), key=lambda item: (-item[0], item[1]))
    return sorted(index for _score, index in best[:count])


def emphasis_index(text: str) -> int | None:
    """Word marked « *mot* » or, failing that, the strongest word (V0.4.9.4)."""

    keywords = caption_keywords(text, 1)
    return keywords[0] if keywords else None


def title_case_text(text: str) -> str:
    """« Majuscule À Chaque Mot » : first letter of each word and after a hyphen.

    « c'est » stays « C'est » and « l'homme » « L'homme » (TikTok habit).
    """

    def capitalise(part: str) -> str:
        for index, char in enumerate(part):
            if char.isalpha():
                return part[:index] + char.upper() + part[index + 1:]
        return part

    def word(token: str) -> str:
        return "-".join(capitalise(part) for part in token.split("-"))

    return "\n".join(" ".join(word(token) for token in line.split(" ")) for line in text.split("\n"))


def display_word_timings(cue: SubtitleCue) -> list[tuple[int, int]] | None:
    """(start, end) of every displayed word (see SubtitleCue)."""

    return cue.display_word_timings()


# ---------------------------------------------------------------------------
# Native layers


# ---------------------------------------------------------------------------
# Missing fonts (V0.4.8.5): a project opened on another PC must look the same
# in the player and in the export, and say so.

FALLBACK_SUBTITLE_FONT = "Inter"
_FONT_STATE: dict[str, Any] = {"families": None, "reported": set()}


def subtitle_font_available(family: str) -> bool:
    from cuvio.services.bundled_fonts import is_bundled_font

    if not family or is_bundled_font(family):
        return True
    families = _FONT_STATE["families"]
    if families is None:
        try:
            from PySide6.QtGui import QFontDatabase, QGuiApplication

            if QGuiApplication.instance() is None:
                return True  # cannot tell without Qt: keep the requested font
            families = {name.casefold() for name in QFontDatabase.families()}
        except Exception:  # noqa: BLE001
            return True
        _FONT_STATE["families"] = families
    return family.casefold() in families


def resolve_subtitle_font(family: str) -> str:
    """The requested family, or the bundled fallback when it is missing."""

    if subtitle_font_available(family):
        return family
    if family not in _FONT_STATE["reported"]:
        _FONT_STATE["reported"].add(family)
        try:
            from cuvio.services.diagnostic_service import diagnostic_log

            diagnostic_log(
                "subtitle_font_missing", level="WARNING",
                requested=family, replacement=FALLBACK_SUBTITLE_FONT,
            )
        except Exception:  # noqa: BLE001
            pass
    return FALLBACK_SUBTITLE_FONT


class _CueProject:
    """The project seen by one caption that has its own look (V0.4.9.11):
    same settings, captions and media, but its own subtitle track."""

    __slots__ = ("_base", "subtitle_track")

    def __init__(self, base, track) -> None:
        self._base = base
        self.subtitle_track = track

    def __getattr__(self, name):
        return getattr(self._base, name)


class _ScaledProject:
    """Le projet vu par le lecteur (V0.13.5) : mêmes sous-titres et réglages,
    mais une toile à la taille de l'aperçu. Les sous-titres d'un projet 4K
    étaient dessinés en 4K puis réduits 8 fois pour un aperçu de 270x480 :
    Typewriter (jusqu'à 32 images par sous-titre) n'arrivait pas à suivre.
    Tout ce qui se mesure en pixels suit la taille de la toile, l'aspect
    reste donc le même."""

    __slots__ = ("_base", "settings")

    def __init__(self, base, settings) -> None:
        self._base = base
        self.settings = settings

    def __getattr__(self, name):
        return getattr(self._base, name)


def preview_subtitle_project(project, scale: float):
    """``project`` lui-même à 100 %, sinon le même projet sur une toile réduite."""

    if project is None or scale >= 0.999:
        return project
    from dataclasses import replace

    settings = project.settings
    width = max(2, round(settings.width * scale))
    height = max(2, round(settings.height * scale))
    return _ScaledProject(project, replace(settings, width=width, height=height))


_LOOK_CACHE: dict[tuple, tuple] = {}


def cue_track(track, cue: SubtitleCue):
    """Track settings of one caption: the track, with the caption's look."""

    look = getattr(cue, "look", None)
    if not look:
        return track
    import json

    from cuvio.core.models import SubtitleTrackSettings

    key = (id(track), json.dumps(look, sort_keys=True, default=str))
    cached = _LOOK_CACHE.get(key)
    if cached is not None and cached[0] is track:
        return cached[1]
    data = track.to_dict()
    for name, value in look.items():
        if name == "style" and isinstance(value, dict):
            data["style"] = {**data.get("style", {}), **value}
        else:
            data[name] = deepcopy(value)
    merged = SubtitleTrackSettings.from_dict(data)
    merged.clamp()
    if len(_LOOK_CACHE) > 256:
        _LOOK_CACHE.clear()
    _LOOK_CACHE[key] = (track, merged)
    return merged


def _cue_view(project, cue: SubtitleCue):
    if isinstance(project, _CueProject) or not getattr(cue, "look", None):
        return project
    return _CueProject(project, cue_track(project.subtitle_track, cue))


def subtitle_title_layer(project: Project, cue: SubtitleCue) -> TitleClip:
    """Adapt one cue to the already validated native title renderer.

    The returned object is ephemeral: it is never inserted into
    ``timeline.title_clips`` and is never serialised.  This lets subtitles use
    DirectWrite, the shared texture cache and the canonical compositor without
    duplicating the title engine or changing the subtitle editing contract.
    """

    project = _cue_view(project, cue)
    track = project.subtitle_track
    style = deepcopy(track.style)
    style.font_family = resolve_subtitle_font(style.font_family)
    style.font_size_px = track.scaled_font_size_px(
        project.settings.width,
        project.settings.height,
    )
    # Every pixel measure of a style is authored for a 1080-pixel short side,
    # like the font size: outline, shadow, box, relief… must follow it, or a
    # style looks 3x too heavy in 360p and too thin in 4K.
    factor = min(project.settings.width, project.settings.height) / 1080.0
    for name in _SCALED_STYLE_FIELDS:
        setattr(style, name, float(getattr(style, name)) * factor)
    style.clamp()
    position_y = (
        track.position_y_percent / 100.0 - 0.5
    ) * project.settings.height
    text = caption_display_text(cue.text)
    if track.hide_punctuation:
        # V0.13.10 : aussi pour la boîte de sélection du lecteur et « Convertir
        # en titres » (idempotent : _build_cue_layers a déjà retiré la ponctuation).
        from cuvio.core.subtitle_lines import strip_punctuation

        text = strip_punctuation(text, track.hide_all_punctuation)
    params = layout_parameters(project)
    if params["title_case"]:
        text = title_case_text(text)
        # « Majuscule À Chaque Mot » wins over the style's upper/lower case
        # (Pile, Bubble, Minimal…), V0.4.9.9.
        style.text_case = "normal"
    if params["stack"]:
        # Pile (V0.4.9.6): one word per line.
        text = "\n".join(text.split())
    return TitleClip(
        id=subtitle_layer_id(cue),
        text=text,
        timeline_start_us=cue.start_us,
        duration_us=max(1_000, cue.end_us - cue.start_us),
        track=0,
        style=style,
        position_x=0.0,
        position_y=position_y,
    )


def _rgba(value: Any, fallback: tuple[float, ...]) -> list[float]:
    if isinstance(value, (list, tuple)) and len(value) == 4:
        try:
            return [max(0.0, min(1.0, float(channel))) for channel in value]
        except (TypeError, ValueError):
            pass
    return [float(channel) for channel in fallback]


def _effect_colors(project: Project) -> dict[str, list[float]]:
    track = project.subtitle_track
    parameters = track.style_parameters or {}
    fill = list(track.style.fill_rgba)
    return {
        "accent": _rgba(parameters.get("accent_rgba"), DEFAULT_ACCENT_RGBA),
        "pill": _rgba(parameters.get("highlight_rgba"), DEFAULT_HIGHLIGHT_RGBA),
        "pill_text": _rgba(parameters.get("highlight_text_rgba"), tuple(fill)),
        "pending": _rgba(
            parameters.get("pending_text_rgba"),
            (fill[0], fill[1], fill[2], fill[3] * 0.4),
        ),
    }


def _layout_colors(project: Project, params: dict[str, Any]) -> dict[str, list[float]]:
    """Colours of the V0.4.9.6 styles, only when the style uses them."""

    raw = project.subtitle_track.style_parameters or {}
    colors: dict[str, list[float]] = {}
    for index, color in enumerate(params.get("word_palette") or []):
        colors[f"palette{index}"] = list(color)
    shape = params.get("word_shape", "")
    if shape == "boxes":
        colors["box"] = _rgba(raw.get("box_rgba"), (1.0, 1.0, 1.0, 1.0))
        colors["box_active"] = _rgba(raw.get("highlight_rgba"), DEFAULT_HIGHLIGHT_RGBA)
    elif shape == "marker":
        colors["marker"] = _rgba(raw.get("marker_rgba"), (1.0, 0.882, 0.302, 0.9))
        colors["marker_text"] = _rgba(raw.get("marker_text_rgba"), (0.0, 0.0, 0.0, 1.0))
    elif shape == "underline":
        colors["underline"] = _rgba(raw.get("accent_rgba"), DEFAULT_ACCENT_RGBA)
    if params.get("gradient_sweep"):
        colors["gradient"] = (
            _rgba(raw.get("gradient_from_rgba"), (1.0, 0.235, 0.675, 1.0))
            + _rgba(raw.get("gradient_to_rgba"), (0.169, 0.525, 0.773, 1.0))
        )
    return colors


# ---------------------------------------------------------------------------
# Word layout (V0.4.9.4): size, weight and colour per word, fades, sweep.
#
# Stored in ``style_parameters`` (no schema change); every default keeps the
# 0.4.9.3 look, so the layout engine only runs when a style or the user asks.

LAYOUT_PARAMETER_DEFAULTS: dict[str, Any] = {
    "keyword_scale": 1.0,      # keyword size (× the text size)
    "keyword_weight": 0,       # 0 = same weight as the text
    "keyword_italic": False,
    "other_scale": 1.0,        # other words of a line holding a keyword
    "word_fade_ms": 0,         # each word fades into its new look
    "keyword_sweep_ms": 0,     # keyword colour sweeps left → right
    "keyword_grow_ms": 0,      # keyword grows to its size when spoken (V0.4.9.4.1)
    "keyword_count": 1,        # automatic keywords per caption (0–3)
    "title_case": False,       # « Majuscule À Chaque Mot »
    "keyword_ghost": False,    # keyword stays a translucent « ghost » (V0.4.9.5)
    "fade_steps": 4,           # images per word fade (budget, V0.4.9.5)
    "grow_steps": 4,           # images per keyword growth / sweep
    # V0.4.9.6 — the eleven new styles. Every default is neutral.
    "word_pop_ms": 0,          # each word « pops » when it appears
    "word_pop_from": 0.75,     # visual scale of the first pop image
    "word_pop_peak": 1.12,     # overshoot before settling at 1
    "word_pop_steps": 3,       # 2 = peak → 1, 3 = from → peak → 1
    "word_tilt": 0.0,          # alternate ± tilt of the words (degrees)
    "word_palette": [],        # colours applied word after word
    "keyword_color": "",       # "accent": keyword in the accent colour
    "word_shape": "",          # "", "boxes", "marker", "underline"
    "shape_ms": 0,             # drawing time of the marker / underline
    "stack": False,            # one word per line
    "stack_scales": [],        # alternating sizes of the stacked words
    "neon_flicker": False,     # neon: blink on, then a short flicker
    "gradient_sweep": False,   # every word filled by a gradient while spoken
    "sweep_steps": 3,          # images per word of the gradient fill
    "grow_visual": True,       # keyword growth drawn by scaling (V0.4.9.7)
}

WORD_SHAPES = ("", "boxes", "marker", "underline")


def _number(value: Any, fallback: float, low: float, high: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return fallback
    return max(low, min(high, number))


def layout_parameters(project_or_track) -> dict[str, Any]:
    """Validated layout options of the track, plus ``active``."""

    track = getattr(project_or_track, "subtitle_track", project_or_track)
    raw = dict(getattr(track, "style_parameters", None) or {})
    values = {
        "keyword_scale": round(_number(raw.get("keyword_scale"), 1.0, 0.5, 3.0), 3),
        "keyword_weight": int(_number(raw.get("keyword_weight"), 0, 0, 999)),
        "keyword_italic": bool(raw.get("keyword_italic", False)),
        "other_scale": round(_number(raw.get("other_scale"), 1.0, 0.4, 1.5), 3),
        "word_fade_ms": int(_number(raw.get("word_fade_ms"), 0, 0, 1000)),
        "keyword_sweep_ms": int(_number(raw.get("keyword_sweep_ms"), 0, 0, 2000)),
        "keyword_grow_ms": int(_number(raw.get("keyword_grow_ms"), 0, 0, 1000)),
        "keyword_count": int(_number(raw.get("keyword_count"), 1, 0, 3)),
        "title_case": bool(raw.get("title_case", False)),
        "keyword_ghost": bool(raw.get("keyword_ghost", False)),
        "fade_steps": int(_number(raw.get("fade_steps"), 4, 1, 4)),
        "grow_steps": int(_number(raw.get("grow_steps"), 4, 1, 4)),
        "word_pop_ms": int(_number(raw.get("word_pop_ms"), 0, 0, 600)),
        "word_pop_from": round(_number(raw.get("word_pop_from"), 0.75, 0.3, 1.0), 3),
        "word_pop_peak": round(_number(raw.get("word_pop_peak"), 1.12, 1.0, 1.5), 3),
        "word_pop_steps": int(_number(raw.get("word_pop_steps"), 3, 2, 3)),
        "word_tilt": round(_number(raw.get("word_tilt"), 0.0, 0.0, 10.0), 2),
        "word_palette": [
            _rgba(color, (1.0, 1.0, 1.0, 1.0))
            for color in list(raw.get("word_palette") or [])[:8]
            if isinstance(color, (list, tuple)) and len(color) == 4
        ],
        "keyword_color": "accent" if raw.get("keyword_color") == "accent" else "",
        "word_shape": (
            str(raw.get("word_shape")) if raw.get("word_shape") in WORD_SHAPES else ""
        ),
        "shape_ms": int(_number(raw.get("shape_ms"), 0, 0, 1000)),
        "stack": bool(raw.get("stack", False)),
        "stack_scales": [
            round(_number(value, 1.0, 0.5, 2.5), 3)
            for value in list(raw.get("stack_scales") or [])[:4]
        ],
        "neon_flicker": bool(raw.get("neon_flicker", False)),
        "gradient_sweep": bool(raw.get("gradient_sweep", False)),
        "sweep_steps": int(_number(raw.get("sweep_steps"), 3, 1, 4)),
        # Default on since V0.4.9.9: growth drawn by scaling the final word.
        "grow_visual": bool(raw.get("grow_visual", True)),
    }
    values["extras"] = bool(
        (values["grow_visual"] and values["keyword_grow_ms"] > 0)
        or values["word_pop_ms"] > 0
        or values["word_tilt"] > 0
        or values["word_shape"]
        or values["neon_flicker"]
    )
    values["active"] = bool(
        values["keyword_scale"] != 1.0
        or values["keyword_weight"]
        or values["keyword_italic"]
        or values["other_scale"] != 1.0
        or values["word_fade_ms"] > 0
        or values["keyword_sweep_ms"] > 0
        or values["keyword_grow_ms"] > 0
        or values["keyword_ghost"]
        or values["extras"]
        or bool(values["word_palette"])
        or bool(values["keyword_color"])
        or values["stack"]
        or values["gradient_sweep"]
    )
    return values


def _smooth(value: float) -> float:
    value = max(0.0, min(1.0, value))
    return value * value * (3.0 - 2.0 * value)


def _word_lines(text: str) -> list[int]:
    """Line index of every displayed word."""

    lines = []
    for index, line in enumerate(line for line in caption_display_text(text).split("\n") if line.split()):
        lines.extend([index] * len(line.split()))
    return lines


# Small overshoot when a keyword grows: it « pops » then settles.
_GROW_OVERSHOOT = 1.6


def _grow_curve(value: float) -> float:
    """0 → 1 with a slight overshoot (ease-out-back); exactly 1 at the end."""

    value = max(0.0, min(1.0, value))
    if value >= 1.0:
        return 1.0
    shifted = value - 1.0
    return 1.0 + (_GROW_OVERSHOOT + 1.0) * shifted ** 3 + _GROW_OVERSHOOT * shifted ** 2


def _layout_attributes(
    params: dict[str, Any], keywords, lines: list[int], grown: dict[int, float] | None = None
) -> list[list]:
    """[scale, weight (0 = style), italic (None = style)] of every word.

    ``grown`` maps a keyword to how far it has grown (0 = not spoken yet,
    1 = full size); None means every keyword is already at full size.  The
    weight and the italic switch on as soon as the keyword is spoken, and the
    other words of its line shrink with it.
    """

    keyword_lines = {lines[index] for index in keywords if index < len(lines)}
    line_growth: dict[int, float] = {}
    for index in keywords:
        if index < len(lines):
            share = 1.0 if grown is None else min(1.0, grown.get(index, 1.0))
            line_growth[lines[index]] = max(line_growth.get(lines[index], 0.0), share)
    attributes = []
    for index, line in enumerate(lines):
        if index in keywords:
            progress = 1.0 if grown is None else grown.get(index, 1.0)
            spoken = grown is None or progress > 0.0
            attributes.append([
                round(1.0 + (params["keyword_scale"] - 1.0) * progress, 2),
                params["keyword_weight"] if spoken else 0,
                True if (params["keyword_italic"] and spoken) else None,
            ])
        elif line in keyword_lines:
            share = line_growth.get(line, 1.0)
            attributes.append([round(1.0 + (params["other_scale"] - 1.0) * share, 2), 0, None])
        else:
            attributes.append([1.0, 0, None])
    scales = params.get("stack_scales") or []
    if params.get("stack") and scales:
        # Pile (V0.4.9.6): alternating sizes, one word per line.
        for index, attribute in enumerate(attributes):
            attribute[0] = round(attribute[0] * scales[index % len(scales)], 2)
    return attributes


def keyword_attribute(params: dict[str, Any]) -> list:
    """Biggest look of a keyword (sizes the export strip)."""

    overshoot = 1.0 + 0.12 * (params["keyword_scale"] > 1.0 and params["keyword_grow_ms"] > 0)
    if params.get("word_pop_ms", 0) > 0:
        overshoot = max(overshoot, float(params.get("word_pop_peak", 1.0)))
    biggest = max(1.0, params["keyword_scale"])
    if params.get("stack") and params.get("stack_scales"):
        biggest *= max(params["stack_scales"])
    return [round(biggest * overshoot, 2), params["keyword_weight"],
            True if params["keyword_italic"] else None]


def word_gap_scale(params: dict[str, Any]) -> float:
    """Constant extra word gap: boxes need room, and a popping or tilted word
    must not touch its neighbours (V0.4.9.6)."""

    if params.get("word_shape") == "boxes":
        return 2.6
    scale = 1.0
    if params.get("word_pop_ms", 0) > 0:
        scale += max(0.0, float(params.get("word_pop_peak", 1.0)) - 1.0) * 3.0
    if params.get("word_tilt", 0.0) > 0:
        scale += 0.1
    return round(min(1.8, scale), 2)


# A word state: [from colour, to colour, mix, opacity, visible part,
#                sweep colour, sweep progress, pill opacity]
_FULL = ["base", "base", 0.0, 1.0, 1.0, "", 0.0, 0.0]


def _q(value: float) -> float:
    return round(max(0.0, min(1.0, float(value))), 3)


# Image budget of one caption (V0.4.9.8). A long caption (12+ words, « Auto
# (phrases) ») with pops and fades produced 48 images; beyond this budget the
# ramps become instant changes, word by word.
MAX_LAYOUT_STATES = 24


def _economy_parameters(params: dict[str, Any]) -> dict[str, Any]:
    cheap = dict(params)
    cheap.update(
        word_fade_ms=0, word_pop_ms=0, sweep_steps=1, grow_steps=1, fade_steps=1,
        keyword_sweep_ms=1 if params["keyword_sweep_ms"] else 0,
        keyword_grow_ms=1 if params["keyword_grow_ms"] else 0,
        shape_ms=1 if params.get("shape_ms") else 0,
        economy=True,
    )
    return cheap


def _layout_states(project: Project, cue: SubtitleCue, params: dict[str, Any]):
    """Time slices of a laid-out caption, within the image budget."""

    result = _layout_states_full(project, cue, params)
    if not result or params.get("economy"):
        return result
    snap, _frame = _frame_snapper(project)

    def images(slices) -> int:
        return len({snap(begin) for begin, _finish, _state in slices})

    if images(result) <= MAX_LAYOUT_STATES:
        return result
    # 1) shorter ramps (2 images each), 2) instant changes word by word.
    lighter = dict(params)
    lighter.update(
        fade_steps=min(2, params["fade_steps"]), grow_steps=min(2, params["grow_steps"]),
        sweep_steps=min(2, params.get("sweep_steps", 3)), word_pop_steps=2, economy=True,
    )
    for candidate in (lighter, _economy_parameters(params)):
        cheaper = _layout_states_full(project, cue, candidate)
        if cheaper and images(cheaper) < images(result):
            result = cheaper
        if images(result) <= MAX_LAYOUT_STATES:
            break
    return result


def _layout_states_full(project: Project, cue: SubtitleCue, params: dict[str, Any]):
    """Time slices of a laid-out caption, each with every word's look."""

    track = project.subtitle_track
    effect = track.word_effect
    words = caption_words(cue.text)
    count = len(words)
    if not count or cue.end_us <= cue.start_us:
        return None
    lines = list(range(count)) if params.get("stack") else _word_lines(cue.text)
    keywords = set(caption_keywords(cue.text, params["keyword_count"]))
    keywords = {index for index in keywords if index < count}
    attributes = _layout_attributes(params, keywords, lines)
    start_us, end_us = cue.start_us, cue.end_us
    grow = params["keyword_grow_ms"] * 1000
    pop = params.get("word_pop_ms", 0) * 1000
    shape = params.get("word_shape", "")
    shape_length = params.get("shape_ms", 0) * 1000
    gradient = bool(params.get("gradient_sweep"))
    extras = bool(params.get("extras"))
    palette = len(params.get("word_palette") or [])
    tilt = float(params.get("word_tilt", 0.0))
    accent_keyword = params.get("keyword_color") == "accent"
    needs_timings = (
        effect != "none" or grow > 0 or pop > 0 or gradient
        or shape in {"boxes", "underline", "marker"}
        or params["keyword_sweep_ms"] > 0 or params["word_fade_ms"] > 0
    )
    timings = display_word_timings(cue) if needs_timings else None
    if timings is not None and len(timings) != count:
        timings = None
    if not timings and params.get("neon_flicker"):
        # Néon blinks even without word timings: the whole caption at once.
        timings = [(start_us, end_us)] * count

    def pack(states: list[list], attrs: list[list]) -> dict[str, Any]:
        return {"words": states, "attrs": attrs, "keywords": sorted(keywords)}

    def colour_of(index: int) -> str:
        if accent_keyword and index in keywords:
            return "accent"
        return f"palette{index % palette}" if palette else "base"

    def recolour(state: list, index: int) -> list:
        """Palette / accent keyword replace the plain text colour."""

        own = colour_of(index)
        if own != "base":
            if state[0] == "base":
                state[0] = own
            if state[1] == "base":
                state[1] = own
        return state

    def extend(state: list, index: int, scale: float = 1.0, kind: str = "",
               drawn: float = 0.0, active: float = 0.0) -> list:
        """Extra fields (V0.4.9.6), only for the styles that use them:
        [visual scale, tilt, shape, shape drawn part, shape active mix]."""

        if not extras:
            return state
        angle = (tilt if index % 2 == 0 else -tilt) if tilt else 0.0
        return state + [round(scale, 3), angle, kind, _q(drawn), _q(active)]

    if not timings:
        # No word timings: the caption is shown at once, keyword already lit.
        states = []
        for index in range(count):
            state = list(_FULL)
            if effect == "emphasis" and index in keywords:
                state[1], state[2] = "accent", 1.0
            if index in keywords and not gradient and effect != "emphasis":
                if params["keyword_ghost"]:
                    state[0] = state[1] = "pending"
                elif params["keyword_sweep_ms"] > 0:
                    state[5], state[6] = "accent", 1.0
            if gradient:
                state[0] = state[1] = "pending"
                state[5], state[6] = "gradient", 1.0
            kind, drawn = "", 0.0
            if shape == "boxes":
                kind, drawn = "boxes", 1.0
            elif shape == "marker" and index in keywords:
                kind, drawn = "marker", 1.0
                state[5], state[6] = "marker_text", 1.0
            states.append(extend(recolour(state, index), index, 1.0, kind, drawn))
        return [(start_us, end_us, pack(states, attributes))]

    starts = [max(start_us, min(end_us, timing[0])) for timing in timings]
    starts[0] = start_us
    for index in range(1, count):
        starts[index] = max(starts[index], starts[index - 1])
    # End of each spoken word (gradient fill): its Whisper end, never past
    # the next word, at least 80 ms.
    ends = []
    for index in range(count):
        limit = starts[index + 1] if index + 1 < count else end_us
        own_end = min(limit, end_us, max(starts[index], timings[index][1]))
        ends.append(max(starts[index] + 80_000, own_end))
    _snap, frame_us = _frame_snapper(project)
    fade = params["word_fade_ms"] * 1000
    sweep = params["keyword_sweep_ms"] * 1000
    moments = {start_us}

    def fit(origin: int, length: int) -> int:
        """An animation always ends one frame before the caption does
        (V0.4.9.9): a keyword said at the very end used to keep its sweep or
        growth unfinished."""

        if length <= 0:
            return 0
        room = end_us - frame_us - origin
        if room < frame_us:
            return 0
        return min(length, room)

    def ramp(origin: int, length: int, cap: int = 4) -> None:
        length = fit(origin, length)
        moments.add(origin)
        if length > 0:
            steps = max(1, min(cap, ceil(length / frame_us)))
            for step in range(1, steps + 1):
                moments.add(origin + length * step // steps)

    def stepped(origin: int, length: int, cap: int) -> None:
        """Ramp sampled « ahead »: the first image already shows 1/steps."""

        length = fit(origin, length)
        moments.add(origin)
        if length > 0:
            for step in range(1, cap):
                moments.add(origin + length * step // cap)
            moments.add(origin + length)

    def ahead(index: int, moment: int, origin: int, length: int, cap: int) -> float:
        length = fit(origin, length)
        if moment < origin:
            return 0.0
        if length <= 0:
            return 1.0
        step = min(cap, int((moment - origin) * cap // length) + 1)
        return step / cap

    ghost = bool(params["keyword_ghost"])
    for index in range(count):
        ramp(starts[index], fade, params["fade_steps"])
    for index in keywords:
        ramp(starts[index], grow, params["grow_steps"])
    # Balayage works with every style since V0.4.9.9 (not only Emphasis /
    # mots à venir).
    if effect == "emphasis" or (sweep > 0 and not ghost):
        for index in keywords:
            ramp(starts[index], sweep or fade, params["grow_steps"])
    if pop > 0:
        for index in range(count):
            length = fit(starts[index], pop)
            moments.add(starts[index])
            if length > 0:
                if params["word_pop_steps"] == 3:
                    moments.add(starts[index] + length // 2)
                moments.add(starts[index] + length)
    if shape in {"boxes", "underline"}:
        for index in range(count):
            moments.add(starts[index])
            if shape == "underline":
                stepped(starts[index], shape_length, params["grow_steps"])
    if shape == "marker":
        for index in keywords:
            stepped(starts[index], shape_length, params["grow_steps"])
    if gradient:
        for index in range(count):
            stepped(starts[index], ends[index] - starts[index], params["sweep_steps"])
    flicker = []
    if params.get("neon_flicker"):
        # Neon tube: on, off, on — then one short flicker when long enough.
        flicker = [
            (start_us + 2 * frame_us, start_us + 4 * frame_us, 0.25),
        ]
        duration = end_us - start_us
        if duration > 1_200_000:
            middle = start_us + duration * 3 // 5
            flicker.append((middle, middle + 2 * frame_us, 0.7))
        for begin, finish, _level in flicker:
            moments.update((begin, finish))
    typing = []
    if effect == "typewriter":
        lengths = [max(1, len(split_graphemes(word))) for word in words]
        total = sum(lengths)
        budget = max(count, MAX_TYPEWRITER_STATES)
        for index in range(count):
            word_end = starts[index + 1] if index + 1 < count else end_us
            typing_end = min(word_end, max(starts[index] + 1_000, timings[index][1]))
            steps = max(1, min(lengths[index], round(lengths[index] * budget / total)))
            typing.append((typing_end, steps, lengths[index]))
            for step in range(steps):
                moments.add(starts[index] + (typing_end - starts[index]) * step // steps)

    def progress(index: int, moment: int, length: int) -> float:
        if index >= count or moment < starts[index]:
            return 0.0
        length = fit(starts[index], length)
        if length <= 0:
            return 1.0
        return _smooth((moment - starts[index]) / length)

    grow_visual = bool(params.get("grow_visual")) and grow > 0

    def grown_at(moment: int) -> dict[int, float]:
        return {
            index: (
                0.0 if moment < starts[index]
                else 1.0 if fit(starts[index], grow) <= 0
                else _grow_curve((moment - starts[index]) / fit(starts[index], grow))
            )
            for index in keywords
        }

    def attributes_at(moment: int) -> list[list]:
        if grow <= 0:
            return attributes
        if grow_visual:
            # V0.4.9.7: the line takes its final layout as soon as the
            # keyword is said; the growth itself is drawn by scaling the
            # final word images (no new DirectWrite render per step).
            spoken = {index: (0.0 if moment < starts[index] else 1.0) for index in keywords}
            return _layout_attributes(params, keywords, lines, spoken)
        return _layout_attributes(params, keywords, lines, grown_at(moment))

    def grow_ratios(moment: int) -> list[float]:
        if not grow_visual:
            return [1.0] * count
        curve = _layout_attributes(params, keywords, lines, grown_at(moment))
        final = attributes_at(moment)
        return [
            round(curve[index][0] / final[index][0], 3) if final[index][0] else 1.0
            for index in range(count)
        ]

    def pop_scale(index: int, moment: int) -> float:
        length = fit(starts[index], pop) if index < count else 0
        if length <= 0 or moment < starts[index]:
            return 1.0
        elapsed = moment - starts[index]
        if elapsed >= length:
            return 1.0
        if params["word_pop_steps"] == 3 and elapsed < length // 2:
            return params["word_pop_from"]
        return params["word_pop_peak"]

    def state_at(moment: int) -> list[list]:
        states = []
        ratios = grow_ratios(moment)
        level = 1.0
        for begin, finish, value in flicker:
            if begin <= moment < finish:
                level = value
        for index in range(count):
            state = list(_FULL)
            spoken = progress(index, moment, fade)
            current = _q(spoken - progress(index + 1, moment, fade))
            if effect in {"highlight", "karaoke"}:
                state[1] = "accent" if effect == "highlight" else "pill_text"
                state[2] = current
                if effect == "karaoke":
                    state[7] = current
            elif effect == "pending":
                state[0], state[1], state[2] = "pending", "base", _q(spoken)
                if index in keywords:
                    if ghost:
                        # Podcast « fantôme »: the keyword stays translucent.
                        state[1], state[2] = "pending", 0.0
                    elif sweep > 0:
                        state[5], state[6] = "accent", _q(progress(index, moment, sweep))
            elif effect == "reveal":
                state[3] = _q(spoken)
            elif effect == "emphasis" and index in keywords:
                if sweep > 0:
                    state[5], state[6] = "accent", _q(progress(index, moment, sweep))
                else:
                    state[1], state[2] = "accent", _q(spoken)
            elif effect == "typewriter":
                typing_end, steps, length = typing[index]
                if moment < starts[index]:
                    state[3] = 0.0
                elif moment < typing_end:
                    step = (moment - starts[index]) * steps // max(1, typing_end - starts[index])
                    state[4] = _q(round(length * (step + 1) / steps) / length)
            elif effect == "none" and fade > 0:
                # « Fondu » on a whole-sentence style: each word fades in
                # when it is said (V0.4.9.9).
                state[3] = _q(spoken)
            # Keyword options for every style (V0.4.9.9).
            if index in keywords and not gradient and effect not in {"emphasis", "pending"}:
                if ghost:
                    state[0] = state[1] = "pending"
                    state[2] = 0.0
                elif sweep > 0:
                    state[5], state[6] = "accent", _q(progress(index, moment, sweep))
            if gradient:
                # Dull word, then a gradient fill crossing it while it is said.
                state[0] = state[1] = "pending"
                state[2] = 0.0
                state[5] = "gradient"
                state[6] = _q(ahead(
                    index, moment, starts[index], ends[index] - starts[index],
                    params["sweep_steps"],
                ))
            kind, drawn, active = "", 0.0, 0.0
            if shape == "boxes":
                kind, drawn, active = "boxes", 1.0, current
            elif shape == "underline" and current > 0.0:
                kind, active = "underline", 1.0
                drawn = ahead(index, moment, starts[index], shape_length, params["grow_steps"])
            elif shape == "marker" and index in keywords:
                drawn = ahead(index, moment, starts[index], shape_length, params["grow_steps"])
                if drawn > 0.0:
                    kind, active = "marker", 1.0
                    state[5], state[6] = "marker_text", _q(drawn)
            if level < 1.0:
                state[3] = _q(float(state[3]) * level)
            states.append(extend(
                recolour(state, index), index, pop_scale(index, moment) * ratios[index],
                kind, drawn, active,
            ))
        return states

    slices: list[list] = []
    for moment in sorted(m for m in moments if start_us <= m < end_us):
        states, attrs = state_at(moment), attributes_at(moment)
        if slices and slices[-1][2] == states and slices[-1][3] == attrs:
            continue
        slices.append([moment, None, states, attrs])
    result = []
    for position, (moment, _finish, states, attrs) in enumerate(slices):
        finish = slices[position + 1][0] if position + 1 < len(slices) else end_us
        if finish > moment:
            result.append((moment, finish, pack(states, attrs)))
    return result or None


def subtitle_word_states(
    project: Project, cue: SubtitleCue
) -> list[tuple[int, int, dict[str, Any]]] | None:
    """Time slices of a caption for its word-by-word effect.

    Returns None when the caption is shown at once (no effect, or no
    reliable word timings).  Slices always cover the whole caption.
    """

    project = _cue_view(project, cue)
    params = layout_parameters(project)
    if params["active"]:
        return _layout_states(project, cue, params)
    effect = project.subtitle_track.word_effect
    if effect == "none" or cue.end_us <= cue.start_us:
        return None
    timings = display_word_timings(cue)
    if not timings:
        return None
    start_us, end_us = cue.start_us, cue.end_us
    count = len(timings)
    starts = [max(start_us, min(end_us, timing[0])) for timing in timings]
    starts[0] = start_us
    for index in range(1, count):
        starts[index] = max(starts[index], starts[index - 1])
    slices: list[tuple[int, int, dict[str, Any]]] = []

    def add(begin: int, finish: int, state: dict[str, Any]) -> None:
        begin, finish = max(start_us, begin), min(end_us, finish)
        if finish > begin:
            slices.append((begin, finish, state))

    if effect == "emphasis":
        target = emphasis_index(cue.text)
        if target is None or target >= count:
            return None
        lit_at = starts[target] if target else start_us
        add(start_us, lit_at, {"lit": False, "word": target})
        add(lit_at, end_us, {"lit": True, "word": target})
    elif effect == "typewriter":
        words = caption_words(cue.text)
        lengths = [max(1, len(split_graphemes(word))) for word in words]
        total = sum(lengths)
        budget = max(count, MAX_TYPEWRITER_STATES)
        for index in range(count):
            word_start = starts[index]
            word_end = starts[index + 1] if index + 1 < count else end_us
            typing_end = min(word_end, max(word_start + 1_000, timings[index][1]))
            steps = max(1, min(lengths[index], round(lengths[index] * budget / total)))
            for step in range(steps):
                shown = round(lengths[index] * (step + 1) / steps)
                begin = word_start + (typing_end - word_start) * step // steps
                finish = (
                    word_start + (typing_end - word_start) * (step + 1) // steps
                    if step + 1 < steps
                    else word_end
                )
                add(begin, finish, {"word": index, "chars": shown})
    else:  # highlight, karaoke, reveal, pending: one slice per spoken word
        for index in range(count):
            finish = starts[index + 1] if index + 1 < count else end_us
            add(starts[index], finish, {"active": index})
    return slices or None


def _state_layer(
    project: Project,
    cue: SubtitleCue,
    base: TitleClip,
    index: int,
    begin: int,
    finish: int,
    state: dict[str, Any],
) -> TitleClip:
    layer = deepcopy(base)
    layer.id = f"{subtitle_layer_id(cue)}{SUBTITLE_STATE_SEPARATOR}{index}"
    layer.timeline_start_us = begin
    layer.duration_us = max(1_000, finish - begin)
    if "words" in state:
        params = layout_parameters(project)
        layer._subtitle_render = {
            "contract": WORD_LAYOUT_CONTRACT,
            "engine": "layout",
            "attrs": state["attrs"],
            "state": state["words"],
            "colors": {**_effect_colors(project), **_layout_colors(project, params)},
            "keyword_attr": keyword_attribute(params),
        }
        gap = word_gap_scale(params)
        if gap != 1.0:
            layer._subtitle_render["gap_scale"] = gap
        return layer
    layer._subtitle_render = {
        "contract": WORD_RENDER_CONTRACT,
        "effect": project.subtitle_track.word_effect,
        "state": dict(state),
        "colors": _effect_colors(project),
        "emphasis": emphasis_index(cue.text),
    }
    return layer


# ---------------------------------------------------------------------------
# Frame grid + fast lookup (V0.4.8.5)


def _frame_snapper(project: Project):
    """Snap a time to the sequence frame grid (24, 25, 29.97, 30, 50, 60…).

    Monitor and export then switch captions and word states on exactly the
    same frame, whatever the frame rate.
    """

    numerator = max(1, int(project.settings.fps_numerator))
    denominator = max(1, int(project.settings.fps_denominator))
    duration = Fraction(1_000_000 * denominator, numerator)

    def snap(value: int) -> int:
        return int(round(round(Fraction(max(0, int(value))) / duration) * duration))

    return snap, max(1, int(round(duration)))


def _cue_slices(project: Project, cue: SubtitleCue, snap=None, frame_us: int = 0):
    """[(begin, finish, state index or None, state)] snapped to frames."""

    project = _cue_view(project, cue)
    if snap is None:
        snap, frame_us = _frame_snapper(project)
    begin_cue, end_cue = snap(cue.start_us), snap(cue.end_us)
    if end_cue <= begin_cue:
        end_cue = begin_cue + frame_us
    states = subtitle_word_states(project, cue)
    if not states:
        return [(begin_cue, end_cue, None, None)]
    snapped: list[tuple[int, int, dict[str, Any]]] = []
    for index, (begin, _finish, state) in enumerate(states):
        moment = begin_cue if index == 0 else max(begin_cue, min(end_cue, snap(begin)))
        if snapped and moment <= snapped[-1][0]:
            # Two states inside one frame: the later (more advanced) one wins.
            snapped[-1] = (snapped[-1][0], index, state)
        else:
            snapped.append((moment, index, state))
    slices = []
    for position, (moment, index, state) in enumerate(snapped):
        finish = snapped[position + 1][0] if position + 1 < len(snapped) else end_cue
        if finish > moment:
            slices.append((moment, finish, index, state))
    return slices or [(begin_cue, end_cue, None, None)]


def _motion_slot(effect_id: str, project: Project):
    from cuvio.core.title_animation import TitleAnimationSlot
    from cuvio.core.title_animation_catalog import (
        title_animation_definition, title_animation_duration_frames,
    )

    definition = title_animation_definition(effect_id)
    if definition is None:
        return None
    # Catalogue durations are authored at 30 i/s: keep the same seconds at
    # 24 or 60 i/s.
    fps = project.settings.fps_numerator / max(1, project.settings.fps_denominator)
    frames = title_animation_duration_frames(
        definition, project.subtitle_track.animation_speed_percent
    )
    parameters = {"direction": definition.default_direction} if definition.default_direction else {}
    return TitleAnimationSlot(
        effect_id=effect_id,
        duration_frames=max(1, round(frames * fps / 30.0)),
        parameters=parameters,
    )


# Two captions closer than this are « chained » (no fade between them).
CHAIN_GAP_US = 160_000


def _chain_flags(cues: list[SubtitleCue]) -> dict[int, tuple]:
    """id(cue) -> (cue, joined before, joined after), for sorted cues."""

    flags: dict[int, tuple] = {}
    for position, cue in enumerate(cues):
        before = after = False
        for other in cues[max(0, position - 3):position + 4]:
            if other is cue or other.id == cue.id:
                continue
            if other.start_us < cue.start_us and cue.start_us - CHAIN_GAP_US <= other.end_us:
                before = True
            if cue.start_us < other.start_us <= cue.end_us + CHAIN_GAP_US:
                after = True
        flags[id(cue)] = (cue, before, after)
    return flags


def _chained(project: Project, cue: SubtitleCue) -> tuple[bool, bool]:
    """(a caption ends just before this one, another starts just after).

    Read from the last cue index (V0.4.9.8): rebuilding its key for every
    word state made a 3000-caption export 3x slower.
    """

    cue = getattr(cue, "_origin", cue)
    index = _INDEX_CACHE.get("index")
    found = index.chains.get(id(cue)) if index is not None else None
    if found is None or found[0] is not cue:
        index = _cue_index(project)
        found = index.chains.get(id(cue))
    if found is None or found[0] is not cue:
        return False, False
    return found[1], found[2]


def _apply_motion(
    project: Project, layer: TitleClip, cue_begin: int, cue_end: int, begin: int,
    cue: SubtitleCue | None = None,
) -> TitleClip:
    """Entry / exit motion of the whole caption (V0.4.9.0).

    Uses the title animation engine (same easing in player and export).  A
    word-state layer plays the slice of the caption animation it covers:
    the animation clock starts at the caption, not at each word.
    """

    track = project.subtitle_track
    if track.entry_animation == "none" and track.exit_animation == "none":
        return layer
    from cuvio.core.title_animation import duration_us_to_frames, time_us_to_frame_index

    numerator = project.settings.fps_numerator
    denominator = project.settings.fps_denominator
    entry, exit_ = track.entry_animation, track.exit_animation
    if cue is not None and (entry == "fade_in" or exit_ == "fade_out"):
        # Chained captions (V0.4.9.7): fading out then in again between two
        # captions that follow each other made the text blink, and ate most
        # of a short caption. The text is simply replaced instead.
        joined_before, joined_after = _chained(project, cue)
        if entry == "fade_in" and joined_before:
            entry = "none"
        if exit_ == "fade_out" and joined_after:
            exit_ = "none"
    if entry != "none":
        layer.animation.entry = _motion_slot(entry, project)
    if exit_ != "none":
        layer.animation.exit = _motion_slot(exit_, project)
    layer._animation_preview_source_frames = max(
        1, duration_us_to_frames(cue_end - cue_begin, numerator, denominator)
    )
    layer._animation_preview_offset_frames = time_us_to_frame_index(
        max(0, begin - cue_begin), numerator, denominator
    )
    return layer


def _layer_for_slice(project, cue, base, begin, finish, index, state, bounds=None) -> TitleClip:
    project = _cue_view(project, cue)
    if index is None:
        layer = base
        layer.timeline_start_us = begin
        layer.duration_us = max(1_000, finish - begin)
    else:
        layer = _state_layer(project, cue, base, index, begin, finish, state)
    cue_begin, cue_end = bounds if bounds is not None else (begin, finish)
    return _apply_motion(project, layer, cue_begin, cue_end, begin, cue)


# V0.13.4 : couches déjà calculées d'un sous-titre. Pendant la lecture, le
# lecteur redemande les mêmes couches à chaque image ; Typewriter en a jusqu'à
# 32 par sous-titre, chacune recopiant le style : le fil de l'interface
# passait plus de 30 ms par image à les reconstruire.
_LAYER_MEMO: OrderedDict[tuple, tuple[TitleClip, ...]] = OrderedDict()
# V0.13.9 : 96 sous-titres ne suffisaient pas (préparation de 300 images
# d'avance : tout était recalculé à chaque fois) ; verrou : le fil de
# préparation s'en sert aussi.
_LAYER_MEMO_SIZE = 1024
_LAYER_MEMO_LOCK = threading.Lock()
# V0.13.8 : pendant une image du lecteur, le réglage de la piste ne change pas ;
# sa signature (to_dict + JSON) n'est calculée qu'une fois par image au lieu
# d'une fois par sous-titre demandé (28 fois).
_SIGNATURE_SCOPE = threading.local()


@contextmanager
def signature_scope():
    previous = getattr(_SIGNATURE_SCOPE, "memo", None)
    if previous is None:
        _SIGNATURE_SCOPE.memo = {}
    try:
        yield
    finally:
        if previous is None:
            _SIGNATURE_SCOPE.memo = None


def _track_signature(track) -> str:
    memo = getattr(_SIGNATURE_SCOPE, "memo", None)
    if memo is None:
        return json.dumps(track.to_dict(), sort_keys=True, default=str)
    value = memo.get(id(track))
    if value is None:
        value = memo[id(track)] = json.dumps(track.to_dict(), sort_keys=True, default=str)
    return value


def _layers_key(project: Project, cue: SubtitleCue) -> tuple:
    settings = project.settings
    return (
        id(cue), cue.id, cue.start_us, cue.end_us, cue.text,
        tuple((word.start_us, word.end_us, word.text) for word in cue.words),
        json.dumps(cue.look, sort_keys=True, default=str) if cue.look else "",
        _track_signature(project.subtitle_track),
        settings.width, settings.height, settings.fps_numerator, settings.fps_denominator,
        _chained(project, cue),
    )


def subtitle_cue_layers(project: Project, cue: SubtitleCue) -> tuple[TitleClip, ...]:
    """Every native layer of one caption (one, or one per word state)."""

    key = _layers_key(project, cue)
    with _LAYER_MEMO_LOCK:
        cached = _LAYER_MEMO.get(key)
        if cached is not None:
            _LAYER_MEMO.move_to_end(key)
            return cached
    layers = _build_cue_layers(project, cue)
    with _LAYER_MEMO_LOCK:
        _LAYER_MEMO[key] = layers
        while len(_LAYER_MEMO) > _LAYER_MEMO_SIZE:
            _LAYER_MEMO.popitem(last=False)
    return layers


def _punctuation_view(project: Project, cue: SubtitleCue) -> SubtitleCue:
    """V0.13.10 : le sous-titre tel qu'il s'affiche quand la ponctuation faible
    est masquée (texte et mots chronométrés suivent, le projet reste intact)."""

    track = cue_track(project.subtitle_track, cue)
    if not track.hide_punctuation:
        return cue
    strong = bool(track.hide_all_punctuation)
    from dataclasses import replace

    from cuvio.core.models import SubtitleWord
    from cuvio.core.subtitle_lines import strip_punctuation, strip_word_punctuation

    text = strip_punctuation(cue.text, strong)
    words = [
        SubtitleWord(strip_word_punctuation(word.text, strong), word.start_us, word.end_us,
                     word.probability)
        for word in cue.words
        if strip_word_punctuation(word.text, strong)
    ]
    view = replace(cue, text=text, words=words)
    # Les enchaînements (fondus entre sous-titres voisins) se lisent sur l'original.
    view._origin = cue
    return view


def _build_cue_layers(project: Project, cue: SubtitleCue) -> tuple[TitleClip, ...]:
    cue = _punctuation_view(project, cue)
    slices = _cue_slices(project, cue)
    base = subtitle_title_layer(project, cue)
    bounds = (slices[0][0], slices[-1][1])
    if len(slices) == 1 and slices[0][2] is None:
        return (_layer_for_slice(project, cue, base, *slices[0], bounds=bounds),)
    layers = tuple(
        _layer_for_slice(project, cue, base, begin, finish, index, state, bounds=bounds)
        for begin, finish, index, state in slices
    )
    _share_wrap_scales(layers)
    return layers


def _share_wrap_scales(layers) -> None:
    """V0.13.8 : tous les états d'un sous-titre coupent leurs lignes au même
    endroit, calculé avec la taille maximale de chaque mot (mot clé qui grandit),
    pour qu'aucun mot ne saute d'une ligne à l'autre pendant l'animation."""

    specs = [
        layer._subtitle_render for layer in layers
        if getattr(layer, "_subtitle_render", None)
        and layer._subtitle_render.get("engine") == "layout"
    ]
    if len(specs) < 2:
        return
    count = len(specs[0].get("attrs") or [])
    if not count or any(len(spec.get("attrs") or []) != count for spec in specs):
        return
    scales = [max(float(spec["attrs"][i][0]) for spec in specs) for i in range(count)]
    if all(abs(float(spec["attrs"][i][0]) - scales[i]) < 1e-6
           for spec in specs for i in range(count)):
        return   # aucun mot ne change de taille : rien ne peut sauter
    rounded = [round(value, 4) for value in scales]
    for spec in specs:
        spec["wrap_scales"] = rounded


def _cue_renderable(cue: SubtitleCue) -> bool:
    return bool(caption_display_text(cue.text)) and cue.end_us > cue.start_us


class _CueIndex:
    """Sorted starts for O(log n) lookups with thousands of captions."""

    def __init__(self, cues: list[SubtitleCue]) -> None:
        ordered = sorted(
            (cue for cue in cues if _cue_renderable(cue)),
            key=lambda cue: (cue.start_us, cue.end_us),
        )
        self.cues = ordered
        self.starts = [cue.start_us for cue in ordered]
        self.chains = _chain_flags(ordered)
        self.longest = max((cue.end_us - cue.start_us for cue in ordered), default=0)


_INDEX_CACHE: dict[str, Any] = {"key": None, "index": None}


def _cue_index(project: Project) -> _CueIndex:
    cues = project.subtitles
    # Identity + times: cheap even for thousands of cues, and safe if a cue
    # object is replaced or re-timed in place.
    key = (id(cues), tuple(map(id, cues)), tuple((c.start_us, c.end_us) for c in cues))
    if _INDEX_CACHE["key"] != key:
        _INDEX_CACHE["key"] = key
        _INDEX_CACHE["index"] = _CueIndex(cues)
    return _INDEX_CACHE["index"]


def _candidates(project: Project, position: int, frame_us: int, forward: bool):
    index = _cue_index(project)
    first = bisect_left(index.starts, position - index.longest - 2 * frame_us)
    if forward:
        return index.cues[first:]
    last = bisect_right(index.starts, position + 2 * frame_us)
    return index.cues[first:last]


def renderable_subtitle_titles(project: Project) -> tuple[TitleClip, ...]:
    """Return the native layers enabled for both monitor and export."""

    track = project.subtitle_track
    if not (track.burn_in and track.visible):
        return ()
    layers: list[TitleClip] = []
    for cue in _cue_index(project).cues:
        layers.extend(subtitle_cue_layers(project, cue))
    return tuple(layers)


def active_subtitle_titles(
    project: Project,
    position_us: int,
) -> tuple[TitleClip, ...]:
    """Return active native layers while preserving overlapping SRT cues."""

    position = max(0, int(position_us))
    if not (project.subtitle_track.burn_in and project.subtitle_track.visible):
        return ()
    _snap, frame_us = _frame_snapper(project)
    active: list[TitleClip] = []
    for cue in _candidates(project, position, frame_us, forward=False):
        # Mêmes couches que l'export, déjà calculées (V0.13.4).
        for layer in subtitle_cue_layers(project, cue):
            if layer.timeline_start_us <= position < layer.timeline_end_us:
                active.append(layer)
                break
    return tuple(active)


def nearby_subtitle_titles(
    project: Project,
    position_us: int,
    *,
    limit: int = 2,
) -> tuple[TitleClip, ...]:
    """Small deterministic warm-up window used by the monitor.

    Rendering every cue before Play would recreate the old multi-second start
    delay.  The active layer and the next few ones are enough to keep the
    first playback seconds responsive; the disk cache serves later revisits.
    """

    if not (project.subtitle_track.burn_in and project.subtitle_track.visible):
        return ()
    position = max(0, int(position_us))
    wanted = max(1, int(limit))
    _snap, frame_us = _frame_snapper(project)
    layers: list[TitleClip] = []
    for cue in _candidates(project, position, frame_us, forward=True):
        if cue.end_us + frame_us <= position:
            continue
        for layer in subtitle_cue_layers(project, cue):
            if layer.timeline_end_us > position:
                layers.append(layer)
                if len(layers) >= wanted:
                    return tuple(layers)
    return tuple(layers)


def upcoming_first_layers(
    project: Project, position_us: int, *, cues: int = 6
) -> tuple[TitleClip, ...]:
    """First image of the next captions (V0.5.0): prepared early so a caption
    never starts blank while the states of the current one are rendered."""

    if not (project.subtitle_track.burn_in and project.subtitle_track.visible):
        return ()
    position = max(0, int(position_us))
    _snap, frame_us = _frame_snapper(project)
    layers: list[TitleClip] = []
    for cue in _candidates(project, position, frame_us, forward=True):
        if cue.start_us <= position:
            continue
        cue_layers = subtitle_cue_layers(project, cue)
        if cue_layers:
            layers.append(cue_layers[0])
        if len(layers) >= cues:
            break
    return tuple(layers)


def band_sample_layer(layer: TitleClip, line_count: int) -> TitleClip:
    """Tallest possible caption of ``line_count`` lines (export strip size).

    A laid-out caption can hold bigger keywords and wrap one more line.
    """

    sample = deepcopy(layer)
    spec = getattr(layer, "_subtitle_render", None) or {}
    sample.id = f"subtitle-band-sample:{line_count}"
    if spec.get("engine") == "layout":
        lines = line_count + 1
        sample.text = "\n".join(["ÉgjpqyÀ|"] * lines)
        sample._subtitle_render = {
            **spec,
            "attrs": [list(spec.get("keyword_attr") or [1.0, 0, None])] * lines,
            "state": [list(_FULL)] * lines,
        }
    else:
        sample._subtitle_render = None
        sample.text = "\n".join(["ÉgjpqyÀ|"] * line_count)
    return sample


__all__ = [
    "LAYOUT_PARAMETER_DEFAULTS",
    "band_sample_layer",
    "caption_keywords",
    "layout_parameters",
    "title_case_text",
    "FALLBACK_SUBTITLE_FONT",
    "SUBTITLE_LAYER_ID_PREFIX",
    "resolve_subtitle_font",
    "subtitle_font_available",
    "SUBTITLE_STATE_SEPARATOR",
    "active_subtitle_titles",
    "caption_display_text",
    "caption_words",
    "display_word_timings",
    "emphasis_index",
    "nearby_subtitle_titles",
    "renderable_subtitle_titles",
    "subtitle_cue_id",
    "subtitle_cue_layers",
    "preview_subtitle_project",
    "subtitle_layer_id",
    "subtitle_title_layer",
    "subtitle_word_states",
]
