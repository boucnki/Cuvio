"""The 17 subtitle styles (V0.4.8.3).

Visual references: Typulse Subtitle Factory (see docs/SOUS_TITRES_STYLES.md).
Every style is expressed with the existing native title style
(``TitleStyle``), so the monitor and the export use the very same DirectWrite
renderer.  Sizes are authored for a 1080-pixel short side and scaled with the
sequence by ``SubtitleTrackSettings.scaled_font_size_px``.

Word-by-word effects (V0.4.8.4): ``word_effect`` + the colours stored in
``parameters`` (highlight pill, accent, pending text).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from cuvio.core.models import SUBTITLE_STYLE_IDS, TitleStyle


def _rgba(hex_color: str, alpha: float = 1.0) -> list[float]:
    value = hex_color.lstrip("#")
    return [int(value[i:i + 2], 16) / 255.0 for i in (0, 2, 4)] + [float(alpha)]


@dataclass(frozen=True)
class SubtitleStyleDefinition:
    style_id: str
    label: str
    description: str
    style: dict[str, Any]
    parameters: dict[str, Any] = field(default_factory=dict)
    # Description shown in the gallery tooltip.
    animation: str = ""
    # Word-by-word effect applied with the style (V0.4.8.4).
    word_effect: str = "none"
    # Entry motion applied with the style (V0.4.9.0) and its speed.
    entry_animation: str = "none"
    exit_animation: str = "none"
    animation_speed_percent: int = 100
    # Optional editing defaults applied with the style (V0.4.9.5).
    position_y_percent: float | None = None
    max_words: int | None = None

    def title_style(self) -> TitleStyle:
        """Complete style: unspecified fields keep TitleStyle defaults."""

        style = TitleStyle.from_dict({**TitleStyle().to_dict(), **self.style})
        style.clamp()
        return style

    def track_values(self) -> dict[str, Any]:
        """Values for ``AppController.set_subtitle_track_settings``."""

        values: dict[str, Any] = {
            "style_id": self.style_id,
            "style": self.title_style().to_dict(),
            "style_parameters": dict(self.parameters),
            "word_effect": self.word_effect,
            "entry_animation": self.entry_animation,
            "exit_animation": self.exit_animation,
            "animation_speed_percent": self.animation_speed_percent,
        }
        if self.position_y_percent is not None:
            values["position_y_percent"] = float(self.position_y_percent)
        if self.max_words is not None:
            values["max_words"] = int(self.max_words)
        return values


WHITE = _rgba("#ffffff")
BLACK = _rgba("#000000")


def _soft_shadow(alpha: float = 0.55, blur: float = 10.0, y: float = 3.0) -> dict[str, Any]:
    return {
        "shadow_rgba": _rgba("#000000", alpha),
        "shadow_offset_x_px": 0.0,
        "shadow_offset_y_px": y,
        "shadow_blur_px": blur,
    }


SUBTITLE_STYLES: tuple[SubtitleStyleDefinition, ...] = (
    SubtitleStyleDefinition(
        "clean", "Clean", "Minimal blanc, ombre douce",
        {"font_family": "Poppins", "font_weight": 700, "font_size_px": 62,
         "fill_rgba": WHITE, **_soft_shadow()},
        animation="Mots qui apparaissent un à un",
        word_effect="reveal",
    ),
    SubtitleStyleDefinition(
        "block", "Block", "Cartouche violet arrondi",
        {"font_family": "Heebo", "font_weight": 800, "font_size_px": 58,
         "fill_rgba": WHITE, "background_rgba": _rgba("#7058d8"),
         "background_padding_x_px": 34, "background_padding_y_px": 18,
         "background_radius_px": 30, **_soft_shadow(0.35, 16, 4)},
        animation="Deuxième ligne en fondu",
        entry_animation="fade_in",
    ),
    SubtitleStyleDefinition(
        "marker", "Marker", "Feutre noir sur papier",
        {"font_family": "Permanent Marker", "font_weight": 400, "font_size_px": 56,
         "fill_rgba": _rgba("#171717"), "text_case": "uppercase",
         "background_rgba": _rgba("#f5f2ed"), "background_padding_x_px": 30,
         "background_padding_y_px": 16, "background_radius_px": 10,
         **_soft_shadow(0.3, 14, 4)},
        entry_animation="pop",
    ),
    SubtitleStyleDefinition(
        "karaoke", "Karaoke", "Mot prononcé surligné en bleu",
        {"font_family": "Heebo", "font_weight": 600, "font_size_px": 58,
         "fill_rgba": WHITE, **_soft_shadow(0.6, 8, 3)},
        {"highlight_rgba": _rgba("#0048c8"), "highlight_text_rgba": WHITE},
        animation="Pastille bleue qui suit le mot prononcé",
        word_effect="karaoke",
    ),
    SubtitleStyleDefinition(
        "emphasis", "Emphasis", "Majuscules, mot clé en jaune",
        {"font_family": "Montserrat", "font_weight": 900, "font_size_px": 56,
         "fill_rgba": WHITE, "text_case": "uppercase",
         "outline_rgba": _rgba("#141414"), "outline_width_px": 6},
        # V0.4.9.4: the keyword is also bigger (word layout engine).
        {"accent_rgba": _rgba("#f8e800"), "keyword_scale": 1.5, "keyword_grow_ms": 160},
        animation="Le mot clé grossit et passe en jaune quand il est prononcé",
        word_effect="emphasis",
        entry_animation="pop",
        animation_speed_percent=110,
    ),
    SubtitleStyleDefinition(
        "typewriter", "Typewriter", "Machine à écrire",
        {"font_family": "Heebo", "font_weight": 800, "font_size_px": 58,
         "fill_rgba": WHITE, **_soft_shadow(0.6, 8, 3)},
        animation="Lettres tapées une à une",
        word_effect="typewriter",
    ),
    SubtitleStyleDefinition(
        "arch", "Arch", "Condensé orange, relief noir",
        {"font_family": "Anton", "font_weight": 400, "font_size_px": 72,
         "fill_rgba": _rgba("#ffb43a"), "text_case": "uppercase",
         "fill_gradient_enabled": True, "fill_gradient_rgba": _rgba("#f27a12"),
         "fill_gradient_angle_degrees": 90.0,
         "outline_rgba": _rgba("#111111"), "outline_width_px": 6,
         "extrusion_rgba": _rgba("#111111"), "extrusion_depth_px": 7,
         "extrusion_angle_degrees": 45.0},
        animation="Léger rebond",
        entry_animation="bounce_in",
    ),
    SubtitleStyleDefinition(
        "slant", "Slant", "Bandeau orange, texte rouge",
        {"font_family": "Barlow Condensed", "font_weight": 700, "italic": True,
         "font_size_px": 60, "fill_rgba": _rgba("#d90f0f"), "text_case": "uppercase",
         "background_rgba": _rgba("#f8a010"), "background_padding_x_px": 26,
         "background_padding_y_px": 8, "background_radius_px": 2},
        animation="Bandeau qui balaie de gauche à droite",
        entry_animation="reveal",
        animation_speed_percent=120,
    ),
    SubtitleStyleDefinition(
        "comic", "Comic", "Bleu, gros contour noir",
        {"font_family": "Inter", "font_weight": 800, "font_size_px": 62,
         "fill_rgba": _rgba("#2080f8"), "outline_rgba": BLACK,
         "outline_width_px": 8, **_soft_shadow(0.45, 6, 5)},
        animation="Pop puis passage au bleu",
        entry_animation="pop",
    ),
    SubtitleStyleDefinition(
        "kinetic_blur", "Kinetic Blur", "Italique, flou de vitesse",
        {"font_family": "Poppins", "font_weight": 900, "italic": True,
         "font_size_px": 58, "fill_rgba": WHITE, "text_case": "uppercase",
         "outline_rgba": _rgba("#8c8c8c"), "outline_width_px": 2,
         **_soft_shadow(0.5, 8, 3)},
        animation="Entrée rapide avec flou de mouvement",
        entry_animation="whip_in",
    ),
    SubtitleStyleDefinition(
        "rgb_glitch", "RGB Glitch", "Décalage rouge / cyan",
        {"font_family": "Raleway", "font_weight": 900, "italic": True,
         "font_size_px": 60, "fill_rgba": WHITE, "text_case": "uppercase",
         "shadow_rgba": _rgba("#ff315f", 0.95), "shadow_offset_x_px": 5,
         "shadow_offset_y_px": 0, "shadow_blur_px": 0,
         "extrusion_rgba": _rgba("#00d8ff", 0.95), "extrusion_depth_px": 5,
         "extrusion_angle_degrees": 180.0},
        animation="Tranches décalées puis stabilisation",
        entry_animation="blur_in",
        animation_speed_percent=140,
    ),
    SubtitleStyleDefinition(
        "black_white", "Black & White", "Texte blanc sur cartouche noir",
        {"font_family": "Montserrat", "font_weight": 700, "font_size_px": 56,
         "fill_rgba": WHITE, "background_rgba": _rgba("#050505"),
         "background_padding_x_px": 24, "background_padding_y_px": 12,
         "background_radius_px": 6},
        animation="Cartouches ligne par ligne",
        entry_animation="rise_settle",
    ),
    SubtitleStyleDefinition(
        "slide", "Slide", "Condensé italique, échos orange",
        {"font_family": "Barlow Condensed", "font_weight": 900, "italic": True,
         "font_size_px": 70, "fill_rgba": WHITE, "text_case": "uppercase",
         "extrusion_rgba": _rgba("#f2711c"), "extrusion_depth_px": 10,
         "extrusion_angle_degrees": 15.0},
        animation="Glissement avec traînée d’échos",
        entry_animation="whip_in",
        animation_speed_percent=90,
    ),
    SubtitleStyleDefinition(
        "spin", "Spin", "Très condensé, contour noir",
        {"font_family": "Sofia Sans Extra Condensed", "font_weight": 900,
         "italic": True, "font_size_px": 76, "fill_rgba": WHITE,
         "text_case": "uppercase", "outline_rgba": _rgba("#111111"),
         "outline_width_px": 6},
        {"accent_rgba": _rgba("#f8f000")},
        animation="Entrée en rotation, 2ᵉ ligne jaune",
        entry_animation="spin_in",
    ),
    SubtitleStyleDefinition(
        "social_pop", "Social Pop", "Texte noir sur bulle blanche",
        {"font_family": "Heebo", "font_weight": 700, "font_size_px": 56,
         "fill_rgba": _rgba("#111111"), "background_rgba": WHITE,
         "background_padding_x_px": 30, "background_padding_y_px": 14,
         "background_radius_px": 22, **_soft_shadow(0.25, 14, 4)},
        {"pending_text_rgba": _rgba("#9a9a9a")},
        animation="Mots qui passent de gris à noir",
        word_effect="pending",
        entry_animation="pop",
        animation_speed_percent=120,
    ),
    SubtitleStyleDefinition(
        "creator_impact", "Creator Impact", "Style BD, contour épais",
        {"font_family": "Bangers", "font_weight": 400, "font_size_px": 74,
         "fill_rgba": WHITE, "text_case": "uppercase", "letter_spacing_px": 2,
         "outline_rgba": BLACK, "outline_width_px": 7,
         "extrusion_rgba": BLACK, "extrusion_depth_px": 5,
         "extrusion_angle_degrees": 60.0},
        animation="Mots qui claquent",
        entry_animation="elastic_in",
        animation_speed_percent=110,
    ),
    SubtitleStyleDefinition(
        "speed_italic", "Speed Italic", "Très large, légère lueur",
        {"font_family": "Unbounded", "font_weight": 800, "italic": True,
         "font_size_px": 50, "fill_rgba": WHITE, "text_case": "uppercase",
         "glow_rgba": _rgba("#cfe3ff", 0.75), "glow_radius_px": 12,
         **_soft_shadow(0.4, 6, 2)},
        animation="Entrée très courte",
        entry_animation="whip_in",
        animation_speed_percent=160,
    ),
    SubtitleStyleDefinition(
        "podcast", "Podcast", "Éditorial mot clé, sobre et très lisible",
        {"font_family": "Inter", "font_weight": 400, "font_size_px": 58,
         "fill_rgba": WHITE, "alignment": "left", "maximum_width_percent": 66,
         **_soft_shadow(0.45, 10, 3)},
        {"title_case": True, "pending_text_rgba": _rgba("#ffffff", 0.40),
         "word_fade_ms": 150, "fade_steps": 2, "grow_steps": 2, "grow_visual": True,
         "keyword_scale": 2.0, "keyword_weight": 900, "keyword_italic": True,
         # 150 ms like the word fade: both share the same images (V0.4.9.7).
         "other_scale": 0.6, "keyword_grow_ms": 150, "keyword_count": 1,
         "keyword_sweep_ms": 300, "accent_rgba": _rgba("#2f6f9a")},
        animation="Mots gris puis blancs, mot clé qui grossit avec balayage",
        word_effect="pending", entry_animation="fade_in",
        animation_speed_percent=130, exit_animation="fade_out",
        position_y_percent=55.0, max_words=5,
    ),
    # --- V0.4.9.6: eleven styles, each kept under ~13 images per caption ---
    SubtitleStyleDefinition(
        "hormozi", "Hormozi", "Impact business, blanc et mot clé jaune",
        {"font_family": "Montserrat", "font_weight": 900, "font_size_px": 64,
         "fill_rgba": WHITE, "text_case": "uppercase", "outline_rgba": BLACK,
         "outline_width_px": 8, "shadow_rgba": BLACK, "shadow_offset_y_px": 5,
         "shadow_blur_px": 0, "maximum_width_percent": 84},
        {"accent_rgba": _rgba("#ffe600"), "keyword_color": "accent",
         "keyword_scale": 1.2, "keyword_grow_ms": 160, "grow_steps": 2, "grow_visual": True,
         "keyword_count": 1, "word_pop_ms": 120, "word_pop_steps": 2,
         "word_pop_peak": 1.10},
        animation="Chaque mot apparaît avec un pop, mot clé jaune qui grossit",
        word_effect="reveal", position_y_percent=65.0, max_words=4,
    ),
    SubtitleStyleDefinition(
        "bubble", "Bubble", "BD colorée, double contour et rebond",
        {"font_family": "Poppins", "font_weight": 900, "font_size_px": 66,
         "fill_rgba": _rgba("#ffe13b"), "text_case": "uppercase",
         "outline_rgba": BLACK, "outline_width_px": 12,
         "secondary_outline_rgba": WHITE, "secondary_outline_width_px": 3,
         "shadow_rgba": BLACK, "shadow_offset_y_px": 8, "shadow_blur_px": 0,
         "maximum_width_percent": 84},
        {"word_palette": [_rgba("#ffe13b"), WHITE, _rgba("#28dcff"),
                          _rgba("#ff58aa"), _rgba("#52e676")],
         "word_pop_ms": 170, "word_pop_steps": 3, "word_pop_from": 0.6,
         "word_pop_peak": 1.15, "word_tilt": 3.0},
        animation="Une couleur par mot, rebond et légère inclinaison",
        word_effect="reveal", position_y_percent=65.0, max_words=4,
    ),
    SubtitleStyleDefinition(
        "minimal", "Minimal", "Sobre et discret, minuscules",
        {"font_family": "Inter", "font_weight": 500, "font_size_px": 46,
         "fill_rgba": _rgba("#f2f0ea"), "text_case": "lowercase",
         "letter_spacing_px": 1.0, "maximum_width_percent": 74,
         **_soft_shadow(0.35, 8, 2)},
        animation="Fondu doux de la phrase entière",
        entry_animation="fade_in", exit_animation="fade_out",
        animation_speed_percent=70, position_y_percent=85.0, max_words=6,
    ),
    SubtitleStyleDefinition(
        "highlighter", "Surligneur", "Bande de feutre jaune derrière le mot clé",
        {"font_family": "Montserrat", "font_weight": 700, "font_size_px": 54,
         "fill_rgba": WHITE, "maximum_width_percent": 80,
         **_soft_shadow(0.45, 8, 3)},
        {"word_shape": "marker", "shape_ms": 150, "grow_steps": 2,
         "keyword_count": 1, "marker_rgba": _rgba("#ffe14d", 0.92),
         "marker_text_rgba": BLACK},
        animation="Le mot clé est surligné quand il est prononcé",
        position_y_percent=70.0, max_words=5,
    ),
    SubtitleStyleDefinition(
        "stack", "Pile", "Un mot par ligne, tailles alternées",
        {"font_family": "Anton", "font_weight": 400, "font_size_px": 60,
         "fill_rgba": WHITE, "text_case": "uppercase", "outline_rgba": BLACK,
         "outline_width_px": 6, "line_spacing_multiplier": 0.85,
         "maximum_width_percent": 90},
        {"stack": True, "stack_scales": [1.0, 1.4]},
        animation="Les mots s’empilent quand ils sont prononcés",
        word_effect="reveal", position_y_percent=56.0, max_words=4,
    ),
    SubtitleStyleDefinition(
        "word_boxes", "Mot en boîte", "Une pastille par mot, le mot dit change de couleur",
        {"font_family": "Montserrat", "font_weight": 700, "font_size_px": 50,
         "fill_rgba": BLACK, "maximum_width_percent": 90},
        {"word_shape": "boxes", "accent_rgba": WHITE,
         "highlight_rgba": _rgba("#0048c8"), "box_rgba": WHITE},
        animation="La boîte du mot prononcé passe en bleu",
        word_effect="highlight", position_y_percent=70.0, max_words=4,
    ),
    SubtitleStyleDefinition(
        "underline", "Soulignement", "Trait animé sous le mot prononcé",
        {"font_family": "Poppins", "font_weight": 700, "font_size_px": 56,
         "fill_rgba": WHITE, "maximum_width_percent": 80,
         **_soft_shadow(0.45, 8, 3)},
        {"word_shape": "underline", "shape_ms": 120, "grow_steps": 2,
         "accent_rgba": _rgba("#ffd400")},
        animation="Un trait se dessine sous chaque mot prononcé",
        position_y_percent=72.0, max_words=5,
    ),
    SubtitleStyleDefinition(
        "neon", "Néon", "Lueur colorée et scintillement",
        {"font_family": "Unbounded", "font_weight": 800, "font_size_px": 46,
         "fill_rgba": _rgba("#fff6e8"), "text_case": "uppercase",
         "letter_spacing_px": 2.0, "glow_rgba": _rgba("#00e5ff", 0.9),
         "glow_radius_px": 22, "maximum_width_percent": 84},
        {"neon_flicker": True},
        animation="S’allume en clignotant, puis grésille",
        position_y_percent=60.0, max_words=4,
    ),
    SubtitleStyleDefinition(
        "documentary", "Documentaire", "Élégant, sérif espacé, mot clé en italique",
        {"font_family": "Playfair Display", "font_weight": 600, "font_size_px": 46,
         "fill_rgba": _rgba("#f5efe0"), "text_case": "uppercase",
         "letter_spacing_px": 3.0, "maximum_width_percent": 80,
         **_soft_shadow(0.5, 4, 2)},
        {"keyword_italic": True, "keyword_count": 1},
        animation="Fondu lent de la phrase entière",
        entry_animation="fade_in", exit_animation="fade_out",
        animation_speed_percent=60, position_y_percent=88.0, max_words=7,
    ),
    SubtitleStyleDefinition(
        "gradient_karaoke", "Dégradé karaoké", "Remplissage dégradé qui suit la voix",
        {"font_family": "Poppins", "font_weight": 900, "font_size_px": 60,
         "fill_rgba": WHITE, "text_case": "uppercase", "maximum_width_percent": 84,
         **_soft_shadow(0.5, 8, 3)},
        {"gradient_sweep": True, "sweep_steps": 3,
         "pending_text_rgba": _rgba("#ffffff", 0.35),
         "gradient_from_rgba": _rgba("#ff3cac"), "gradient_to_rgba": _rgba("#2b86c5")},
        animation="Chaque mot se remplit de gauche à droite pendant qu’il est dit",
        position_y_percent=65.0, max_words=4,
    ),
    SubtitleStyleDefinition(
        "retro_3d", "Rétro 3D", "Relief coloré décalé, mots qui claquent",
        {"font_family": "Poppins", "font_weight": 900, "italic": True,
         "font_size_px": 62, "fill_rgba": _rgba("#ffe9a8"), "text_case": "uppercase",
         "outline_rgba": _rgba("#2a1030"), "outline_width_px": 3,
         "extrusion_rgba": _rgba("#ff4f7b"), "extrusion_depth_px": 12,
         "extrusion_angle_degrees": 50.0, "maximum_width_percent": 84},
        {"word_pop_ms": 150, "word_pop_steps": 3, "word_pop_from": 0.7,
         "word_pop_peak": 1.12, "word_tilt": 2.0},
        animation="Chaque mot claque avec un rebond",
        word_effect="reveal", position_y_percent=62.0, max_words=4,
    ),
)

_BY_ID = {definition.style_id: definition for definition in SUBTITLE_STYLES}


def subtitle_style_definition(style_id: str) -> SubtitleStyleDefinition:
    return _BY_ID.get(str(style_id), _BY_ID["clean"])


def style_matches_definition(style_id: str, style: TitleStyle) -> bool:
    """True when the track still uses the untouched look of its style."""

    return subtitle_style_definition(style_id).title_style().to_dict() == style.to_dict()


assert tuple(definition.style_id for definition in SUBTITLE_STYLES) == SUBTITLE_STYLE_IDS


__all__ = [
    "SUBTITLE_STYLES",
    "SubtitleStyleDefinition",
    "style_matches_definition",
    "subtitle_style_definition",
]
