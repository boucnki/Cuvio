from __future__ import annotations

"""Curated transition-library metadata for V0.4.5.32.

The library is deliberately separate from TRANSITION_KINDS: hidden/deprecated
recipes remain loadable for backward compatibility but are no longer offered
for new edits.
"""

from dataclasses import dataclass

from cuvio.core.models.transition import TRANSITION_KINDS, transition_label
from cuvio.core.transition_package import transition_package

from cuvio.core.xfade_catalog import FAMILIES as _XFADE_FAMILIES, XFADE_CATALOG  # noqa: E402

# V0.20 : la bibliothèque suit le catalogue FFmpeg (core/xfade_catalog.py)
CATEGORIES = tuple(_XFADE_FAMILIES)

ESSENTIAL_LIBRARY_KINDS = (
    *XFADE_CATALOG,
    "fade_black",
    "fade_white",
)

# Older recipes that are visually redundant or superseded by V2 packages.
# They remain supported by the renderer/project model so existing projects
# never lose an authored transition.
HIDDEN_FROM_LIBRARY = frozenset()

HEAVY_KINDS = frozenset()

_CATEGORY_OVERRIDES = {
    "crossfade": "Essentielles", "fade_black": "Essentielles", "fade_white": "Essentielles",
    "blur_dissolve": "Essentielles", "horizontal_blur": "Essentielles",
    "vertical_blur": "Essentielles", "soft_flash": "Essentielles", "white_flash": "Essentielles",
    "slide_left": "Mouvement", "slide_right": "Mouvement",
    "slide_up": "Mouvement", "slide_down": "Mouvement",
    "push": "Mouvement", "zoom_out_soft": "Mouvement", "whip_pan": "Mouvement",
    "zoom_in_out": "Mouvement", "motion_pop": "Mouvement", "unfold": "Mouvement",
    "spiral": "Mouvement", "lens_whip": "Mouvement", "punch_zoom": "Mouvement",
    "shake_ii": "Mouvement", "smooth_push": "Mouvement", "spin_blur": "Mouvement",
    "whip_vertical": "Mouvement", "zoom_pull": "Mouvement", "cross_zoom": "Mouvement",
    "circular_slices": "Graphiques", "diagonal_cut": "Graphiques", "glass_bands": "Graphiques",
    "panel_flip": "Graphiques", "pixel_stretch": "Graphiques", "prism_shift": "Graphiques",
    "radial_wipe": "Graphiques", "split_rush": "Graphiques",
    "light_sweep": "Lumière", "light_leak": "Lumière", "cold_flare": "Lumière",
    "golden_flare": "Lumière", "dream_bloom": "Lumière", "soft_flash": "Lumière",
    "cinema_shutter": "Cinéma", "exposure_roll": "Cinéma", "film_burn": "Cinéma",
    "grunge_reveal": "Cinéma", "luma_melt": "Cinéma",
    "studio_bands": "Cuvio Studio", "studio_bites": "Cuvio Studio", "studio_iris": "Cuvio Studio",
    "package_confetti_burst": "Cuvio Studio", "package_spiral_portal": "Cuvio Studio",
}

@dataclass(frozen=True, slots=True)
class TransitionLibraryItem:
    kind: str
    label: str
    category: str
    duration_us: int
    duration_editable: bool
    heavy: bool


def category_for(kind: str) -> str:
    kind = str(kind)
    if kind in XFADE_CATALOG:
        return XFADE_CATALOG[kind].family
    if kind in {"fade_black", "fade_white"}:
        return "Fondus"

    if kind.startswith("fun_") or kind in {"studio_mouse_bite", "package_balloon_flyby"}:
        return "Fun"
    if kind.startswith("studio_"):
        return "Cuvio Studio"
    if kind in _CATEGORY_OVERRIDES:
        return _CATEGORY_OVERRIDES[kind]
    package = transition_package(kind)
    family = (package.family.lower() if package is not None else "")
    if "fun" in family:
        return "Fun"
    if "graph" in family:
        return "Graphiques"
    if "lumi" in family:
        return "Lumière"
    if "cin" in family:
        return "Cinéma"
    if "mouvement" in family:
        return "Mouvement"
    if "essentiel" in family or "flash" in family or "blur" in family:
        return "Essentielles"
    return "Cuvio Studio"


def library_items() -> tuple[TransitionLibraryItem, ...]:
    items: list[TransitionLibraryItem] = []
    for kind in ESSENTIAL_LIBRARY_KINDS:
        if kind in HIDDEN_FROM_LIBRARY:
            continue
        package = transition_package(kind)
        duration = package.default_duration_us if package is not None else 800_000
        editable = package.duration_editable if package is not None else kind != "studio_mouse_bite"
        items.append(TransitionLibraryItem(
            kind=kind,
            label=transition_label(kind),
            category=category_for(kind),
            duration_us=int(duration),
            duration_editable=bool(editable),
            heavy=kind in HEAVY_KINDS or (kind in XFADE_CATALOG and XFADE_CATALOG[kind].heavy),
        ))
    order = {name: index for index, name in enumerate(CATEGORIES)}
    position = {kind: index for index, kind in enumerate(ESSENTIAL_LIBRARY_KINDS)}
    items.sort(key=lambda item: (order.get(item.category, 99), position.get(item.kind, 999)))
    return tuple(items)

@dataclass(frozen=True, slots=True)
class TransitionLibraryFamily:
    key: str
    label: str
    category: str
    items: tuple[TransitionLibraryItem, ...]

    @property
    def heavy(self) -> bool:
        return any(item.heavy for item in self.items)

    @property
    def representative(self) -> TransitionLibraryItem:
        return self.items[0]


# V32.2 returns to the compact family-first workflow requested during the
# Windows recipe: one "Fondus" entry, one "Zooms" entry, etc. Individual
# transition IDs are unchanged, so projects and the renderer remain compatible.
_FAMILY_SPECS = (
    ("Fondus", "fades", "Fondus", (
        "crossfade", "soft_dissolve", "fade_black", "fade_white", "xf_fadefast",
        "xf_fadegrays",
    )),
    ("Fondus", "creative_fades", "Fondus créatifs", (
        "xf_luma", "xf_burn", "xf_dissolve", "xf_distance",
    )),
    ("Fondus", "pro_fades", "Raccords pro", ("pro_morph_cut", "pro_focus")),
    ("Lumière", "light_leaks", "Fuites de lumière", (
        "lt_leak_warm", "lt_leak_cold", "lt_leak_rainbow", "lt_film_burn",
    )),
    ("Lumière", "light_flashes", "Flashs et éclats", (
        "xf_flash", "lt_double_flash", "lt_glow", "lt_overexpose", "lt_sweep", "lt_lens_flare",
    )),
    ("Mouvement rapide", "whips", "Whip pan", (
        "mv_whip_left", "mv_whip_right", "mv_whip_up", "mv_whip_down",
    )),
    ("Mouvement rapide", "punches", "Zooms punch et secousses", (
        "mv_zoom_punch", "mv_zoom_spin", "mv_spin_blur", "mv_shake",
    )),
    ("Mouvement rapide", "ramps", "Rampe de vitesse", ("pro_speed_ramp",)),
    ("Glissements", "directional_slides", "Glissements", (
        "slide_left", "slide_right", "slide_up", "slide_down",
    )),
    ("Glissements", "bounces", "Glissements élastiques", (
        "pro_bounce_left", "pro_bounce_right", "pro_bounce_up", "pro_bounce_down",
    )),
    ("Glissements", "pushes", "Poussées", (
        "push", "xf_push_right", "xf_push_up", "xf_push_down",
    )),
    ("Glissements", "reveals", "Révélations", (
        "xf_reveal_left", "xf_reveal_right", "xf_reveal_up", "xf_reveal_down",
    )),
    ("Glissements", "smooth_slides", "Fondus glissés", (
        "xf_smooth_left", "xf_smooth_right", "xf_smooth_up", "xf_smooth_down",
    )),
    ("Volets", "wipes", "Volets", (
        "xf_wipe_left", "xf_wipe_right", "xf_wipe_up", "xf_wipe_down",
    )),
    ("Volets", "corners", "Coins et diagonales", (
        "xf_wipe_tl", "xf_wipe_tr", "xf_wipe_bl", "xf_wipe_br",
        "xf_diag_tl", "xf_diag_tr", "xf_diag_bl", "xf_diag_br",
    )),
    ("Volets", "slices", "Tranches et coups de vent", (
        "xf_slice_left", "xf_slice_right", "xf_slice_up", "xf_slice_down",
        "xf_wind_left", "xf_wind_right", "xf_wind_up", "xf_wind_down",
    )),
    ("Volets", "patterns", "Motifs", (
        "xf_wave", "xf_blinds_h", "xf_blinds_v", "xf_stripes", "xf_bars",
    )),
    ("Formes", "circles", "Cercles et iris", (
        "xf_circle_open", "xf_circle_close", "xf_circle_crop", "xf_rect_crop", "xf_radial",
        "xf_rings",
    )),
    ("Formes", "doors", "Portes et rideaux", (
        "xf_doors_open_v", "xf_doors_close_v", "xf_doors_open_h", "xf_doors_close_h",
    )),
    ("Formes", "shapes", "Formes", (
        "xf_heart", "xf_star", "xf_diamond", "xf_spiral",
    )),
    ("Formes", "mosaics", "Mosaïques", ("xf_checker", "xf_blocks")),
    ("Formes", "splits", "Écran partagé et tuiles", ("pro_split_screen", "pro_tiles_flip")),
    ("Zooms et mouvements", "zooms", "Zooms", ("xf_zoom_in", "xf_zoom_through", "xf_spin",
                                               "pro_zoom_out", "pro_zoom_point")),
    ("Zooms et mouvements", "blurs", "Flous et écrasements", (
        "xf_whip", "xf_squeeze_h", "xf_squeeze_v",
    )),
    ("Déformations", "distortions", "Déformations", (
        "pro_kaleidoscope", "pro_mirror", "pro_lens", "pro_ripple",
    )),
    ("Matières", "materials", "Matières", ("pro_ink", "pro_smoke", "pro_brush", "pro_paper_tear")),
    ("Révélations", "pro_reveals", "Révélations", (
        "pro_behind_subject", "pro_text_reveal", "pro_logo_reveal",
    )),
    ("Rétro", "retro", "Rétro", ("pro_rgb_split", "pro_vhs", "pro_film_roll", "pro_datamosh")),
    ("Effets", "effects", "Effets", ("xf_pixelize", "xf_glitch", "cinema_shutter")),
)


def library_families(
    items: tuple[TransitionLibraryItem, ...] | None = None,
) -> tuple[TransitionLibraryFamily, ...]:
    values = tuple(items or library_items())
    by_kind = {item.kind: item for item in values}
    used: set[str] = set()
    families: list[TransitionLibraryFamily] = []
    for category, key, label, kinds in _FAMILY_SPECS:
        members = tuple(by_kind[kind] for kind in kinds if kind in by_kind)
        if not members:
            continue
        used.update(item.kind for item in members)
        families.append(TransitionLibraryFamily(key, label, category, members))

    # Future packages are never silently lost just because the curated family
    # table has not been updated yet. They are grouped into one safe fallback
    # family per category.
    for category in CATEGORIES:
        remaining = tuple(
            item for item in values
            if item.category == category and item.kind not in used
        )
        if remaining:
            families.append(TransitionLibraryFamily(
                f"other_{category.casefold().replace(' ', '_')}",
                "Autres",
                category,
                remaining,
            ))
    order = {name: index for index, name in enumerate(CATEGORIES)}
    families.sort(key=lambda family: order.get(family.category, 99))   # ordre du tableau
    return tuple(families)


def family_for_kind(kind: str) -> TransitionLibraryFamily | None:
    target = str(kind)
    return next(
        (family for family in library_families() if any(item.kind == target for item in family.items)),
        None,
    )
