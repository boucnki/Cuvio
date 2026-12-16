"""Calques (V0.10.7) : modes de fusion et préréglages d'incrustation.

Les modes de fusion suivent les définitions habituelles (W3C / Photoshop) sur
les valeurs RVB encodées : ``B`` = pistes du dessous, ``S`` = le clip.  La
transparence du clip (opacité, fondus, bords) dose le résultat :
``sortie = B·(1-a) + mode(B, S)·a``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class BlendMode:
    key: str
    label: str
    ffmpeg: str  # mode du filtre FFmpeg ``blend``
    hint: str = ""
    # Ordre des entrées de ``blend`` : FFmpeg n'a pas la même convention
    # selon le mode. Vérifié par mesure contre les formules de référence
    # (``test_calques_v0107``) : le plus souvent le fond doit être l'entrée
    # du haut ; pour Densité couleur ± c'est le clip.
    layer_on_top: bool = False


BLEND_MODES: tuple[BlendMode, ...] = (
    BlendMode("normal", "Normal", "normal"),
    BlendMode("multiply", "Produit", "multiply", "assombrit : le blanc disparaît"),
    BlendMode("screen", "Écran", "screen", "éclaircit : le noir disparaît"),
    BlendMode("overlay", "Incrustation", "overlay", "contraste, garde les détails"),
    # Variante « Pegtop » de la lumière tamisée (FFmpeg) : continue, très
    # proche de celle de Photoshop.
    BlendMode("softlight", "Lumière tamisée", "softlight", "incrustation douce"),
    BlendMode("hardlight", "Lumière crue", "hardlight", "incrustation forte"),
    BlendMode("darken", "Obscurcir", "darken", "garde le plus sombre"),
    BlendMode("lighten", "Éclaircir", "lighten", "garde le plus clair"),
    BlendMode("add", "Ajout", "addition", "additionne la lumière (flammes, lueurs)"),
    BlendMode("color_dodge", "Densité couleur −", "dodge", "éclaircit fortement", True),
    BlendMode("color_burn", "Densité couleur +", "burn", "assombrit fortement", True),
    BlendMode("difference", "Différence", "difference", "écart entre les images"),
    BlendMode("exclusion", "Exclusion", "exclusion", "différence adoucie"),
    BlendMode("subtract", "Soustraction", "subtract", "retire le clip du fond"),
)
BLEND_MODE_KEYS = frozenset(mode.key for mode in BLEND_MODES)
_BY_KEY = {mode.key: mode for mode in BLEND_MODES}


def blend_mode(key: str) -> BlendMode:
    return _BY_KEY.get(str(key), BLEND_MODES[0])


_HEX = re.compile(r"^#?([0-9a-fA-F]{6})$")


def normalized_color(value: str, default: str = "#ffffff") -> str:
    match = _HEX.match(str(value or "").strip())
    return f"#{match.group(1).lower()}" if match else default


# --- Préréglages d'incrustation ---------------------------------------------

@dataclass(frozen=True)
class LayerPreset:
    key: str
    label: str
    # Zone visée, en fraction du cadre (x, y, largeur, hauteur).
    region: tuple[float, float, float, float]
    # True : le clip est recadré pour remplir la zone (écran partagé) ;
    # False : il garde son format et tient dans la zone (image dans l'image).
    fill: bool
    border_percent: float = 0.0
    corner_radius_percent: float = 0.0


PIP_SIZE = 0.34
PIP_MARGIN = 0.04

LAYER_PRESETS: tuple[LayerPreset, ...] = (
    LayerPreset("pip_haut_gauche", "↖ Coin haut gauche", (0, 0, PIP_SIZE, PIP_SIZE), False, 1.5, 12),
    LayerPreset("pip_haut_droite", "↗ Coin haut droit", (1, 0, PIP_SIZE, PIP_SIZE), False, 1.5, 12),
    LayerPreset("pip_bas_gauche", "↙ Coin bas gauche", (0, 1, PIP_SIZE, PIP_SIZE), False, 1.5, 12),
    LayerPreset("pip_bas_droite", "↘ Coin bas droit", (1, 1, PIP_SIZE, PIP_SIZE), False, 1.5, 12),
    LayerPreset("moitie_gauche", "◧ Moitié gauche", (0.0, 0.0, 0.5, 1.0), True),
    LayerPreset("moitie_droite", "◨ Moitié droite", (0.5, 0.0, 0.5, 1.0), True),
    LayerPreset("moitie_haut", "⬒ Moitié haut", (0.0, 0.0, 1.0, 0.5), True),
    LayerPreset("moitie_bas", "⬓ Moitié bas", (0.0, 0.5, 1.0, 0.5), True),
    LayerPreset("plein_cadre", "▣ Plein cadre", (0.0, 0.0, 1.0, 1.0), True),
)
LAYER_PRESET_KEYS = frozenset(item.key for item in LAYER_PRESETS)
_PRESET_BY_KEY = {item.key: item for item in LAYER_PRESETS}


def layer_preset(key: str) -> LayerPreset | None:
    return _PRESET_BY_KEY.get(str(key))


@dataclass(frozen=True)
class LayerPlacement:
    position_x: float
    position_y: float
    scale_percent: float
    crop_left_percent: float
    crop_right_percent: float
    crop_top_percent: float
    crop_bottom_percent: float


def preset_placement(
    preset: LayerPreset,
    source_width: int,
    source_height: int,
    frame_width: int,
    frame_height: int,
) -> LayerPlacement:
    """Position, échelle et recadrage qui placent le clip dans la zone.

    ``position_*`` est le décalage du centre du clip par rapport au centre du
    cadre, en pixels du projet (convention du moniteur et du rendu).
    """

    fw, fh = max(2, int(frame_width)), max(2, int(frame_height))
    sw, sh = max(1, int(source_width)), max(1, int(source_height))
    x, y, w, h = preset.region
    crop = [0.0, 0.0, 0.0, 0.0]  # gauche, droite, haut, bas
    if preset.fill:
        zone_w, zone_h = w * fw, h * fh
        target = zone_w / zone_h
        aspect = sw / sh
        if aspect > target * 1.0005:
            keep = target / aspect
            crop[0] = crop[1] = (1.0 - keep) / 2.0 * 100.0
        elif aspect < target / 1.0005:
            keep = aspect / target
            crop[2] = crop[3] = (1.0 - keep) / 2.0 * 100.0
        cw = sw * (1.0 - (crop[0] + crop[1]) / 100.0)
        ch = sh * (1.0 - (crop[2] + crop[3]) / 100.0)
        fit = min(fw / cw, fh / ch)
        fitted_w = cw * fit
        scale = zone_w / max(1.0, fitted_w)
        left, top = x * fw, y * fh
        centre_x = left + zone_w / 2.0
        centre_y = top + zone_h / 2.0
    else:
        fit = min(fw / sw, fh / sh)
        fitted_w, fitted_h = sw * fit, sh * fit
        # Le clip tient dans une boîte d'un tiers du cadre (plus large dans
        # un projet vertical, où un tiers serait minuscule).
        portrait = fh > fw
        box_w = fw * (0.55 if portrait else PIP_SIZE)
        box_h = fh * (0.30 if portrait else PIP_SIZE)
        scale = min(box_w / fitted_w, box_h / fitted_h)
        size_w, size_h = fitted_w * scale, fitted_h * scale
        margin = PIP_MARGIN * min(fw, fh)
        centre_x = margin + size_w / 2.0 if x < 0.5 else fw - margin - size_w / 2.0
        centre_y = margin + size_h / 2.0 if y < 0.5 else fh - margin - size_h / 2.0
    return LayerPlacement(
        position_x=round(centre_x - fw / 2.0, 3),
        position_y=round(centre_y - fh / 2.0, 3),
        scale_percent=round(max(1.0, min(400.0, scale * 100.0)), 4),
        crop_left_percent=round(crop[0], 4),
        crop_right_percent=round(crop[1], 4),
        crop_top_percent=round(crop[2], 4),
        crop_bottom_percent=round(crop[3], 4),
    )


__all__ = [
    "BLEND_MODES",
    "ClipMask",
    "MASK_MODES",
    "MASK_SHAPES",
    "MAX_MASKS",
    "BLEND_MODE_KEYS",
    "BlendMode",
    "LAYER_PRESETS",
    "LAYER_PRESET_KEYS",
    "LayerPlacement",
    "LayerPreset",
    "blend_mode",
    "layer_preset",
    "normalized_color",
    "preset_placement",
]


# --- Masques (V0.10.8) -------------------------------------------------------

MASK_SHAPES = {"rect": "Rectangle", "ellipse": "Ellipse", "rounded": "Rectangle arrondi"}
MASK_MODES = {"add": "Ajouter", "subtract": "Retirer"}
MAX_MASKS = 6


@dataclass
class ClipMask:
    """Forme qui garde (ou retire) une zone de l'image du clip.

    Coordonnées en fraction de l'image du clip (recadrée) : ``x``/``y`` coin
    haut gauche, ``w``/``h`` taille ; elles suivent le clip quand il bouge.
    ``feather_percent`` : bord adouci, en % du plus petit côté du clip.
    """

    id: str
    shape: str = "ellipse"
    x: float = 0.25
    y: float = 0.25
    w: float = 0.5
    h: float = 0.5
    feather_percent: float = 3.0
    invert: bool = False
    mode: str = "add"

    def clamp(self) -> None:
        if self.shape not in MASK_SHAPES:
            self.shape = "ellipse"
        if self.mode not in MASK_MODES:
            self.mode = "add"
        self.w = max(0.01, min(4.0, float(self.w)))
        self.h = max(0.01, min(4.0, float(self.h)))
        self.x = max(-2.0, min(2.0, float(self.x)))
        self.y = max(-2.0, min(2.0, float(self.y)))
        self.feather_percent = max(0.0, min(50.0, float(self.feather_percent)))
        self.invert = bool(self.invert)

    def to_dict(self) -> dict:
        return {
            "id": self.id, "shape": self.shape,
            "x": round(self.x, 5), "y": round(self.y, 5),
            "w": round(self.w, 5), "h": round(self.h, 5),
            "feather_percent": round(self.feather_percent, 3),
            "invert": self.invert, "mode": self.mode,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "ClipMask | None":
        try:
            mask = cls(
                id=str(data.get("id") or _new_id()),
                shape=str(data.get("shape", "ellipse")),
                x=float(data.get("x", 0.25)), y=float(data.get("y", 0.25)),
                w=float(data.get("w", 0.5)), h=float(data.get("h", 0.5)),
                feather_percent=float(data.get("feather_percent", 3.0)),
                invert=bool(data.get("invert", False)),
                mode=str(data.get("mode", "add")),
            )
        except (TypeError, ValueError, AttributeError):
            return None
        mask.clamp()
        return mask

    @classmethod
    def create(cls, shape: str, x: float, y: float, w: float, h: float) -> "ClipMask":
        mask = cls(id=_new_id(), shape=shape, x=x, y=y, w=w, h=h)
        mask.clamp()
        return mask


def _new_id() -> str:
    from uuid import uuid4

    return uuid4().hex[:10]
