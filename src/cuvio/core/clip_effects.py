"""Pile d'effets d'un clip (V0.10.0).

Chaque clip porte une liste ordonnée d'effets. Un effet a :
- un type (catalogue ci-dessous) ;
- une intensité de 0 à 100 ;
- un interrupteur.

L'intensité peut être animée : ses images-clés sont rangées dans
``clip.property_keyframes`` sous le nom ``effect:<id>``. Elles profitent ainsi
de tout le système existant (courbes, ancrage source, coupe, annulation).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

EFFECT_PROPERTY_PREFIX = "effect:"


@dataclass(frozen=True, slots=True)
class EffectSpec:
    kind: str
    label: str
    description: str
    default_amount: float = 100.0
    # V0.10.4 : rubrique du menu « Ajouter un effet ».
    group: str = "Image"
    # Effet non mélangeable image par image (le cadre change de taille) :
    # l'intensité règle sa force et ne s'anime pas.
    animatable: bool = True


# Ordre des rubriques du menu.
EFFECT_GROUPS = ("Image", "Looks", "Stylisé", "Lumière", "Cadre", "Audio")


# Ordre d'affichage du menu « Ajouter un effet ».
EFFECT_CATALOG: dict[str, EffectSpec] = {
    spec.kind: spec
    for spec in (
        # -- Image -----------------------------------------------------------
        EffectSpec("vignette", "Vignette", "Assombrit les bords de l'image.", 60.0),
        EffectSpec("flou", "Flou", "Flou doux de toute l'image.", 40.0),
        EffectSpec("nettete", "Netteté", "Renforce les contours.", 40.0),
        # -- Looks -----------------------------------------------------------
        EffectSpec("noir_blanc", "Noir et blanc", "Retire les couleurs.", group="Looks"),
        EffectSpec("sepia", "Sépia", "Teinte brune de vieille photo.", group="Looks"),
        EffectSpec("look_cine", "Look ciné orange et bleu",
                   "Ombres bleutées, peaux chaudes, contraste de film.", 70.0, group="Looks"),
        EffectSpec("look_chaud", "Look chaud",
                   "Lumière dorée de fin de journée.", 70.0, group="Looks"),
        EffectSpec("look_froid", "Look froid",
                   "Tons bleus et nets, ambiance hiver ou tech.", 70.0, group="Looks"),
        EffectSpec("look_desature", "Look désaturé",
                   "Couleurs retenues, ombres légèrement vertes : documentaire, drame.",
                   70.0, group="Looks"),
        EffectSpec("look_nb_contraste", "Noir et blanc contrasté",
                   "Noir et blanc dense et dramatique.", 100.0, group="Looks"),
        EffectSpec("look_pastel", "Look pastel",
                   "Couleurs douces et lumineuses, contraste faible.", 70.0, group="Looks"),
        EffectSpec("sous_leau", "Sous l'eau",
                   "Teinte bleu-vert adoucie, comme sous l'eau.", 100.0, group="Looks"),
        # -- Stylisé ---------------------------------------------------------
        EffectSpec("grain", "Grain", "Grain de pellicule animé.", 40.0, group="Stylisé"),
        EffectSpec("decalage_rvb", "Décalage RVB", "Sépare le rouge et le bleu (glitch).",
                   50.0, group="Stylisé"),
        EffectSpec("pixels", "Pixellisation", "Gros pixels.", 40.0, group="Stylisé"),
        EffectSpec("vhs", "VHS", "Cassette vidéo : couleurs fanées, lignes de balayage, bruit.",
                   100.0, group="Stylisé"),
        EffectSpec("tremblement", "Tremblement",
                   "Caméra à l'épaule : léger à faible intensité, secousse franche à fond.",
                   30.0, group="Stylisé"),
        EffectSpec("flou_mouvement", "Flou de mouvement",
                   "Mélange les images voisines : traînée de mouvement des zooms rapides.",
                   100.0, group="Stylisé"),
        EffectSpec("censure_zone", "Zone censurée",
                   "Pixellise une zone fixe de l'image (posée par l'effet Censure).",
                   100.0, group="Stylisé"),
        # -- Lumière ---------------------------------------------------------
        EffectSpec("halo", "Lueur rêveuse",
                   "Les zones claires débordent en une lueur douce : ambiance souvenir, "
                   "rêve ou clip romantique.", 50.0, group="Lumière"),
        EffectSpec("flash", "Flash", "Image blanche (à animer pour un éclair).", 100.0,
                   group="Lumière"),
        EffectSpec("fuite_lumiere", "Fuite de lumière",
                   "Taches de lumière orangées qui glissent sur l'image (light leak).",
                   80.0, group="Lumière"),
        # -- Cadre -----------------------------------------------------------
        EffectSpec("fond_flou", "Fond flou",
                   "Remplit les bandes noires avec une copie floue et agrandie de la vidéo "
                   "(vidéo verticale dans un projet horizontal, ou l'inverse). "
                   "L'intensité règle le flou.", 60.0, group="Cadre", animatable=False),
        EffectSpec("zoom_point", "Zoom vers un point",
                   "Zoom avant centré sur un point de l'image (le visage, pour "
                   "« Zoom sur le visage ») au lieu du centre. L'intensité règle le zoom.",
                   50.0, group="Cadre"),
        EffectSpec("bandes_cinema", "Bandes cinéma",
                   "Bandes noires du format cinéma 2,39:1, couleurs chaudes.", 100.0,
                   group="Cadre"),
        # -- Audio (V0.10.5) --------------------------------------------------
        EffectSpec("voix_sous_leau", "Voix sous l'eau",
                   "Le son du clip devient étouffé et ondulant, comme une voix sous "
                   "l'eau. L'intensité règle l'étouffement.", 100.0, group="Audio",
                   animatable=False),
        EffectSpec("cadre_photo", "Cadre photo",
                   "Bordure blanche de photo papier (à combiner avec une échelle réduite "
                   "et une légère rotation).", 100.0, group="Cadre"),
    )
}


@dataclass(slots=True)
class ClipEffect:
    id: str
    kind: str
    amount: float = 100.0
    enabled: bool = True
    # V0.10.4 : réglages propres à un effet (ex. zone de la censure, en
    # fraction de l'image : x, y, w, h).
    params: dict[str, float] = field(default_factory=dict)

    @property
    def property_name(self) -> str:
        return EFFECT_PROPERTY_PREFIX + self.id

    @property
    def label(self) -> str:
        spec = EFFECT_CATALOG.get(self.kind)
        return spec.label if spec else self.kind

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "kind": self.kind,
            "amount": round(float(self.amount), 4),
            "enabled": bool(self.enabled),
        }
        if self.params:
            data["params"] = {k: round(float(v), 6) for k, v in self.params.items()}
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ClipEffect | None:
        kind = str(data.get("kind", ""))
        if kind not in EFFECT_CATALOG:
            return None
        return cls(
            id=str(data.get("id") or uuid4().hex[:10]),
            kind=kind,
            amount=clamp_amount(data.get("amount", EFFECT_CATALOG[kind].default_amount)),
            enabled=bool(data.get("enabled", True)),
            params={
                str(k): float(v) for k, v in (data.get("params") or {}).items()
                if isinstance(v, (int, float))
            },
        )

    @classmethod
    def create(cls, kind: str) -> ClipEffect:
        if kind not in EFFECT_CATALOG:
            raise ValueError(f"Effet inconnu : {kind}")
        return cls(id=uuid4().hex[:10], kind=kind, amount=EFFECT_CATALOG[kind].default_amount)


def clamp_amount(value: object) -> float:
    try:
        return max(0.0, min(100.0, float(value)))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 100.0


def is_effect_property(name: str) -> bool:
    return str(name).startswith(EFFECT_PROPERTY_PREFIX) and len(str(name)) > len(EFFECT_PROPERTY_PREFIX)


def effect_id_of(name: str) -> str:
    return str(name)[len(EFFECT_PROPERTY_PREFIX):]


__all__ = [
    "ClipEffect",
    "EFFECT_CATALOG",
    "EFFECT_GROUPS",
    "EFFECT_PROPERTY_PREFIX",
    "EffectSpec",
    "clamp_amount",
    "effect_id_of",
    "is_effect_property",
]


# V0.13.3 : animations (zoom, déplacement…) montrées dans « Effets du clip »
# à côté de la pile d'effets : (clé, nom, propriétés).
MOTION_GROUPS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("zoom", "Zoom animé", ("scale_percent",)),
    ("position", "Déplacement animé", ("position_x", "position_y")),
    ("rotation", "Rotation animée", ("rotation_degrees",)),
    ("volume", "Volume animé", ("volume_db",)),
    ("opacity", "Opacité animée", ("opacity_percent",)),
)
