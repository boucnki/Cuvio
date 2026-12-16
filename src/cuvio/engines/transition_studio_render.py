from __future__ import annotations

"""Safe FFmpeg compiler for declarative Transition Studio matte programs."""

from math import hypot, pi, sin
from random import Random
from typing import Any

from cuvio.core.transition_studio import StudioTransitionRecipe


def outgoing_alpha_expression(
    recipe: StudioTransitionRecipe,
    parameters: dict[str, Any],
    progress: str,
    *,
    width: int,
    height: int,
    seed: int,
) -> str:
    """Compile a recipe to the alpha of the outgoing layer.

    Every supported primitive is guaranteed to start at alpha 1 and finish at
    alpha 0.  The live incoming timeline remains underneath for the complete
    program, so it never freezes or changes decoder at the hand-off.
    """

    if recipe.mask == "iris":
        reveal = _iris_mask(parameters, progress, width, height)
    elif recipe.mask == "bands":
        reveal = _bands_mask(parameters, progress)
    elif recipe.mask == "bites":
        reveal = _bites_mask(recipe, parameters, progress, width, height, seed)
    elif recipe.mask == "mouse_bites":
        reveal = _mouse_bites_mask(progress, width, height, seed)
    else:  # Registry validation makes this unreachable; keep a safe fallback.
        reveal = f"clip(({progress}),0,1)"
    # Feathered masks naturally evaluate to 0.5 on their exact geometric
    # boundary. Pin both temporal endpoints so no first-frame pinhole and no
    # last-frame remnant can survive the transition hand-off.
    return (
        f"if(lte(({progress}),0),1,"
        f"if(gte(({progress}),1),0,clip(1-({reveal}),0,1)))"
    )


def _iris_mask(
    parameters: dict[str, Any], progress: str, width: int, height: int
) -> str:
    cx = width * float(parameters.get("center_x_percent", 50.0)) / 100.0
    cy = height * float(parameters.get("center_y_percent", 50.0)) / 100.0
    # Six blade projections form a mechanical aperture.  This is
    # intentionally not Euclidean distance: the legacy implementation was
    # indistinguishable from the ordinary circular reveal.
    def blade_distance(x: float, y: float) -> float:
        dx, dy = x - cx, y - cy
        return max(
            abs(dx),
            abs(0.5 * dx + 0.866025404 * dy),
            abs(0.5 * dx - 0.866025404 * dy),
        )

    maximum = max(
        blade_distance(0, 0),
        blade_distance(width, 0),
        blade_distance(0, height),
        blade_distance(width, height),
    )
    softness = max(
        1.0,
        min(width, height)
        * (0.002 + 0.10 * float(parameters.get("softness_percent", 18.0)) / 100.0),
    )
    radius = f"{maximum + softness:.5f}*({progress})"
    dx = f"(X-{cx:.5f})"
    dy = f"(Y-{cy:.5f})"
    blades = (
        f"max(abs({dx}),max(abs(0.5*{dx}+0.866025404*{dy}),"
        f"abs(0.5*{dx}-0.866025404*{dy})))"
    )
    return f"clip((({radius})-({blades}))/{softness:.5f}+0.5,0,1)"


def _bands_mask(parameters: dict[str, Any], progress: str) -> str:
    count = max(3, min(16, int(parameters.get("complexity", 8))))
    stagger = max(0.0, min(0.8, float(parameters.get("stagger_percent", 38.0)) / 100.0))
    softness = max(0.001, 0.002 + 0.05 * float(parameters.get("softness_percent", 8.0)) / 100.0)
    direction = str(parameters.get("direction", "left"))
    horizontal = direction in {"left", "right"}
    band_index = f"min({count - 1},floor({'Y/H' if horizontal else 'X/W'}*{count}))"
    # A coprime multiplier yields a deterministic, non-linear strip order.
    order = f"mod(({band_index})*5,{count})/{max(1, count - 1)}"
    local = f"clip((({progress})-({order})*{stagger:.6f})/{1.0 - stagger:.6f},0,1)"
    axis = "X/W" if horizontal else "Y/H"
    if direction in {"right", "down"}:
        axis = f"(1-({axis}))"
    return f"clip((({local})-({axis}))/{softness:.6f}+0.5,0,1)"


def _bites_mask(
    recipe: StudioTransitionRecipe,
    parameters: dict[str, Any],
    progress: str,
    width: int,
    height: int,
    seed: int,
) -> str:
    count = max(4, min(18, int(parameters.get("complexity", 11))))
    intensity = max(0.1, min(1.0, float(parameters.get("intensity_percent", 72.0)) / 100.0))
    softness_percent = max(0.0, min(100.0, float(parameters.get("softness_percent", 12.0))))
    feather = max(1.0, min(width, height) * (0.002 + 0.045 * softness_percent / 100.0))
    finish_at = max(0.50, min(0.88, float(recipe.program.get("finish_at", 0.72))))
    direction = str(parameters.get("direction", "left"))
    random = Random(int(seed) & 0xFFFFFFFF)
    circles: list[str] = []
    finish = f"clip((({progress})-{finish_at:.6f})/{1.0 - finish_at:.6f},0,1)"
    diagonal = hypot(width, height)
    expansion = f"{diagonal * 0.74:.5f}*pow(({finish}),2)"
    for index in range(count):
        activation = (index / max(1, count - 1)) * finish_at * 0.82
        along = 0.08 + 0.82 * index / max(1, count - 1)
        across = 0.08 + 0.84 * random.random()
        if direction == "left":
            cx, cy = width * along, height * across
        elif direction == "right":
            cx, cy = width * (1.0 - along), height * across
        elif direction == "up":
            cx, cy = width * across, height * along
        else:
            cx, cy = width * across, height * (1.0 - along)
        local = f"clip((({progress})-{activation:.6f})/{max(0.08, finish_at - activation):.6f},0,1)"
        radius = min(width, height) * (0.055 + random.random() * 0.075) * (0.65 + 0.75 * intensity)
        # The late completion is the continuation of each existing hole. One
        # max radius is mathematically equivalent to the previous pair of
        # circles but halves the expensive hypot evaluations per matte pixel.
        animated_radius = f"max({radius:.5f}*({local}),({expansion}))"
        circles.append(
            f"clip((({animated_radius})-hypot(X-{cx:.5f},Y-{cy:.5f}))/{feather:.5f}+0.5,0,1)"
        )
    return _nested_max(circles)


def _mouse_bites_mask(
    progress: str, width: int, height: int, seed: int
) -> str:
    """Organic holes following the animated mouse, with no hidden wipe."""

    random = Random((int(seed) ^ 0x4D4F5553) & 0xFFFFFFFF)
    count = 13
    feather = max(1.0, min(width, height) * 0.018)
    bites: list[str] = []
    for index in range(count):
        phase = index / max(1, count - 1)
        activation = 0.04 + phase * 0.66
        cx = width * (1.02 - 0.94 * phase)
        cy = height * (
            0.50
            + 0.16 * sin(phase * 4.2 * pi)
            + (random.random() - 0.5) * 0.08
        )
        local = (
            f"clip((({progress})-{activation:.6f})/0.105,0,1)"
        )
        base_radius = min(width, height) * (0.095 + 0.035 * random.random())
        finish = f"clip((({progress})-0.68)/0.32,0,1)"
        expansion = hypot(width, height) * (0.70 + 0.08 * random.random())
        radius = f"({base_radius:.5f}*({local})+{expansion:.5f}*pow(({finish}),2))"
        bites.append(
            f"clip((({radius})-hypot(X-{cx:.5f},Y-{cy:.5f}))/"
            f"{feather:.5f}+0.5,0,1)"
        )
    return _nested_max(bites)


def _nested_max(expressions: list[str]) -> str:
    if not expressions:
        return "0"
    result = expressions[0]
    for expression in expressions[1:]:
        result = f"max(({result}),({expression}))"
    return result
