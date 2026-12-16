from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from cuvio.core.transition_studio import (
    is_studio_transition,
    normalize_studio_parameters,
    studio_recipe,
)
from cuvio.core.transition_package import transition_package


TRANSITION_DIRECTIONS = ("left", "right", "up", "down")
TRANSITION_DIRECTION_LABELS = {
    "left": "Gauche",
    "right": "Droite",
    "up": "Haut",
    "down": "Bas",
    "free": "Angle libre",
}
DYNAMIC_TRANSITION_DIRECTIONS = (*TRANSITION_DIRECTIONS, "free")

LEGACY_SLIDE_DIRECTIONS = {
    "slide_left": "left",
    "slide_right": "right",
    "slide_up": "up",
    "slide_down": "down",
}

MOVEMENT_RECIPE_DEFAULTS: dict[str, Any] = {
    "direction": "left",
    "rotation_degrees": 0.0,
    "overshoot_percent": 0.0,
    "bounce_percent": 0.0,
    "curve_acceleration": 50.0,
    "curve_deceleration": 50.0,
}

DYNAMIC_RECIPE_DEFAULTS: dict[str, Any] = {
    **MOVEMENT_RECIPE_DEFAULTS,
    "angle_degrees": 180.0,
    "intensity_percent": 65.0,
    "center_x_percent": 50.0,
    "center_y_percent": 50.0,
    "motion_blur_percent": 25.0,
    "perspective_percent": 0.0,
    "elasticity_percent": 0.0,
    "shake_enabled": False,
    "shake_amount_percent": 12.0,
    "spin_enabled": False,
    "spin_degrees": 8.0,
}


@dataclass(frozen=True, slots=True)
class TransitionRecipe:
    kind: str
    family: str
    primitives: tuple[str, ...]
    defaults: dict[str, Any]


TRANSITION_RECIPES = {
    "slide": TransitionRecipe(
        "slide", "movement", ("directional_mask", "incoming_motion"),
        MOVEMENT_RECIPE_DEFAULTS,
    ),
    "push": TransitionRecipe(
        "push", "movement", ("outgoing_motion", "incoming_motion"),
        MOVEMENT_RECIPE_DEFAULTS,
    ),
    "zoom_out_soft": TransitionRecipe(
        "zoom_out_soft", "zoom", ("scale_out", "hard_handoff"),
        {**MOVEMENT_RECIPE_DEFAULTS, "zoom_amount_percent": 8.0},
    ),
    "whip_pan": TransitionRecipe(
        "whip_pan", "dynamic", ("angular_motion", "motion_blur", "handoff"),
        {
            **DYNAMIC_RECIPE_DEFAULTS,
            "intensity_percent": 90.0,
            "motion_blur_percent": 75.0,
            "perspective_percent": 12.0,
            "overshoot_percent": 8.0,
        },
    ),
    "zoom_in_out": TransitionRecipe(
        "zoom_in_out", "dynamic", ("pivot_zoom", "handoff", "motion_blur"),
        {
            **DYNAMIC_RECIPE_DEFAULTS,
            "intensity_percent": 55.0,
            "motion_blur_percent": 22.0,
            "bounce_percent": 6.0,
        },
    ),
    "motion_pop": TransitionRecipe(
        "motion_pop", "dynamic", ("punch_scale", "elasticity", "handoff"),
        {
            **DYNAMIC_RECIPE_DEFAULTS,
            "intensity_percent": 72.0,
            "motion_blur_percent": 16.0,
            "bounce_percent": 20.0,
            "elasticity_percent": 42.0,
            "overshoot_percent": 14.0,
        },
    ),
    "unfold": TransitionRecipe(
        "unfold", "dynamic", ("angular_matte", "perspective_edge", "handoff"),
        {
            **DYNAMIC_RECIPE_DEFAULTS,
            "intensity_percent": 65.0,
            "motion_blur_percent": 8.0,
            "perspective_percent": 38.0,
            "bounce_percent": 5.0,
        },
    ),
    "spiral": TransitionRecipe(
        "spiral", "dynamic", ("pivot_zoom", "rotation", "handoff", "motion_blur"),
        {
            **DYNAMIC_RECIPE_DEFAULTS,
            "intensity_percent": 72.0,
            "motion_blur_percent": 32.0,
            "center_x_percent": 50.0,
            "center_y_percent": 50.0,
            "spiral_turns": 1.15,
            "spiral_clockwise": True,
            "bounce_percent": 4.0,
        },
    ),
}


def recipe_for(kind: str) -> TransitionRecipe | None:
    return TRANSITION_RECIPES.get(str(kind))


def transition_has_visual_controls(kind: str) -> bool:
    """Whether the recipe deliberately exposes creative parameters.

    Fixed signature effects keep a single authored look. Their properties
    dialog changes duration only; this prevents meaningless easing/alignment
    controls from implying that every transition is a generic preset.
    """

    package = transition_package(kind)
    if package is not None:
        return bool(package.parameters)
    recipe = studio_recipe(kind)
    return str(kind) in {
        "slide", "push", "whip_pan", "zoom_in_out", "motion_pop", "unfold",
        "spiral",
    } or (recipe is not None and bool(recipe.parameters))


def default_recipe_parameters(kind: str) -> dict[str, Any]:
    legacy_direction = LEGACY_SLIDE_DIRECTIONS.get(str(kind))
    if legacy_direction:
        return {**MOVEMENT_RECIPE_DEFAULTS, "direction": legacy_direction}
    recipe = recipe_for(kind)
    if recipe is not None:
        return dict(recipe.defaults)
    studio = studio_recipe(kind)
    if studio is not None:
        return dict(studio.defaults)
    package = transition_package(kind)
    return dict(package.defaults) if package is not None else {}


def normalize_recipe_parameters(
    kind: str, parameters: dict[str, Any] | None
) -> dict[str, Any]:
    # V0.4.5.22: a migrated package with the same identifier as an older
    # Transition Studio recipe is authoritative.  Checking Studio first kept
    # projects on the legacy renderer even though a native V2 package existed.
    package = transition_package(kind)
    if package is not None:
        return package.normalize_parameters(parameters)
    if is_studio_transition(kind):
        return normalize_studio_parameters(kind, parameters)
    if str(kind) not in TRANSITION_RECIPES and not is_studio_transition(kind):
        # Preserve authored values when a project opens without its package.
        # The renderer uses a safe hard-cut fallback until it is relinked.
        return dict(parameters or {})
    dynamic = str(kind) in {
        "whip_pan", "zoom_in_out", "motion_pop", "unfold", "spiral",
    }
    if str(kind) not in {
        "slide", "push", "zoom_out_soft", "whip_pan", "zoom_in_out",
        "motion_pop", "unfold", "spiral", *LEGACY_SLIDE_DIRECTIONS,
    }:
        return {}
    values = default_recipe_parameters(kind)
    if isinstance(parameters, dict):
        values.update(parameters)
    direction = str(values.get("direction", "left"))
    allowed_directions = DYNAMIC_TRANSITION_DIRECTIONS if dynamic else TRANSITION_DIRECTIONS
    values["direction"] = direction if direction in allowed_directions else "left"
    values["rotation_degrees"] = _clamp_float(values.get("rotation_degrees"), -8.0, 8.0)
    values["overshoot_percent"] = _clamp_float(values.get("overshoot_percent"), 0.0, 35.0)
    values["bounce_percent"] = _clamp_float(values.get("bounce_percent"), 0.0, 35.0)
    values["curve_acceleration"] = _clamp_float(values.get("curve_acceleration"), 0.0, 100.0)
    values["curve_deceleration"] = _clamp_float(values.get("curve_deceleration"), 0.0, 100.0)
    if dynamic:
        values["angle_degrees"] = _clamp_float(values.get("angle_degrees"), -180.0, 180.0)
        values["intensity_percent"] = _clamp_float(values.get("intensity_percent"), 0.0, 100.0)
        values["center_x_percent"] = _clamp_float(values.get("center_x_percent"), 0.0, 100.0)
        values["center_y_percent"] = _clamp_float(values.get("center_y_percent"), 0.0, 100.0)
        values["motion_blur_percent"] = _clamp_float(values.get("motion_blur_percent"), 0.0, 100.0)
        values["perspective_percent"] = _clamp_float(values.get("perspective_percent"), 0.0, 100.0)
        values["elasticity_percent"] = _clamp_float(values.get("elasticity_percent"), 0.0, 100.0)
        values["shake_enabled"] = bool(values.get("shake_enabled", False))
        values["shake_amount_percent"] = _clamp_float(values.get("shake_amount_percent"), 0.0, 100.0)
        values["spin_enabled"] = bool(values.get("spin_enabled", False))
        values["spin_degrees"] = _clamp_float(values.get("spin_degrees"), -45.0, 45.0)
        if str(kind) == "spiral":
            values["spiral_turns"] = _clamp_float(
                values.get("spiral_turns", 1.15), 0.5, 2.5
            )
            values["spiral_clockwise"] = bool(
                values.get("spiral_clockwise", True)
            )
    if str(kind) == "zoom_out_soft":
        values["zoom_amount_percent"] = _clamp_float(
            values.get("zoom_amount_percent", 8.0), 1.0, 35.0
        )
    return values


def movement_direction(kind: str, parameters: dict[str, Any] | None) -> str:
    legacy = LEGACY_SLIDE_DIRECTIONS.get(str(kind))
    if legacy:
        return legacy
    return str(normalize_recipe_parameters(kind, parameters).get("direction", "left"))


def _clamp_float(value: Any, minimum: float, maximum: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = minimum
    return max(minimum, min(maximum, number))
