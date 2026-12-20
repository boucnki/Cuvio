from __future__ import annotations

from copy import deepcopy

import re
from difflib import SequenceMatcher
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from cuvio.core.title_animation_catalog import TITLE_ANIMATION_CATALOG

from .title import TitleStyle


# ---------------------------------------------------------------------------
# Text helpers


def normalize_caption_text(text: str) -> str:
    """Canonical form used to compare a caption with its word timings.

    Line breaks, repeated spaces and the spaces Whisper leaves around French
    punctuation and apostrophes are not meaningful for that comparison.
    """

    # « *mot* » marks the emphasised word (V0.4.8.4): not part of the words.
    value = " ".join(str(text).replace("\n", " ").replace("*", "").split())
    value = re.sub(r"\s*[’']\s*", "'", value)
    value = re.sub(r"(?<=\w)\s*-\s*(?=\w)", "-", value)
    value = re.sub(r"\s+([,.;:!?…])", r"\1", value)
    value = re.sub(r"([¿¡«])\s+", r"\1", value)
    value = re.sub(r"\s+(»)", r"\1", value)
    return value.strip().casefold()


def _display_words(text: str) -> list[str]:
    return str(text).replace("*", "").split()


def _comparable(value: str) -> str:
    return re.sub(r"\s+", "", str(value).casefold().replace("’", "'").replace("*", ""))


def _loose(value: str) -> str:
    return _comparable(value).strip(".,;:!?…«»\"()")


# ---------------------------------------------------------------------------
# Word timings (V0.4.8.0 contract, used for real in V0.4.8.4)


@dataclass(slots=True)
class SubtitleWord:
    """One spoken word with its own timing, as measured by Whisper."""

    text: str
    start_us: int
    end_us: int
    probability: float | None = None

    def __post_init__(self) -> None:
        self.text = str(self.text).strip()
        self.start_us = max(0, int(self.start_us))
        self.end_us = max(self.start_us + 1_000, int(self.end_us))
        if self.probability is not None:
            self.probability = max(0.0, min(1.0, float(self.probability)))

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "text": self.text,
            "start_us": self.start_us,
            "end_us": self.end_us,
        }
        if self.probability is not None:
            data["probability"] = round(self.probability, 4)
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SubtitleWord:
        probability = data.get("probability")
        return cls(
            text=str(data.get("text", "")),
            start_us=int(data.get("start_us", 0)),
            end_us=int(data.get("end_us", 1_000)),
            probability=None if probability is None else float(probability),
        )


def words_text(words: list[SubtitleWord]) -> str:
    return " ".join(word.text for word in words if word.text)


# ---------------------------------------------------------------------------
# Cues

# Track settings a single caption may override (V0.4.9.11).
CUE_LOOK_KEYS = frozenset({
    "style_id", "style", "style_parameters", "word_effect", "entry_animation",
    "exit_animation", "animation_speed_percent", "position_y_percent",
})


@dataclass
class SubtitleCue:
    """One editable subtitle stored on the project timeline."""

    start_us: int
    end_us: int
    text: str
    id: str = field(default_factory=lambda: str(uuid4()))
    # Optional word timings.  Empty for SRT imports and hand-typed cues.
    words: list[SubtitleWord] = field(default_factory=list)
    # Own look of this caption (V0.4.9.11): track settings it overrides
    # (style_id, style, style_parameters, word_effect, entry/exit animation,
    # animation speed, position_y_percent). Empty = the track look.
    look: dict[str, Any] = field(default_factory=dict)
    # V0.13.3 : personne qui parle (identifiant d'un ``Speaker`` du projet).
    speaker: str = ""

    def __post_init__(self) -> None:
        self.speaker = str(self.speaker or "").strip()
        self.look = {
            str(key): value for key, value in dict(self.look or {}).items()
            if key in CUE_LOOK_KEYS
        }
        self.start_us = max(0, int(self.start_us))
        self.end_us = max(self.start_us + 1_000, int(self.end_us))
        self.text = str(self.text).strip()
        cleaned: list[SubtitleWord] = []
        for word in self.words or []:
            if not isinstance(word, SubtitleWord):
                word = SubtitleWord.from_dict(dict(word))
            if not word.text:
                continue
            start = max(self.start_us, min(word.start_us, self.end_us - 1_000))
            end = max(start + 1_000, min(word.end_us, self.end_us))
            cleaned.append(SubtitleWord(word.text, start, end, word.probability))
        cleaned.sort(key=lambda item: (item.start_us, item.end_us))
        self.words = cleaned

    # -- word timing coherence -------------------------------------------

    @property
    def has_word_timings(self) -> bool:
        return bool(self.words)

    def words_match_text(self) -> bool:
        return bool(self.words) and (
            normalize_caption_text(words_text(self.words))
            == normalize_caption_text(self.text)
        )

    def display_word_timings(self) -> list[tuple[int, int]] | None:
        """(start, end) of every displayed word (V0.4.8.4).

        Whisper tokens are glued back (« c » + « 'est » = « c'est ») until
        they spell each displayed word.  None when they no longer match.
        """

        shown = _display_words(self.text)
        if not self.words or not shown:
            return None
        timings: list[tuple[int, int]] = []
        index = 0
        for word in shown:
            target = _comparable(word)
            built, start, end = "", None, None
            while index < len(self.words) and len(_comparable(built)) < len(target):
                token = self.words[index]
                start = token.start_us if start is None else start
                built += token.text
                end = token.end_us
                index += 1
            if _comparable(built) != target or start is None or end is None:
                return None
            timings.append((int(start), int(end)))
        if any(
            any(char.isalnum() for char in token.text) for token in self.words[index:]
        ):
            return None
        return timings

    def _realigned_words(self, new_text: str) -> list[SubtitleWord]:
        """Keep the timings of unchanged words when the text is corrected.

        « le ciel n'est pas » → « le son n'est pas » keeps every timing;
        replaced or added words share the time of what they replace.
        """

        timings = self.display_word_timings()
        old = _display_words(self.text)
        new = _display_words(new_text)
        if not timings or not new:
            return []
        matcher = SequenceMatcher(
            None, [_loose(word) for word in old], [_loose(word) for word in new],
            autojunk=False,
        )
        result: list[SubtitleWord] = []
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == "equal":
                for offset in range(j2 - j1):
                    start, end = timings[i1 + offset]
                    result.append(SubtitleWord(new[j1 + offset], start, end))
                continue
            if j2 <= j1:
                continue  # deleted words: their time simply stays silent
            if i2 > i1:
                begin, finish = timings[i1][0], timings[i2 - 1][1]
            else:
                begin = timings[i1 - 1][1] if i1 > 0 else self.start_us
                finish = timings[i1][0] if i1 < len(timings) else self.end_us
                if finish - begin < 80_000 * (j2 - j1):
                    if i1 > 0:
                        # No pause to fill: share the previous word's time.
                        previous_start, previous_end = timings[i1 - 1]
                        begin = (previous_start + previous_end) // 2
                        finish = max(finish, previous_end)
                    else:
                        finish = min(self.end_us, begin + 80_000 * (j2 - j1))
            step = max(1_000, (finish - begin) // (j2 - j1))
            for offset in range(j2 - j1):
                start = begin + step * offset
                result.append(SubtitleWord(new[j1 + offset], start, start + step))
        return result

    def edited(
        self,
        *,
        text: str | None = None,
        start_us: int | None = None,
        end_us: int | None = None,
    ) -> SubtitleCue:
        """Return this cue after a manual edit, keeping word timings when valid.

        * timing only → the words are re-timed proportionally ;
        * text changed → unchanged words keep their timing, corrected words
          take the time of the words they replace (V0.4.8.4).
        """

        new_text = self.text if text is None else str(text).strip()
        new_start = self.start_us if start_us is None else int(start_us)
        new_end = self.end_us if end_us is None else int(end_us)
        words: list[SubtitleWord] = []
        source_words = self.words
        if self.words and normalize_caption_text(new_text) != normalize_caption_text(self.text):
            source_words = self._realigned_words(new_text)
        if source_words:
            old_span = max(1, self.end_us - self.start_us)
            new_span = max(1_000, new_end - new_start)

            def remap(value: int) -> int:
                return new_start + round((value - self.start_us) * new_span / old_span)

            words = [
                SubtitleWord(word.text, remap(word.start_us), remap(word.end_us), word.probability)
                for word in source_words
            ]
        return SubtitleCue(
            id=self.id, start_us=new_start, end_us=new_end, text=new_text, words=words,
            look=dict(self.look), speaker=self.speaker,
        )

    def split_at(self, split_us: int) -> tuple[SubtitleCue, SubtitleCue]:
        """Split in two at a time; words follow their own timing when known."""

        split_us = max(self.start_us + 1_000, min(int(split_us), self.end_us - 1_000))
        if self.words_match_text() and len(self.words) >= 2:
            first_words = [w for w in self.words if (w.start_us + w.end_us) / 2 < split_us]
            second_words = [w for w in self.words if (w.start_us + w.end_us) / 2 >= split_us]
            if first_words and second_words:
                return (
                    SubtitleCue(
                        id=self.id, start_us=self.start_us, end_us=split_us,
                        text=words_text(first_words), words=first_words, look=dict(self.look),
                        speaker=self.speaker,
                    ),
                    SubtitleCue(
                        start_us=split_us, end_us=self.end_us,
                        text=words_text(second_words), words=second_words, look=dict(self.look),
                        speaker=self.speaker,
                    ),
                )
        tokens = self.text.replace("\n", " ").split()
        middle = max(1, len(tokens) // 2)
        first_text = " ".join(tokens[:middle]) or self.text
        second_text = " ".join(tokens[middle:]) or self.text
        return (
            SubtitleCue(id=self.id, start_us=self.start_us, end_us=split_us, text=first_text,
                        look=dict(self.look), speaker=self.speaker),
            SubtitleCue(start_us=split_us, end_us=self.end_us, text=second_text,
                        look=dict(self.look), speaker=self.speaker),
        )

    @classmethod
    def merged(cls, cues: list[SubtitleCue]) -> SubtitleCue:
        ordered = sorted(cues, key=lambda cue: (cue.start_us, cue.end_us))
        keep_words = all(cue.words_match_text() for cue in ordered)
        return cls(
            id=ordered[0].id,
            start_us=min(cue.start_us for cue in ordered),
            end_us=max(cue.end_us for cue in ordered),
            text=" ".join(cue.text.replace("\n", " ").strip() for cue in ordered),
            words=[word for cue in ordered for word in cue.words] if keep_words else [],
            look=dict(ordered[0].look),
            speaker=ordered[0].speaker,
        )

    # -- serialisation -----------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "start_us": self.start_us,
            "end_us": self.end_us,
            "text": self.text,
        }
        if self.words:
            data["words"] = [word.to_dict() for word in self.words]
        if self.look:
            data["look"] = deepcopy(self.look)
        if self.speaker:
            data["speaker"] = self.speaker
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SubtitleCue:
        raw_words = data.get("words") or []
        return cls(
            id=str(data.get("id") or uuid4()),
            start_us=int(data.get("start_us", 0)),
            end_us=int(data.get("end_us", 1_000)),
            text=str(data.get("text", "")),
            words=[
                SubtitleWord.from_dict(item) for item in raw_words if isinstance(item, dict)
            ],
            look=dict(data.get("look") or {}) if isinstance(data.get("look"), dict) else {},
            speaker=str(data.get("speaker", "") or ""),
        )


def normalized_subtitles(cues: list[SubtitleCue]) -> list[SubtitleCue]:
    """Return non-empty cues in stable timeline order."""

    return sorted(
        (cue for cue in cues if cue.text.strip()),
        key=lambda cue: (cue.start_us, cue.end_us, cue.id),
    )


# ---------------------------------------------------------------------------
# Track settings: one shared style for the whole subtitle track


# The 17 styles planned for V0.4.8.3 (visual references: Typulse Subtitle
# Factory, see docs/SOUS_TITRES_STYLES.md).  Ids are stable project data.
SUBTITLE_STYLE_IDS: tuple[str, ...] = (
    "clean", "block", "marker", "karaoke", "emphasis", "typewriter", "arch",
    "slant", "comic", "kinetic_blur", "rgb_glitch", "black_white", "slide",
    "spin", "social_pop", "creator_impact", "speed_italic", "podcast",
    # V0.4.9.6
    "hormozi", "bubble", "minimal", "highlighter", "stack", "word_boxes",
    "underline", "neon", "documentary", "gradient_karaoke", "retro_3d",
)

SUBTITLE_WORD_TIMING_MODES = ("cue", "word")

# Word-by-word effects (V0.4.8.4), driven by the Whisper word timings.
SUBTITLE_WORD_EFFECTS: tuple[str, ...] = (
    "none",        # the whole caption at once
    "highlight",   # surlignage : the spoken word takes the accent colour
    "karaoke",     # coloured pill behind the spoken word
    "emphasis",    # one key word turns to the accent colour when spoken
    "typewriter",  # letters typed as they are spoken
    "reveal",      # words appear one by one
    "pending",     # words not spoken yet are greyed
)

# Motion animations of whole captions (V0.4.9.0): the title animation
# catalogue, minus the text-atlas effects that word effects already cover.
_ATLAS_EFFECTS = {"typewriter", "word_bounce", "letter_fade"}
SUBTITLE_ENTRY_ANIMATIONS: tuple[str, ...] = ("none",) + tuple(
    item.effect_id for item in TITLE_ANIMATION_CATALOG
    if item.category == "entry" and item.effect_id not in _ATLAS_EFFECTS
)
SUBTITLE_EXIT_ANIMATIONS: tuple[str, ...] = ("none",) + tuple(
    item.effect_id for item in TITLE_ANIMATION_CATALOG if item.category == "exit"
)

# Text sizes are authored for a 1080-pixel short side and scaled with the
# sequence (vertical 1080x1920, 4K…), so a style looks the same everywhere.
SUBTITLE_REFERENCE_SHORT_SIDE = 1080


def default_subtitle_style() -> TitleStyle:
    """« Clean » : minimal white text with a soft shadow for readability."""

    return TitleStyle(
        font_family="Inter",
        font_size_px=64.0,
        font_weight=700,
        alignment="center",
        fill_rgba=(1.0, 1.0, 1.0, 1.0),
        shadow_rgba=(0.0, 0.0, 0.0, 0.55),
        shadow_offset_x_px=0.0,
        shadow_offset_y_px=3.0,
        shadow_blur_px=10.0,
        maximum_width_percent=80.0,
    )


@dataclass
class SubtitleTrackSettings:
    """How the subtitle track is shown.  Defaults change nothing visually."""

    version: int = 1
    # Burn the subtitles into the picture (player + export).  False for every
    # project made before V0.4.8: they keep looking exactly the same.
    burn_in: bool = False
    visible: bool = True
    locked: bool = False
    style_id: str = "clean"
    style: TitleStyle = field(default_factory=default_subtitle_style)
    # Vertical centre of the caption block, in % of the frame height.
    position_y_percent: float = 80.0
    max_lines: int = 2
    # Words per caption when transcribing / re-cutting (0 = automatic).
    max_words: int = 0
    # V0.13.10 : afficher les sous-titres sans virgules ni points (le texte
    # édité et les fichiers SRT gardent leur ponctuation).
    hide_punctuation: bool = False
    # V1.11.0 : masquer aussi « ? » et « ! » (aucune ponctuation à l'image).
    hide_all_punctuation: bool = False
    # V1.11.0 : deux personnes qui se répondent vite (ou parlent en même temps)
    # partagent un sous-titre, une ligne chacune précédée d'un tiret.
    dialogue_dashes: bool = True
    # Word-by-word effect (V0.4.8.4), see SUBTITLE_WORD_EFFECTS.
    word_effect: str = "none"
    # Entry / exit motion of every caption (V0.4.9.0) and its speed.
    entry_animation: str = "none"
    exit_animation: str = "none"
    animation_speed_percent: int = 100
    # « cue » = the whole caption at once ; « word » = word-by-word (V0.4.8.4).
    word_timing_mode: str = "cue"
    # Options specific to the chosen style (highlight colour, etc.).
    style_parameters: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.clamp()

    def clamp(self) -> None:
        self.version = 1
        self.burn_in = bool(self.burn_in)
        self.visible = bool(self.visible)
        self.locked = bool(self.locked)
        if self.style_id not in SUBTITLE_STYLE_IDS:
            self.style_id = "clean"
        if not isinstance(self.style, TitleStyle):
            self.style = TitleStyle.from_dict(dict(self.style or {}))
        self.style.clamp()
        self.position_y_percent = max(5.0, min(95.0, float(self.position_y_percent)))
        self.max_lines = max(1, min(4, int(self.max_lines)))
        self.max_words = max(0, min(12, int(self.max_words or 0)))
        self.hide_punctuation = bool(self.hide_punctuation)
        self.hide_all_punctuation = bool(self.hide_all_punctuation)
        if self.hide_all_punctuation:
            self.hide_punctuation = True
        self.dialogue_dashes = bool(self.dialogue_dashes)
        if self.word_effect not in SUBTITLE_WORD_EFFECTS:
            self.word_effect = "none"
        if self.entry_animation not in SUBTITLE_ENTRY_ANIMATIONS:
            self.entry_animation = "none"
        if self.exit_animation not in SUBTITLE_EXIT_ANIMATIONS:
            self.exit_animation = "none"
        try:
            speed = int(self.animation_speed_percent)
        except (TypeError, ValueError):
            speed = 100
        self.animation_speed_percent = max(25, min(400, speed))
        # The 0.4.8.0 contract field follows the effect.
        self.word_timing_mode = "cue" if self.word_effect == "none" else "word"
        if self.word_timing_mode not in SUBTITLE_WORD_TIMING_MODES:
            self.word_timing_mode = "cue"
        self.style_parameters = dict(self.style_parameters or {})

    def is_default(self) -> bool:
        return self.to_dict() == SubtitleTrackSettings().to_dict()

    def scaled_font_size_px(self, width: int, height: int) -> float:
        short_side = max(1, min(int(width), int(height)))
        return self.style.font_size_px * short_side / SUBTITLE_REFERENCE_SHORT_SIDE

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "burn_in": self.burn_in,
            "visible": self.visible,
            "locked": self.locked,
            "style_id": self.style_id,
            "style": self.style.to_dict(),
            "position_y_percent": round(self.position_y_percent, 4),
            "max_lines": self.max_lines,
            "max_words": self.max_words,
            "hide_punctuation": self.hide_punctuation,
            "word_effect": self.word_effect,
            "entry_animation": self.entry_animation,
            "exit_animation": self.exit_animation,
            "animation_speed_percent": self.animation_speed_percent,
            "word_timing_mode": self.word_timing_mode,
            "style_parameters": dict(self.style_parameters),
            # V1.11.0 : écrits seulement quand ils changent (anciens projets intacts).
            **({"hide_all_punctuation": True} if self.hide_all_punctuation else {}),
            **({} if self.dialogue_dashes else {"dialogue_dashes": False}),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> SubtitleTrackSettings:
        if not isinstance(data, dict):
            return cls()
        defaults = cls()
        style_data = data.get("style")
        return cls(
            burn_in=bool(data.get("burn_in", defaults.burn_in)),
            visible=bool(data.get("visible", defaults.visible)),
            locked=bool(data.get("locked", defaults.locked)),
            style_id=str(data.get("style_id", defaults.style_id)),
            style=(
                TitleStyle.from_dict(style_data)
                if isinstance(style_data, dict)
                else default_subtitle_style()
            ),
            position_y_percent=float(
                data.get("position_y_percent", defaults.position_y_percent)
            ),
            max_lines=int(data.get("max_lines", defaults.max_lines)),
            max_words=int(data.get("max_words", defaults.max_words) or 0),
            hide_punctuation=bool(data.get("hide_punctuation", defaults.hide_punctuation)),
            hide_all_punctuation=bool(data.get("hide_all_punctuation", False)),
            dialogue_dashes=bool(data.get("dialogue_dashes", True)),
            word_effect=str(data.get("word_effect", defaults.word_effect)),
            entry_animation=str(data.get("entry_animation", defaults.entry_animation)),
            exit_animation=str(data.get("exit_animation", defaults.exit_animation)),
            animation_speed_percent=data.get(
                "animation_speed_percent", defaults.animation_speed_percent
            ),
            word_timing_mode=str(data.get("word_timing_mode", defaults.word_timing_mode)),
            style_parameters=dict(data.get("style_parameters") or {}),
        )


@dataclass
class SubtitleLanguageTrack:
    """V0.13.0 : piste de sous-titres d'une autre langue (non affichée).

    Le projet garde la piste ACTIVE dans ``Project.subtitles`` et
    ``Project.subtitle_track`` (tout le reste du logiciel la lit là) ; les
    autres langues attendent ici, chacune avec son texte et son style.
    """

    language: str
    cues: list[SubtitleCue] = field(default_factory=list)
    track: SubtitleTrackSettings = field(default_factory=SubtitleTrackSettings)
    translated_from: str = ""

    def __post_init__(self) -> None:
        self.language = str(self.language or "").strip().lower()[:12]
        self.translated_from = str(self.translated_from or "").strip().lower()[:12]
        self.cues = normalized_subtitles([
            cue if isinstance(cue, SubtitleCue) else SubtitleCue.from_dict(dict(cue))
            for cue in self.cues or []
        ])
        if not isinstance(self.track, SubtitleTrackSettings):
            self.track = SubtitleTrackSettings.from_dict(self.track)

    def to_dict(self) -> dict[str, Any]:
        return {
            "language": self.language,
            "translated_from": self.translated_from,
            "cues": [cue.to_dict() for cue in normalized_subtitles(self.cues)],
            "track": self.track.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SubtitleLanguageTrack:
        return cls(
            language=str(data.get("language", "")),
            translated_from=str(data.get("translated_from", "")),
            cues=[SubtitleCue.from_dict(item) for item in data.get("cues", [])
                  if isinstance(item, dict)],
            track=SubtitleTrackSettings.from_dict(data.get("track")),
        )


# ---------------------------------------------------------------------------
# V0.13.3 : personnes qui parlent

# Couleurs bien distinctes, lisibles sur l'image (texte des sous-titres).
SPEAKER_COLORS: tuple[str, ...] = (
    "#ffd84d", "#5ad8ff", "#ff7eb6", "#7dff8a", "#ffa24d", "#b79bff", "#ffffff", "#ff5f5f",
)


def _hex_color(value: object, fallback: str = "#ffffff") -> str:
    text = str(value or "").strip()
    if re.fullmatch(r"#[0-9a-fA-F]{6}", text):
        return text.lower()
    return fallback


@dataclass
class Speaker:
    """Une personne qui parle dans le montage."""

    id: str
    name: str
    color: str = "#ffffff"

    def __post_init__(self) -> None:
        self.id = str(self.id).strip()
        self.name = str(self.name or "").strip()[:60] or "Personne"
        self.color = _hex_color(self.color)

    @property
    def rgba(self) -> tuple[float, float, float, float]:
        value = self.color.lstrip("#")
        return (int(value[0:2], 16) / 255.0, int(value[2:4], 16) / 255.0,
                int(value[4:6], 16) / 255.0, 1.0)

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "color": self.color}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Speaker:
        return cls(id=str(data.get("id", "")), name=str(data.get("name", "")),
                   color=str(data.get("color", "#ffffff")))


__all__ = [
    "SPEAKER_COLORS",
    "Speaker",
    "SubtitleLanguageTrack",
    "SUBTITLE_REFERENCE_SHORT_SIDE",
    "SUBTITLE_STYLE_IDS",
    "SUBTITLE_ENTRY_ANIMATIONS",
    "SUBTITLE_EXIT_ANIMATIONS",
    "SUBTITLE_WORD_EFFECTS",
    "SUBTITLE_WORD_TIMING_MODES",
    "SubtitleCue",
    "SubtitleTrackSettings",
    "SubtitleWord",
    "default_subtitle_style",
    "normalize_caption_text",
    "normalized_subtitles",
    "words_text",
]
