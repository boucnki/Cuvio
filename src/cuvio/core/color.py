from __future__ import annotations


COLOR_PROPERTY_DEFAULTS: dict[str, float] = {
    "exposure_ev": 0.0,
    "contrast_percent": 0.0,
    "highlights_percent": 0.0,
    "shadows_percent": 0.0,
    "whites_percent": 0.0,
    "blacks_percent": 0.0,
    "saturation_percent": 100.0,
    "vibrance_percent": 0.0,
    "temperature_percent": 0.0,
    "tint_percent": 0.0,
    "fade_percent": 0.0,
}

COLOR_PROPERTY_NAMES = tuple(COLOR_PROPERTY_DEFAULTS)


def clamp_color_value(property_name: str, value: float) -> float:
    limits = {
        "exposure_ev": (-3.0, 3.0),
        "contrast_percent": (-100.0, 100.0),
        "highlights_percent": (-100.0, 100.0),
        "shadows_percent": (-100.0, 100.0),
        "whites_percent": (-100.0, 100.0),
        "blacks_percent": (-100.0, 100.0),
        "saturation_percent": (0.0, 200.0),
        "vibrance_percent": (-100.0, 100.0),
        "temperature_percent": (-100.0, 100.0),
        "tint_percent": (-100.0, 100.0),
        "fade_percent": (0.0, 100.0),
    }
    if property_name not in limits:
        raise ValueError(f"Propriété couleur inconnue : {property_name}")
    low, high = limits[property_name]
    return max(low, min(high, float(value)))


def blend_automatic_color(
    values: dict[str, float],
    intensity_percent: float,
) -> dict[str, float]:
    """Blend an automatic suggestion with the neutral colour state."""

    amount = max(0.0, min(100.0, float(intensity_percent))) / 100.0
    return {
        name: clamp_color_value(
            name,
            default + (float(values.get(name, default)) - default) * amount,
        )
        for name, default in COLOR_PROPERTY_DEFAULTS.items()
    }


def color_values_are_neutral(values: dict[str, float], tolerance: float = 0.000001) -> bool:
    return all(
        abs(float(values.get(name, default)) - default) <= tolerance
        for name, default in COLOR_PROPERTY_DEFAULTS.items()
    )
