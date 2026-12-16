from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from cuvio.core.models.title import TitleStyle


TITLE_PRESET_SCHEMA_VERSION = 1


@dataclass(frozen=True, slots=True)
class TitlePreset:
    id: str
    name: str
    category: str
    description: str
    tags: tuple[str, ...]
    style: dict[str, Any]
    builtin: bool = True

    def normalized_style(self) -> dict[str, Any]:
        """Return a detached, bounded style suitable for one project title."""

        return TitleStyle.from_dict(dict(self.style)).to_dict()

    def matches(self, query: str) -> bool:
        needle = str(query).strip().casefold()
        if not needle:
            return True
        haystack = " ".join(
            (self.name, self.category, self.description, *self.tags)
        ).casefold()
        return all(token in haystack for token in needle.split())

    def to_user_record(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "category": self.category,
            "description": self.description,
            "tags": list(self.tags),
            "style": self.normalized_style(),
        }

    @classmethod
    def from_user_record(cls, data: object) -> TitlePreset | None:
        if not isinstance(data, dict):
            return None
        preset_id = str(data.get("id", "")).strip()[:128]
        name = str(data.get("name", "")).strip()[:80]
        style = data.get("style")
        if not preset_id.startswith("user-") or not name or not isinstance(style, dict):
            return None
        raw_tags = data.get("tags", [])
        tags = tuple(
            str(value).strip()[:40]
            for value in raw_tags[:24]
            if str(value).strip()
        ) if isinstance(raw_tags, list) else ()
        return cls(
            id=preset_id,
            name=name,
            category="Mes styles",
            description=str(data.get("description", "Style utilisateur"))[:240],
            tags=tags,
            style=TitleStyle.from_dict(style).to_dict(),
            builtin=False,
        )


def _style(**values: Any) -> dict[str, Any]:
    return TitleStyle.from_dict(values).to_dict()


TITLE_PRESET_CATEGORIES: tuple[str, ...] = (
    "Minimal",
    "Éditorial",
    "Cinéma",
    "Contour & volume",
    "Créateur",
    "Information",
)

# Favorites and recents from V0.4.7.6.0 are migrated to the closest member of
# the curated catalogue. Applied titles are already detached and never need a
# migration.
BUILTIN_PRESET_ID_ALIASES: dict[str, str] = {
    "builtin-soft-shadow": "builtin-clean-white",
    "builtin-dark-card": "builtin-clean-black",
    "builtin-light-card": "builtin-clean-black",
    "builtin-cinema-outline": "builtin-noir-cinema",
    "builtin-social-blue": "builtin-gaming-cyan",
    "builtin-subtitle-clean": "builtin-location-minimal",
    "builtin-glacier": "builtin-gaming-cyan",
    "builtin-violet-card": "builtin-coral-vlog",
    "builtin-social-pill": "builtin-location-minimal",
    "builtin-impact-white": "builtin-outline-black",
    "builtin-impact-orange": "builtin-social-yellow",
}


BUILTIN_TITLE_PRESETS: tuple[TitlePreset, ...] = (
    TitlePreset(
        "builtin-clean-white",
        "Blanc essentiel",
        "Minimal",
        "Inter blanc, net et équilibré, sans décoration superflue.",
        ("blanc", "minimal", "inter", "sobre", "essentiel"),
        _style(
            font_family="Inter",
            font_size_px=96,
            font_weight=600,
            maximum_width_percent=78.0,
            shadow_rgba=(0.0, 0.0, 0.0, 0.28),
            shadow_offset_y_px=3.0,
            shadow_blur_px=7.0,
        ),
    ),
    TitlePreset(
        "builtin-thin-spaced",
        "Fin espacé",
        "Minimal",
        "Manrope fine en capitales espacées pour un intertitre aérien.",
        ("fin", "espacé", "capitales", "manrope", "aérien"),
        _style(
            font_family="Manrope",
            font_size_px=76,
            font_weight=300,
            letter_spacing_px=7.0,
            text_case="uppercase",
            maximum_width_percent=82.0,
        ),
    ),
    TitlePreset(
        "builtin-clean-black",
        "Noir moderne",
        "Minimal",
        "Space Grotesk noire et compacte pour les images ou aplats clairs.",
        ("noir", "moderne", "space grotesk", "compact", "clair"),
        _style(
            font_family="Space Grotesk",
            font_size_px=92,
            font_weight=650,
            fill_rgba=(0.025, 0.03, 0.04, 1.0),
            letter_spacing_px=-1.0,
            maximum_width_percent=76.0,
        ),
    ),
    TitlePreset(
        "builtin-mono-subtle",
        "Mono discret",
        "Minimal",
        "JetBrains Mono légère pour les notes, repères et détails techniques.",
        ("mono", "discret", "jetbrains", "technique", "note"),
        _style(
            font_family="JetBrains Mono",
            font_size_px=60,
            font_weight=450,
            # A built-in style must keep its visible ink around the title
            # transform anchor.  A leading-aligned 66%-wide transparent
            # texture could move every glyph off-screen after a large resize.
            alignment="center",
            fill_rgba=(0.92, 0.94, 0.96, 1.0),
            letter_spacing_px=1.8,
            maximum_width_percent=66.0,
            shadow_rgba=(0.0, 0.0, 0.0, 0.42),
            shadow_offset_y_px=3.0,
            shadow_blur_px=6.0,
        ),
    ),
    TitlePreset(
        "builtin-editorial-serif",
        "Élégance serif",
        "Éditorial",
        "Playfair Display élégante pour une ouverture ou un titre culturel.",
        ("serif", "élégance", "playfair", "culture", "ouverture"),
        _style(
            font_family="Playfair Display",
            font_size_px=108,
            font_weight=600,
            fill_rgba=(0.98, 0.965, 0.92, 1.0),
            maximum_width_percent=72.0,
            line_spacing_multiplier=1.08,
            shadow_rgba=(0.0, 0.0, 0.0, 0.38),
            shadow_offset_y_px=4.0,
            shadow_blur_px=10.0,
        ),
    ),
    TitlePreset(
        "builtin-magazine-italic",
        "Magazine italique",
        "Éditorial",
        "Lora italique et une ligne courte pour une couverture de magazine.",
        ("magazine", "italique", "lora", "ligne", "couverture"),
        _style(
            font_family="Lora",
            font_size_px=96,
            font_weight=500,
            italic=True,
            fill_rgba=(1.0, 0.94, 0.88, 1.0),
            maximum_width_percent=70.0,
            line_spacing_multiplier=1.12,
            decoration_line_enabled=True,
            decoration_line_position="bottom",
            decoration_line_rgba=(0.92, 0.19, 0.24, 1.0),
            decoration_line_width_px=4.0,
            decoration_line_length_percent=32.0,
            decoration_line_offset_px=13.0,
        ),
    ),
    TitlePreset(
        "builtin-documentary",
        "Documentaire",
        "Éditorial",
        "Lora posée, pensée pour les sujets documentaires.",
        ("documentaire", "lora", "culture", "interview", "posé"),
        _style(
            font_family="Lora",
            font_size_px=84,
            font_weight=600,
            alignment="center",
            fill_rgba=(0.97, 0.96, 0.92, 1.0),
            maximum_width_percent=72.0,
            line_spacing_multiplier=1.1,
            shadow_rgba=(0.0, 0.0, 0.0, 0.52),
            shadow_offset_y_px=4.0,
            shadow_blur_px=8.0,
        ),
    ),
    TitlePreset(
        "builtin-quote-card",
        "Citation fine",
        "Éditorial",
        "Playfair Display italique, fine et mesurée pour une citation longue.",
        ("citation", "fine", "playfair", "italique", "interview"),
        _style(
            font_family="Playfair Display",
            font_size_px=72,
            font_weight=400,
            italic=True,
            fill_rgba=(0.97, 0.965, 0.94, 1.0),
            maximum_width_percent=67.0,
            line_spacing_multiplier=1.18,
            letter_spacing_px=0.5,
            decoration_line_enabled=True,
            decoration_line_position="bottom",
            decoration_line_rgba=(0.78, 0.64, 0.38, 1.0),
            decoration_line_width_px=2.0,
            decoration_line_length_percent=18.0,
            decoration_line_offset_px=16.0,
        ),
    ),
    TitlePreset(
        "builtin-wide-credits",
        "Générique large",
        "Cinéma",
        "Oswald en capitales très espacées pour un générique contemporain.",
        ("générique", "large", "oswald", "capitales", "cinéma"),
        _style(
            font_family="Oswald",
            font_size_px=108,
            font_weight=550,
            text_case="uppercase",
            letter_spacing_px=8.0,
            maximum_width_percent=88.0,
            fill_rgba=(0.95, 0.95, 0.93, 1.0),
        ),
    ),
    TitlePreset(
        "builtin-gold",
        "Or classique",
        "Cinéma",
        "Dégradé doré Playfair avec ombre chaude pour un intertitre classique.",
        ("or", "doré", "classique", "playfair", "intertitre"),
        _style(
            font_family="Playfair Display",
            font_size_px=106,
            font_weight=600,
            fill_rgba=(0.98, 0.82, 0.36, 1.0),
            fill_gradient_enabled=True,
            fill_gradient_rgba=(0.72, 0.43, 0.11, 1.0),
            fill_gradient_angle_degrees=90.0,
            maximum_width_percent=76.0,
            shadow_rgba=(0.12, 0.055, 0.0, 0.62),
            shadow_offset_y_px=6.0,
            shadow_blur_px=12.0,
        ),
    ),
    TitlePreset(
        "builtin-noir-cinema",
        "Noir & blanc",
        "Cinéma",
        "Manrope blanche très dense, cerclée de noir pour les plans contrastés.",
        ("noir", "blanc", "manrope", "contraste", "film"),
        _style(
            font_family="Manrope",
            font_size_px=104,
            font_weight=800,
            text_case="uppercase",
            fill_rgba=(0.97, 0.97, 0.95, 1.0),
            outline_rgba=(0.0, 0.0, 0.0, 0.92),
            outline_width_px=3.0,
            letter_spacing_px=2.0,
            shadow_rgba=(0.0, 0.0, 0.0, 0.5),
            shadow_offset_y_px=5.0,
            shadow_blur_px=8.0,
        ),
    ),
    TitlePreset(
        "builtin-festival-red",
        "Festival rouge",
        "Cinéma",
        "Archivo Black rouge profond avec un liseré ivoire très fin.",
        ("festival", "rouge", "archivo", "film", "affiche"),
        _style(
            font_family="Archivo Black",
            font_size_px=110,
            font_weight=800,
            text_case="uppercase",
            fill_rgba=(0.78, 0.025, 0.055, 1.0),
            outline_rgba=(1.0, 0.94, 0.84, 0.95),
            outline_width_px=2.0,
            secondary_outline_rgba=(0.10, 0.0, 0.01, 0.82),
            secondary_outline_width_px=5.0,
            maximum_width_percent=84.0,
        ),
    ),
    TitlePreset(
        "builtin-outline-white",
        "Outline blanc",
        "Contour & volume",
        "Lettres presque creuses avec un contour blanc franc et moderne.",
        ("outline", "blanc", "creux", "archivo", "contour"),
        _style(
            font_family="Archivo Black",
            font_size_px=112,
            font_weight=800,
            fill_rgba=(1.0, 1.0, 1.0, 0.035),
            outline_rgba=(1.0, 1.0, 1.0, 1.0),
            outline_width_px=4.0,
            maximum_width_percent=84.0,
        ),
    ),
    TitlePreset(
        "builtin-outline-black",
        "Outline noir",
        "Contour & volume",
        "Archivo Black claire avec un contour noir épais pour toute image.",
        ("outline", "noir", "archivo", "lisible", "contour"),
        _style(
            font_family="Archivo Black",
            font_size_px=108,
            font_weight=800,
            fill_rgba=(0.99, 0.98, 0.94, 1.0),
            outline_rgba=(0.01, 0.015, 0.025, 1.0),
            outline_width_px=6.0,
            maximum_width_percent=84.0,
        ),
    ),
    TitlePreset(
        "builtin-hard-shadow",
        "Ombre dure",
        "Contour & volume",
        "Space Grotesk avec une ombre franche décalée, sans flou décoratif.",
        ("ombre", "dure", "volume", "space grotesk", "décalage"),
        _style(
            font_family="Space Grotesk",
            font_size_px=102,
            font_weight=750,
            fill_rgba=(0.98, 0.97, 0.91, 1.0),
            outline_rgba=(0.03, 0.035, 0.05, 0.95),
            outline_width_px=1.5,
            shadow_rgba=(0.02, 0.025, 0.04, 0.96),
            shadow_offset_x_px=10.0,
            shadow_offset_y_px=10.0,
            shadow_blur_px=0.0,
        ),
    ),
    TitlePreset(
        "builtin-neon-subtle",
        "Néon discret",
        "Contour & volume",
        "Manrope claire avec une lueur cyan contenue et un contour sombre.",
        ("néon", "cyan", "glow", "manrope", "discret"),
        _style(
            font_family="Manrope",
            font_size_px=94,
            font_weight=650,
            fill_rgba=(0.84, 1.0, 1.0, 1.0),
            outline_rgba=(0.015, 0.10, 0.15, 0.95),
            outline_width_px=2.0,
            glow_rgba=(0.0, 0.82, 1.0, 0.62),
            glow_radius_px=13.0,
        ),
    ),
    TitlePreset(
        "builtin-social-yellow",
        "Impact jaune",
        "Créateur",
        "Archivo Black jaune, soulignée par un contour noir énergique.",
        ("impact", "jaune", "archivo", "créateur", "accroche"),
        _style(
            font_family="Archivo Black",
            font_size_px=118,
            font_weight=800,
            text_case="uppercase",
            fill_rgba=(1.0, 0.83, 0.06, 1.0),
            outline_rgba=(0.025, 0.03, 0.045, 1.0),
            outline_width_px=5.0,
            shadow_rgba=(0.0, 0.0, 0.0, 0.72),
            shadow_offset_x_px=5.0,
            shadow_offset_y_px=7.0,
            shadow_blur_px=1.0,
            maximum_width_percent=86.0,
        ),
    ),
    TitlePreset(
        "builtin-coral-vlog",
        "Pop corail",
        "Créateur",
        "Space Grotesk corail avec petit volume crème, vif mais maîtrisé.",
        ("pop", "corail", "space grotesk", "volume", "créateur"),
        _style(
            font_family="Space Grotesk",
            font_size_px=106,
            font_weight=750,
            fill_rgba=(1.0, 0.34, 0.31, 1.0),
            outline_rgba=(1.0, 0.91, 0.82, 0.98),
            outline_width_px=2.5,
            extrusion_rgba=(0.48, 0.08, 0.10, 0.92),
            extrusion_depth_px=6.0,
            extrusion_angle_degrees=48.0,
        ),
    ),
    TitlePreset(
        "builtin-gaming-cyan",
        "Gaming cyan",
        "Créateur",
        "Archivo Black cyan avec double contour et lueur numérique légère.",
        ("gaming", "cyan", "archivo", "double contour", "numérique"),
        _style(
            font_family="Archivo Black",
            font_size_px=108,
            font_weight=800,
            text_case="uppercase",
            fill_rgba=(0.16, 0.95, 1.0, 1.0),
            outline_rgba=(0.02, 0.075, 0.14, 1.0),
            outline_width_px=3.0,
            secondary_outline_rgba=(0.82, 0.12, 0.86, 0.9),
            secondary_outline_width_px=6.0,
            glow_rgba=(0.0, 0.72, 1.0, 0.42),
            glow_radius_px=9.0,
        ),
    ),
    TitlePreset(
        "builtin-mint-creator",
        "Vlog menthe",
        "Créateur",
        "Manrope menthe avec contour sombre fin pour les chapitres de vlog.",
        ("vlog", "menthe", "manrope", "chapitre", "créateur"),
        _style(
            font_family="Manrope",
            font_size_px=96,
            font_weight=800,
            fill_rgba=(0.43, 1.0, 0.77, 1.0),
            outline_rgba=(0.015, 0.12, 0.10, 0.96),
            outline_width_px=3.0,
            letter_spacing_px=0.8,
            shadow_rgba=(0.0, 0.06, 0.045, 0.48),
            shadow_offset_y_px=5.0,
            shadow_blur_px=7.0,
        ),
    ),
    TitlePreset(
        "builtin-lower-third",
        "Lower third ligne",
        "Information",
        "Inter structurée par une ligne cyan pour un nom ou une fonction.",
        ("lower third", "ligne", "nom", "fonction", "interview"),
        _style(
            font_family="Inter",
            font_size_px=68,
            font_weight=650,
            alignment="center",
            maximum_width_percent=60.0,
            shadow_rgba=(0.0, 0.0, 0.0, 0.52),
            shadow_offset_y_px=3.0,
            shadow_blur_px=7.0,
            decoration_line_enabled=True,
            decoration_line_position="left",
            decoration_line_rgba=(0.10, 0.78, 1.0, 1.0),
            decoration_line_width_px=5.0,
            decoration_line_length_percent=90.0,
            decoration_line_offset_px=14.0,
        ),
    ),
    TitlePreset(
        "builtin-location-minimal",
        "Lieu minimal",
        "Information",
        "Space Grotesk compacte et espacée pour indiquer un lieu avec sobriété.",
        ("lieu", "minimal", "space grotesk", "voyage", "localisation"),
        _style(
            font_family="Space Grotesk",
            font_size_px=64,
            font_weight=600,
            alignment="center",
            text_case="uppercase",
            letter_spacing_px=4.5,
            maximum_width_percent=62.0,
            fill_rgba=(0.97, 0.98, 1.0, 1.0),
            shadow_rgba=(0.0, 0.0, 0.0, 0.5),
            shadow_offset_y_px=3.0,
            shadow_blur_px=6.0,
        ),
    ),
    TitlePreset(
        "builtin-date-mono",
        "Date mono",
        "Information",
        "JetBrains Mono jaune pâle pour une date ou un repère chronologique.",
        ("date", "mono", "jetbrains", "chronologie", "repère"),
        _style(
            font_family="JetBrains Mono",
            font_size_px=60,
            font_weight=600,
            alignment="center",
            fill_rgba=(1.0, 0.86, 0.37, 1.0),
            letter_spacing_px=2.0,
            maximum_width_percent=58.0,
            shadow_rgba=(0.0, 0.0, 0.0, 0.48),
            shadow_offset_y_px=3.0,
            shadow_blur_px=5.0,
        ),
    ),
    TitlePreset(
        "builtin-chapter-editorial",
        "Chapitre éditorial",
        "Information",
        "Lora ivoire et ligne rouge courte pour structurer une séquence.",
        ("chapitre", "éditorial", "lora", "ligne", "séquence"),
        _style(
            font_family="Lora",
            font_size_px=82,
            font_weight=600,
            alignment="center",
            fill_rgba=(0.98, 0.95, 0.88, 1.0),
            maximum_width_percent=64.0,
            line_spacing_multiplier=1.08,
            decoration_line_enabled=True,
            decoration_line_position="bottom",
            decoration_line_rgba=(0.82, 0.08, 0.12, 1.0),
            decoration_line_width_px=4.0,
            decoration_line_length_percent=42.0,
            decoration_line_offset_px=12.0,
        ),
    ),
)


def builtin_title_presets() -> tuple[TitlePreset, ...]:
    # The tuple and every record are immutable. Styles are detached only when
    # a caller applies a preset to a title.
    return BUILTIN_TITLE_PRESETS


def title_preset_by_id(
    preset_id: str, presets: Iterable[TitlePreset] | None = None
) -> TitlePreset | None:
    values = presets if presets is not None else BUILTIN_TITLE_PRESETS
    return next((item for item in values if item.id == str(preset_id)), None)
