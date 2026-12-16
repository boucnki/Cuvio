from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256
from typing import Any

from cuvio.core.transition_recipes import normalize_recipe_parameters
from cuvio.core.transition_studio import studio_transition_ids, studio_transition_label
from cuvio.core.transition_package import package_transition_ids, transition_package


# V32.9 keeps a deliberately small, dependable *native* catalog.  It removes
# package bridges and the expensive blur/zoom/distortion families, but retains
# enough variety for real editing: fades, directional reveals, a simple push
# and the procedural cinema shutter.
ESSENTIAL_TRANSITION_KINDS = frozenset({
    "crossfade",
    "fade_black",
    "fade_white",
    "soft_dissolve",
    "slide_left",
    "slide_right",
    "slide_up",
    "slide_down",
    "push",
    "cinema_shutter",
})
# V0.20 : catalogue FFmpeg (xfade, cartes, flash, zoom…) — voir core/xfade_catalog.py
from cuvio.core.xfade_catalog import XFADE_CATALOG, XFADE_KINDS  # noqa: E402

TRANSITION_KINDS = set(ESSENTIAL_TRANSITION_KINDS) | set(XFADE_KINDS)

# V0.4.5.9.2 retires two movement recipes that were visually too close to
# Poussée.  Keep this migration at the model boundary so old projects open
# safely and are immediately saved with the supported, deterministic kind.
LEGACY_MOVEMENT_KINDS = {
    "cover": "push",
    "reveal": "push",
}

TRANSITION_LABELS = {
    "crossfade": "Fondu enchaîné",
    "fade_black": "Fondu au noir",
    "fade_white": "Fondu au blanc",
    "soft_dissolve": "Dissolution douce",
    "slide_left": "Glissement vers la gauche",
    "slide_right": "Glissement vers la droite",
    "slide_up": "Glissement vers le haut",
    "slide_down": "Glissement vers le bas",
    "circle_reveal": "Révélation circulaire",
    "zoom_soft": "Zoom doux",
    "blur_dissolve": "Fondu flouté",
    "zoom_impact": "Zoom Impact",
    "flash_bloom": "Flash Bloom",
    "cinema_shutter": "Obturateur cinématique",
    "light_sweep": "Balayage lumineux",
    "light_leak": "Fuite de lumière",
    "slide": "Glissement amélioré",
    "push": "Poussée",
    "cover": "Cover",
    "reveal": "Reveal",
    "zoom_out_soft": "Zoom arrière doux",
    "whip_pan": "Whip Pan",
    "zoom_in_out": "Zoom avant-arrière",
    "motion_pop": "Mouvement Pop",
    "unfold": "Mouvement de dépliage",
    "lens_blur": "Flou de l’objectif",
    "spiral": "Spirale",
    **{kind: studio_transition_label(kind) for kind in studio_transition_ids()},
    **{
        kind: transition_package(kind).label
        for kind in package_transition_ids()
        if transition_package(kind) is not None
    },
    **{kind: item.label for kind, item in XFADE_CATALOG.items()},
}

TRANSITION_ALIGNMENTS = {"before", "center", "after"}
TRANSITION_EASINGS = {"linear", "smooth", "ease_in", "ease_out", "custom"}
TRANSITION_ALIGNMENT_LABELS = {
    "before": "Avant la coupe",
    "center": "Centre de découpe",
    "after": "Après la coupe",
}
TRANSITION_EASING_LABELS = {
    "linear": "Linéaire",
    "smooth": "Douce",
    "ease_in": "Accélération",
    "ease_out": "Décélération",
    "custom": "Personnalisée",
}


def transition_label(kind: str) -> str:
    package = transition_package(kind)
    if package is not None:
        return package.label
    if str(kind) not in TRANSITION_KINDS:
        return f"Transition V2 manquante — {kind}"
    return TRANSITION_LABELS.get(str(kind), studio_transition_label(str(kind)))


def default_transition_alignment(kind: str) -> str:
    package = transition_package(kind)
    if package is not None:
        return package.default_alignment
    # Movement and Signature effects withdraw the outgoing image after the
    # edit. The incoming rush therefore starts playing immediately even when
    # it has no preroll. The four classic fades retain their centred timing.
    if str(kind) in XFADE_KINDS:
        return "center"
    if kind == "studio_mouse_bite":
        # Contract V2: the authored mouse scene owns the interval before the
        # edit. It reveals a held first frame of B; B itself starts at the cut.
        return "before"
    return "center" if kind in {
        "crossfade", "soft_dissolve", "fade_black", "fade_white",
        "cinema_shutter", "zoom_soft", "zoom_impact", "lens_blur",
        "flash_bloom", "light_sweep", "light_leak",
    } else "after"

MIN_TRANSITION_DURATION_US = 80_000
MAX_TRANSITION_DURATION_US = 10_000_000
DEFAULT_TRANSITION_DURATION_US = 800_000
FIXED_TRANSITION_DURATIONS_US = {
    "studio_mouse_bite": 1_600_000,
}


def transition_duration_is_editable(kind: str) -> bool:
    package = transition_package(kind)
    if package is not None:
        return package.duration_editable
    return str(kind) not in FIXED_TRANSITION_DURATIONS_US


@dataclass(slots=True)
class TimelineTransition:
    id: str
    kind: str
    outgoing_clip_id: str
    incoming_clip_id: str
    duration_us: int = DEFAULT_TRANSITION_DURATION_US
    alignment: str = ""
    easing: str = "smooth"
    recipe_parameters: dict[str, Any] = field(default_factory=dict)
    random_seed: int = 0
    # Ephemeral live-preview offset. It is deliberately omitted from project
    # serialization so saved edits keep only the canonical transition.
    preview_elapsed_us: int = 0
    # Local cut position in a sliced preview project. None in saved projects.
    preview_cut_us: int | None = None
    # Global timeline origin of a sliced live-preview project. Keeping this
    # ephemeral value lets the render graph preserve the exact sequence-frame
    # phase used by the full export.
    preview_origin_us: int = 0

    @property
    def label(self) -> str:
        return transition_label(self.kind)

    def clamp(self) -> None:
        self.kind = LEGACY_MOVEMENT_KINDS.get(self.kind, self.kind)
        if self.kind not in ESSENTIAL_TRANSITION_KINDS and self.kind not in XFADE_KINDS:
            # Package, blur, zoom, shake, whip, distortion and mascot effects
            # are intentionally retired. Old projects remain playable by
            # migrating only those removed effects to the safest equivalent.
            self.kind = "crossfade"
            self.recipe_parameters = {}
            self.alignment = "center"
            self.easing = "smooth"
        self.duration_us = max(
            MIN_TRANSITION_DURATION_US,
            min(MAX_TRANSITION_DURATION_US, int(self.duration_us)),
        )
        fixed_duration = FIXED_TRANSITION_DURATIONS_US.get(self.kind)
        package = transition_package(self.kind)
        if package is not None and not package.duration_editable:
            fixed_duration = package.default_duration_us
        if fixed_duration is not None:
            self.duration_us = int(fixed_duration)
            # Signature transitions are authored as one inseparable animation.
            # Pin the timing contract even if a hand-edited project carries
            # stale generic transition settings.
            self.alignment = default_transition_alignment(self.kind)
            self.easing = "smooth"
        if self.alignment not in TRANSITION_ALIGNMENTS:
            self.alignment = default_transition_alignment(self.kind)
        if self.easing not in TRANSITION_EASINGS:
            self.easing = "smooth"
        self.recipe_parameters = normalize_recipe_parameters(
            self.kind, self.recipe_parameters
        )
        self.random_seed = int(self.random_seed or 0)
        if self.random_seed <= 0:
            fingerprint = (
                f"{self.id}|{self.kind}|{self.outgoing_clip_id}|{self.incoming_clip_id}"
            )
            self.random_seed = int.from_bytes(
                sha256(fingerprint.encode("utf-8")).digest()[:4], "big"
            )
        self.preview_elapsed_us = max(0, int(self.preview_elapsed_us))
        if self.preview_cut_us is not None:
            self.preview_cut_us = int(self.preview_cut_us)
        self.preview_origin_us = max(0, int(self.preview_origin_us))

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "outgoing_clip_id": self.outgoing_clip_id,
            "incoming_clip_id": self.incoming_clip_id,
            "duration_us": int(self.duration_us),
            "alignment": self.alignment,
            "easing": self.easing,
            "recipe_parameters": dict(self.recipe_parameters),
            "random_seed": int(self.random_seed),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TimelineTransition":
        value = cls(
            id=str(data.get("id", "")),
            kind=str(data.get("kind", "crossfade")),
            outgoing_clip_id=str(data.get("outgoing_clip_id", "")),
            incoming_clip_id=str(data.get("incoming_clip_id", "")),
            duration_us=int(data.get("duration_us", DEFAULT_TRANSITION_DURATION_US)),
            alignment=str(data.get("alignment", "")),
            easing=str(data.get("easing", "smooth")),
            recipe_parameters=dict(data.get("recipe_parameters", {}) or {}),
            random_seed=int(data.get("random_seed", 0) or 0),
        )
        value.clamp()
        return value
