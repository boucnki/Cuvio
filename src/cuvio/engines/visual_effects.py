from __future__ import annotations

from cuvio.core.models import TimelineClip
from cuvio.core.color import COLOR_PROPERTY_DEFAULTS
from cuvio.core.transform_geometry import cropped_media_size
from cuvio.engines.keyframe_expression import property_keyframe_expression


def crop_filter(clip: TimelineClip) -> str:
    left = clip.crop_left_percent / 100.0
    right = clip.crop_right_percent / 100.0
    top = clip.crop_top_percent / 100.0
    bottom = clip.crop_bottom_percent / 100.0
    if max(left, right, top, bottom) < 0.000001:
        return ""
    width = max(0.01, 1.0 - left - right)
    height = max(0.01, 1.0 - top - bottom)
    # V0.9.0 : positions arrondies au pixel le plus proche (``exact=1``) et non
    # plus tronquées au pair inférieur. Le lecteur recadre un proxy 960x540 :
    # l'arrondi au pair y décalait l'image de près d'un pixel d'aperçu par
    # rapport à l'export (banc de parité).
    return (
        "crop="
        f"w='max(2,round(iw*{width:.9f}))':"
        f"h='max(2,round(ih*{height:.9f}))':"
        f"x='round(iw*{left:.9f})':"
        f"y='round(ih*{top:.9f})':exact=1"
    )


def flip_filters(clip: TimelineClip) -> list[str]:
    filters: list[str] = []
    if clip.flip_horizontal:
        filters.append("hflip")
    if clip.flip_vertical:
        filters.append("vflip")
    return filters


def color_filters(
    clip: TimelineClip,
    *,
    time_expression: str = "t",
) -> list[str]:
    """Return Cuvio's shared, animatable colour correction chain.

    The same expression is injected into the live preview and the exporter.
    ``eq`` is deliberately used for all controls: unlike a stack of
    unrelated filters, it evaluates every option on each frame and therefore
    follows Cuvio's smooth/linear/hold keyframe interpolation exactly.
    """

    if not clip.color_correction_enabled:
        return []
    active = False
    for name, default in COLOR_PROPERTY_DEFAULTS.items():
        values = clip.keyframes_for(name)
        if abs(float(getattr(clip, name)) - default) > 0.000001 or any(
            abs(float(item.value) - default) > 0.000001 for item in values
        ):
            active = True
            break
    if not active:
        return []

    def expression(name: str) -> str:
        values = clip.keyframes_for(name)
        if values:
            return property_keyframe_expression(
                values,
                time_expression=time_expression,
            )
        return _number(float(getattr(clip, name)))

    exposure = expression("exposure_ev")
    contrast = expression("contrast_percent")
    highlights = expression("highlights_percent")
    shadows = expression("shadows_percent")
    whites = expression("whites_percent")
    blacks = expression("blacks_percent")
    saturation = expression("saturation_percent")
    vibrance = expression("vibrance_percent")
    temperature = expression("temperature_percent")
    tint = expression("tint_percent")
    fade = expression("fade_percent")
    # Tone-zone controls are implemented in the same frame-evaluated filter
    # as the original correction.  This keeps animation, live preview and
    # export strictly on the same code path while providing familiar Lumetri-
    # style controls. Positive shadows/blacks lift the lower range; positive
    # highlights/whites open the upper range. Fade gently raises the floor and
    # compresses contrast.
    brightness_expression = (
        "clip("
        f"({exposure})*0.12+({highlights})*0.00035+({shadows})*0.0011+"
        f"({whites})*0.00025+({blacks})*0.0009+({fade})*0.0014,"
        "-0.75,0.75)"
    )
    contrast_expression = (
        "clip(1+"
        f"({contrast})/100+({highlights})*0.0012-({shadows})*0.0007+"
        f"({whites})*0.0013-({blacks})*0.0010-({fade})*0.003,"
        "0,2)"
    )
    saturation_expression = (
        f"clip((({saturation})/100)*(1+({vibrance})/300),0,2)"
    )
    # Channel gamma gives a responsive white-balance control while remaining
    # fast enough for preview. Positive temperature warms the image; positive
    # tint moves it towards magenta, matching the familiar Lumetri direction.
    tone_gamma = f"({shadows})*0.0035-({highlights})*0.0015"
    gamma_r = (
        f"clip(1+{tone_gamma}+({temperature})*0.004+({tint})*0.002,0.5,1.5)"
    )
    gamma_g = f"clip(1+{tone_gamma}-({tint})*0.004,0.5,1.5)"
    gamma_b = (
        f"clip(1+{tone_gamma}-({temperature})*0.004+({tint})*0.002,0.5,1.5)"
    )
    return [
        "eq="
        f"brightness='{brightness_expression}':"
        f"contrast='{contrast_expression}':"
        f"saturation='{saturation_expression}':"
        f"gamma_r='{gamma_r}':gamma_g='{gamma_g}':gamma_b='{gamma_b}':"
        "gamma_weight=0.85:eval=frame"
    ]


def cropped_source_size(
    clip: TimelineClip,
    width: int,
    height: int,
) -> tuple[float, float]:
    return cropped_media_size(
        width,
        height,
        clip.crop_left_percent,
        clip.crop_right_percent,
        clip.crop_top_percent,
        clip.crop_bottom_percent,
    )


def _number(value: float) -> str:
    text = f"{float(value):.9f}".rstrip("0").rstrip(".")
    return text if text not in {"", "-0"} else "0"
