"""Shared visual filter plan consumed by preview and final export."""
from __future__ import annotations

import re

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from math import ceil, hypot, sqrt
from pathlib import Path

from cuvio.core.models import MediaAsset, Project, TimelineClip, TitleClip
from cuvio.core.title_animation import duration_us_to_frames
from cuvio.engines.keyframe_expression import (
    animated_opacity_filters,
    property_keyframe_expression,
)
from cuvio.engines.visual_effects import color_filters, crop_filter, flip_filters
from cuvio.engines.title_animation_runtime import (
    effective_title_opacity_keyframes,
    maximum_animation_scale_factor,
    title_animation_affects_property,
    title_animation_property_expression,
    title_animation_texture_frame_expression,
)


MAX_STILL_RENDER_DIMENSION = 8192
MIN_STILL_WORKING_DIMENSION = 256


def title_scale_safety_factor(
    source_width: int,
    source_height: int,
    maximum_scale_x: float,
    maximum_scale_y: float,
) -> float:
    """Return one stable limiter for the complete title animation.

    Recomputing this limiter from the animated scale on every frame turns it
    into the inverse of Breathing, Pulse or Impact as soon as a large title
    reaches the texture ceiling. A constant factor based on the largest frame
    keeps the allocation safe without cancelling relative motion.
    """

    width = max(1.0, float(source_width) * max(0.000001, maximum_scale_x))
    height = max(1.0, float(source_height) * max(0.000001, maximum_scale_y))
    return max(
        0.000001,
        min(
            1.0,
            MAX_STILL_RENDER_DIMENSION / width,
            MAX_STILL_RENDER_DIMENSION / height,
            sqrt(16_000_000.0 / max(1.0, width * height)),
        ),
    )


@dataclass(frozen=True, slots=True)
class TitleLayerInput:
    input_index: int
    width: int
    height: int
    raster_scale: float = 1.0
    frame_count: int = 1
    atlas_columns: int = 1


def directional_blur_geq(
    blur_expression: str,
    angle_expression: str,
    maximum_blur_px: float,
) -> str:
    """Motion blur along one direction for an RGBA title texture.

    * Colours are averaged with alpha weighting: averaging straight RGB with
      transparent (black) neighbours produced dark fringes around letters.
    * The number of taps grows with the blur length so large values give a
      continuous streak instead of a few visible copies of the text.
    """

    reach = max(0.0, float(maximum_blur_px))
    taps = int(ceil(reach * 2.0 / 2.0)) + 1
    taps = max(5, min(25, taps))
    if taps % 2 == 0:
        taps += 1
    half = (taps - 1) / 2
    coordinates: list[tuple[str, str]] = []
    for index in range(taps):
        factor = (index - half) / half
        offset = f"({blur_expression})*{factor:.4f}"
        coordinates.append(
            (
                f"clip(X+({offset})*cos(({angle_expression})*PI/180),0,W-1)",
                f"clip(Y+({offset})*sin(({angle_expression})*PI/180),0,H-1)",
            )
        )
    alpha_sum = "+".join(f"alpha({x},{y})" for x, y in coordinates)
    channels = []
    for option, function in (("r", "r"), ("g", "g"), ("b", "b")):
        weighted = "+".join(
            f"{function}({x},{y})*alpha({x},{y})" for x, y in coordinates
        )
        channels.append(f"{option}='({weighted})/max({alpha_sum},0.0001)'")
    channels.append(f"a='({alpha_sum})/{taps}'")
    graph = "geq=" + ":".join(channels)
    step = 2.0 * reach / (taps - 1)
    if step > 1.5:
        # Melt the remaining gaps between taps into one continuous streak.
        graph += f",gblur=sigma={step * 0.6:.3f}"
    return graph


def renderable_titles(project: Project) -> tuple[TitleClip, ...]:
    return tuple(
        title
        for title in project.timeline.sorted_title_clips()
        if title.text and project.timeline.is_video_enabled(title.track)
    )


def append_title_track_layers(
    graph: list[str],
    current_video: str,
    project: Project,
    *,
    track: int | None,
    output_width: int,
    output_height: int,
    fps: str,
    title_inputs: Mapping[str, TitleLayerInput],
    namespace: str,
    title_layers: Iterable[TitleClip] | None = None,
) -> tuple[str, int]:
    """Append native-title textures with Cuvio's canonical export math."""
    count = 0
    scale_x = output_width / max(1, project.settings.width)
    scale_y = output_height / max(1, project.settings.height)
    layers = renderable_titles(project) if title_layers is None else tuple(title_layers)
    for title in layers:
        if track is not None and title.track != int(track):
            continue
        source = title_inputs.get(title.id)
        if source is None:
            continue
        local = f"{namespace}title{count}"
        duration_s = title.duration_us / 1_000_000
        start_s = title.timeline_start_us / 1_000_000
        frame_count = max(
            1,
            duration_us_to_frames(
                title.duration_us,
                project.settings.fps_numerator,
                project.settings.fps_denominator,
            ),
        )
        def title_expression(
            name: str,
            static: float,
            *,
            time_expression: str = "t",
            value_scale: float = 1.0,
        ) -> str:
            points = title.keyframes_for(name)
            if not title_animation_affects_property(title, name):
                if points:
                    return property_keyframe_expression(
                        points,
                        time_expression=time_expression,
                        value_scale=value_scale,
                    )
                return f"{float(static) * value_scale:.9f}"
            if points:
                base = property_keyframe_expression(
                    points,
                    time_expression=time_expression,
                )
            else:
                base = f"{float(static):.9f}"
            effective = title_animation_property_expression(
                title,
                name,
                base,
                time_expression=time_expression,
                fps_numerator=project.settings.fps_numerator,
                fps_denominator=project.settings.fps_denominator,
                frame_width=project.settings.width,
                frame_height=project.settings.height,
            )
            if abs(value_scale - 1.0) > 0.000000001:
                return f"({effective})*{value_scale:.9f}"
            return effective

        def maximum_value(name: str, static: float) -> float:
            points = title.keyframes_for(name)
            return max(float(point.value) for point in points) if points else float(static)

        scale_expression = title_expression(
            "scale_percent",
            title.scale_percent,
            value_scale=0.01 / max(1.0, source.raster_scale),
        )
        scale_x_expression = title_expression(
            "scale_x_percent",
            title.scale_x_percent,
            value_scale=0.01,
        )
        scale_y_expression = title_expression(
            "scale_y_percent",
            title.scale_y_percent,
            value_scale=0.01,
        )
        scale_factor_x = (
            f"{scale_x:.9f}*({scale_expression})*({scale_x_expression})"
        )
        scale_factor_y = (
            f"{scale_y:.9f}*({scale_expression})*({scale_y_expression})"
        )
        maximum_uniform_scale = (
            maximum_value("scale_percent", title.scale_percent)
            * maximum_animation_scale_factor(title)
            / 100.0
            / max(1.0, source.raster_scale)
        )
        maximum_x_scale = (
            maximum_value("scale_x_percent", title.scale_x_percent) / 100.0
        )
        maximum_y_scale = (
            maximum_value("scale_y_percent", title.scale_y_percent) / 100.0
        )
        # The allocation ceiling is fixed for the entire title. This preserves
        # the visible variation of scale accents even at extreme user zooms.
        safety_factor = title_scale_safety_factor(
            source.width,
            source.height,
            scale_x * maximum_uniform_scale * maximum_x_scale,
            scale_y * maximum_uniform_scale * maximum_y_scale,
        )
        safety_expression = f"{safety_factor:.9f}"
        chain = [
            f"[{source.input_index}:v:0]trim=end_frame=1",
            "setpts=PTS-STARTPTS",
            "format=rgba",
            f"loop=loop={max(0, frame_count - 1)}:size=1:start=0",
            # V0.9.0 : une image PNG arrive en base de temps 1/25 ; N/(fps*TB)
            # était arrondi au 1/25 s (images doublées, animations décalées
            # jusqu'à une image à 30 i/s). Base de temps = durée d'une image :
            # chaque horodatage tombe juste.
            f"settb=expr=1/({fps})",
            f"setpts=N/(({fps})*TB)",
            f"trim=duration={duration_s:.6f}",
        ]
        if source.frame_count > 1:
            atlas_columns = max(1, source.atlas_columns)
            texture_frame = title_animation_texture_frame_expression(
                title,
                source.frame_count,
                time_expression="t",
                fps_numerator=project.settings.fps_numerator,
                fps_denominator=project.settings.fps_denominator,
            )
            chain.append(
                "crop="
                f"w={source.width}:h={source.height}:"
                f"x='mod(({texture_frame}),{atlas_columns})*{source.width}':"
                f"y='floor(({texture_frame})/{atlas_columns})*{source.height}'"
            )
        semantic_crop = (
            title_animation_affects_property(title, "crop_left_percent")
            or title_animation_affects_property(title, "crop_right_percent")
        )
        semantic_opacity = title_animation_affects_property(
            title, "opacity_percent"
        )
        semantic_opacity_via_geq = (
            semantic_opacity
            and title.property_changes_over_time("opacity_percent")
        )
        needs_crop = (
            maximum_value("crop_left_percent", title.crop_left_percent) > 0.000001
            or maximum_value("crop_right_percent", title.crop_right_percent) > 0.000001
            or semantic_crop
        )
        if needs_crop or semantic_opacity_via_geq:
            crop_left_expression = title_expression(
                "crop_left_percent",
                title.crop_left_percent,
                time_expression="T",
                value_scale=0.01,
            )
            crop_right_expression = title_expression(
                "crop_right_percent",
                title.crop_right_percent,
                time_expression="T",
                value_scale=0.01,
            )
            crop_right_expression = (
                f"min(({crop_right_expression}),max(0,0.99-({crop_left_expression})))"
            )
            alpha_expression = "alpha(X,Y)"
            if needs_crop:
                alpha_expression = (
                    "if(between(X,W*(" + crop_left_expression + "),"
                    "W*(1-(" + crop_right_expression + "))),"
                    + alpha_expression + ",0)"
                )
            if semantic_opacity_via_geq:
                opacity_expression = title_expression(
                    "opacity_percent",
                    title.opacity_percent,
                    time_expression="T",
                    value_scale=0.01,
                )
                alpha_expression = f"({alpha_expression})*({opacity_expression})"
            chain.append(
                "geq="
                "r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':"
                f"a='{alpha_expression}'"
            )
        chain.extend([
            "scale="
            f"w='max(2,trunc(iw*({scale_factor_x})*{safety_expression}/2)*2)':"
            f"h='max(2,trunc(ih*({scale_factor_y})*{safety_expression}/2)*2)':"
            "eval=frame:flags=bicubic",
        ])
        if (
            title.property_changes_over_time("scale_percent")
            or title.property_changes_over_time("scale_x_percent")
            or title.property_changes_over_time("scale_y_percent")
            or title_animation_affects_property(title, "scale_percent")
            or title_animation_affects_property(title, "scale_x_percent")
            or title_animation_affects_property(title, "scale_y_percent")
        ):
            # V0.9.0 (banc de parité) : un titre dont la taille varie (Pop,
            # Zoom, rebonds, images-clés d'échelle) doit garder une taille
            # d'image constante. FFmpeg 8 ramène sinon chaque image à la
            # taille de la première avant l'overlay : le titre restait figé à
            # ~82 % de sa taille après un « Pop ». Le texte reste centré, comme
            # l'overlay le place par son centre.
            pad_width = max(2, ceil(
                source.width * scale_x * maximum_uniform_scale * maximum_x_scale
                * safety_factor * 1.25 / 2.0) * 2 + 4)
            pad_height = max(2, ceil(
                source.height * scale_y * maximum_uniform_scale * maximum_y_scale
                * safety_factor * 1.25 / 2.0) * 2 + 4)
            chain.append(
                f"pad=w='max(iw,{pad_width})':h='max(ih,{pad_height})':"
                "x='(ow-iw)/2':y='(oh-ih)/2':color=black@0:eval=frame"
            )
        semantic_blur = title_animation_affects_property(
            title, "directional_blur_px"
        )
        if (
            maximum_value("directional_blur_px", title.directional_blur_px) > 0.000001
            or semantic_blur
        ):
            # Blur values are sequence pixels: follow the output scale so the
            # reduced-size preview looks like the export.
            blur_expression = title_expression(
                "directional_blur_px",
                title.directional_blur_px,
                time_expression="T",
                value_scale=scale_x,
            )
            angle_expression = title_expression(
                "directional_blur_angle_degrees",
                title.directional_blur_angle_degrees,
                time_expression="T",
            )
            maximum_blur = (
                maximum_value("directional_blur_px", title.directional_blur_px) * scale_x
            )
            reach = max(maximum_blur, 24.0 * scale_x) if semantic_blur else maximum_blur
            # Transparent room for the streak (the texture is overlaid by its
            # centre, so symmetric padding keeps the title in place).
            margin = int(ceil(reach)) + 2
            chain.append(
                f"pad=w=iw+{2 * margin}:h=ih+{2 * margin}:x={margin}:y={margin}:"
                "color=black@0"
            )
            chain.append(directional_blur_geq(blur_expression, angle_expression, reach))
        rotation_points = title.keyframes_for("rotation_degrees")
        semantic_rotation = title_animation_affects_property(
            title, "rotation_degrees"
        )
        if title.property_changes_over_time("rotation_degrees") or semantic_rotation:
            rotation_expression = title_expression(
                "rotation_degrees",
                title.rotation_degrees,
                time_expression="t",
            )
            maximum_width = source.width * scale_x * maximum_uniform_scale * maximum_x_scale
            maximum_height = source.height * scale_y * maximum_uniform_scale * maximum_y_scale
            canvas = min(
                4096,
                max(2, ceil(hypot(maximum_width, maximum_height) / 2.0) * 2),
            )
            chain.append(
                f"rotate='({rotation_expression})*PI/180':ow={canvas}:oh={canvas}:c=black@0"
            )
        else:
            effective_rotation = (
                float(rotation_points[0].value)
                if rotation_points
                else title.rotation_degrees
            )
            if abs(effective_rotation) <= 0.000001:
                effective_rotation = 0.0
            angle = f"{effective_rotation:.9f}*PI/180"
        if (
            not title.property_changes_over_time("rotation_degrees")
            and not semantic_rotation
            and abs(effective_rotation) > 0.000001
        ):
            chain.append(
                f"rotate='{angle}':ow='min(4096,ceil(rotw({angle})/2)*2)':"
                f"oh='min(4096,ceil(roth({angle})/2)*2)':c=black@0"
            )
        opacity_points = title.keyframes_for("opacity_percent")
        if semantic_opacity and not semantic_opacity_via_geq:
            chain.extend(
                animated_opacity_filters(
                    effective_title_opacity_keyframes(
                        title,
                        project.settings.fps_numerator,
                        project.settings.fps_denominator,
                        project.settings.width,
                        project.settings.height,
                    ),
                    duration_us=title.duration_us,
                    instance_name=f"{local}semanticopacity",
                )
            )
        elif semantic_opacity_via_geq:
            pass
        elif title.property_changes_over_time("opacity_percent"):
            chain.extend(
                animated_opacity_filters(
                    opacity_points,
                    duration_us=title.duration_us,
                    instance_name=f"{local}opacity",
                )
            )
        else:
            effective_opacity = (
                float(opacity_points[0].value)
                if opacity_points
                else title.opacity_percent
            )
            if abs(effective_opacity - 100.0) > 0.000001:
                chain.append(f"colorchannelmixer=aa={effective_opacity / 100.0:.9f}")
        chain.append(f"setpts=PTS+{start_s:.6f}/TB[{local}src]")
        graph.append(",".join(chain))

        def position_expression(name: str, static: float, ratio: float) -> str:
            points = title.keyframes_for(name)
            if not title_animation_affects_property(title, name):
                if points:
                    return property_keyframe_expression(
                        points,
                        time_expression=f"t-{start_s:.6f}",
                        value_scale=ratio,
                    )
                return f"{static * ratio:.6f}"
            if points:
                base = property_keyframe_expression(
                    points,
                    time_expression=f"t-{start_s:.6f}",
                )
            else:
                base = f"{static:.9f}"
            effective = title_animation_property_expression(
                title,
                name,
                base,
                time_expression=f"t-{start_s:.6f}",
                fps_numerator=project.settings.fps_numerator,
                fps_denominator=project.settings.fps_denominator,
                frame_width=project.settings.width,
                frame_height=project.settings.height,
            )
            return f"({effective})*{ratio:.9f}"

        x_expression = position_expression("position_x", title.position_x, scale_x)
        y_expression = position_expression("position_y", title.position_y, scale_y)
        output = f"{local}mix"
        graph.append(
            overlay_filter(
                current_video,
                f"{local}src",
                output,
                x_expression,
                y_expression,
                repeat_last=True,
                enable_expression=(
                    f"gte(t,{start_s:.6f})*lt(t,{title.timeline_end_us / 1_000_000:.6f})"
                ),
            )
        )
        current_video = output
        count += 1
    return current_video, count


def canonical_fps_filter(fps: str) -> str:
    """Return Cuvio's deterministic CFR quantizer.

    ``fps`` defaults to nearest rounding and can synthesize or discard an edge
    frame when a trimmed ~30.05 fps phone clip is sampled on a 30 fps sequence.
    ``eof_action=pass`` looked attractive but FFmpeg can then pass a source EOF
    frame after the last canonical bucket, producing an exact duplicate at the
    end of a clip.  V32.5 uses down-rounded sampling with normal EOF rounding;
    callers additionally trim the quantized stream to the clip's half-open
    timeline duration.  Output sync is passthrough, so FFmpeg never repairs
    timing by cloning a previous RGBA frame downstream.

    V0.9.0 (banc de parité) : ``round=down`` plaçait chaque image d'un
    téléphone (~30,05 i/s, horodatée un peu avant la grille) dans la case
    précédente : à l'export, l'image montrée à T était celle de T + 1 image,
    la toute première image du clip était perdue, et l'aperçu (proxy calé au
    plus proche) ne montrait pas la même image. ``near`` prend l'image la plus
    proche, comme le proxy ; la coupe demi-ouverte des appelants garde les
    bords de clip exacts.
    """
    return f"fps=fps={fps}:start_time=0:round=near:eof_action=round"


@dataclass(frozen=True, slots=True)
class ClipVisualPlan:
    before_lut_filters: tuple[str, ...]
    after_lut_filters: tuple[str, ...]
    lut_path: str = ""
    lut_intensity: float = 1.0

    @property
    def source_filters(self) -> tuple[str, ...]:
        """Compatibility view for linear plans without a LUT branch."""
        return (*self.before_lut_filters, *self.after_lut_filters)


def clip_visual_plan(
    clip: TimelineClip,
    media: MediaAsset,
    *,
    time_expression: str = "t",
) -> ClipVisualPlan:
    before: list[str] = list(hdr_to_sdr_filters(media))
    crop = crop_filter(clip)
    if crop:
        before.append(crop)
    before.extend(flip_filters(clip))
    lut_path = ""
    lut_intensity = 0.0
    if (
        clip.color_correction_enabled
        and clip.lut_enabled
        and clip.lut_path
        and Path(clip.lut_path).is_file()
    ):
        lut_path = str(Path(clip.lut_path).resolve())
        lut_intensity = max(0.0, min(1.0, clip.lut_intensity_percent / 100.0))
    after = color_filters(clip, time_expression=time_expression)
    return ClipVisualPlan(
        tuple(before),
        tuple(after),
        lut_path,
        lut_intensity,
    )


def apply_clip_visual_plan(
    graph: list[str],
    chain: list[str],
    clip: TimelineClip,
    media: MediaAsset,
    *,
    namespace: str,
    time_expression: str = "t",
) -> list[str]:
    """Append shared clip effects, branching only for partial LUT intensity."""
    plan = clip_visual_plan(clip, media, time_expression=time_expression)
    chain.extend(plan.before_lut_filters)
    if plan.lut_path and plan.lut_intensity > 0.0:
        lut_filter = (
            "lut3d=file='"
            + _escape_filter_path(plan.lut_path)
            + "':interp=tetrahedral"
        )
        if plan.lut_intensity >= 0.999999:
            chain.append(lut_filter)
        else:
            original = f"{namespace}_lut_original"
            source = f"{namespace}_lut_source"
            styled = f"{namespace}_lut_styled"
            graph.append(
                ",".join(chain) + f",split=2[{original}][{source}]"
            )
            graph.append(f"[{source}]{lut_filter}[{styled}]")
            chain = [
                f"[{styled}][{original}]blend=all_mode=normal:"
                f"all_opacity={plan.lut_intensity:.6f}"
            ]
    chain.extend(plan.after_lut_filters)
    return chain


def _escape_filter_path(value: str) -> str:
    normalized = str(value).replace("\\", "/")
    return normalized.replace(":", "\\:").replace("'", "\\'\\''")


def overlay_filter(
    base: str,
    overlay: str,
    output: str,
    x_expression: str,
    y_expression: str,
    *,
    repeat_last: bool = False,
    enable_expression: str = "",
) -> str:
    eof = "repeat:repeatlast=1" if repeat_last else "pass:repeatlast=0"
    enabled = f":enable='{enable_expression}'" if enable_expression else ""
    # A constant position does not need to be re-parsed and re-evaluated on
    # every frame.  ``main_w``/``overlay_w`` are known at init time.
    evaluation = (
        "frame"
        if _TIME_DEPENDENT_EXPRESSION.search(f"{x_expression} {y_expression}")
        else "init"
    )
    return (
        f"[{base}][{overlay}]overlay="
        f"x='(main_w-overlay_w)/2+({x_expression})':"
        f"y='(main_h-overlay_h)/2+({y_expression})':"
        f"eval={evaluation}:eof_action={eof}:shortest=0{enabled}[{output}]"
    )


# Variables of FFmpeg's overlay expression evaluator that change per frame.
_TIME_DEPENDENT_EXPRESSION = re.compile(r"(?<![A-Za-z0-9_])(t|n|pos|x|y|random)(?![A-Za-z0-9_])")
_OVERLAY_WITHOUT_FORMAT = re.compile(r"\]overlay(=(?![^\[;]*\bformat=)|(?=\[))")


def rgb_overlay_graph(script: str) -> str:
    """Blend every overlay of a graph in packed RGB instead of YUV 4:2:0.

    FFmpeg's ``overlay`` defaults to ``format=yuv420``.  The live preview
    produces RGB(A) layers and RGBA output, so each overlay converted both
    inputs to YUV 4:2:0 and back on every frame: ~4x slower on a 1080p still
    image, and it also blurred title/alpha edges through chroma subsampling.
    """

    def replace(match: re.Match[str]) -> str:
        return "]overlay=format=rgb:" if match.group(1) == "=" else "]overlay=format=rgb"

    return _OVERLAY_WITHOUT_FORMAT.sub(replace, script)


def visual_plan_is_static(clip: TimelineClip, media: MediaAsset) -> bool:
    """True when colour/LUT/crop/flip filters never depend on time."""
    marker = "__cutdeck_time__"
    plan = clip_visual_plan(clip, media, time_expression=marker)
    # V0.10.0 : grain, tremblement ou intensité animée changent à chaque image.
    from cuvio.engines.clip_effect_filters import effects_are_time_dependent

    if effects_are_time_dependent(clip):
        return False
    return not any(
        marker in item
        for item in (*plan.before_lut_filters, *plan.after_lut_filters)
    )


def static_frame_chain(
    source_label: str,
    media: MediaAsset,
    *,
    duration_us: int,
    fps: str,
    start_seconds: str = "0",
    working_size: tuple[int, int] | None = None,
) -> list[str]:
    """Decode one frame, shrink it once, then repeat it for the clip duration.

    The working-size hook is important for large still images: an 8K PNG used
    at 100 % in a 1080p project does not need an 8K RGBA frame kept alive by
    FFmpeg's ``loop`` filter.  Preview and export compute the exact same safe
    working size from the output resolution, crop and maximum animated scale.
    Transparency is preserved because the one decoded frame stays RGBA.
    """
    frames_per_second = _fps_value(fps)
    frame_count = max(1, round(duration_us * frames_per_second / 1_000_000))
    chain = [f"[{source_label}]trim=start={start_seconds}", "setpts=PTS-STARTPTS"]
    chain.extend(["trim=end_frame=1", "setpts=PTS-STARTPTS", "format=rgba"])
    protected = working_size or _protected_image_size(media.width, media.height)
    protected = _protected_image_size(*protected)
    if protected != (media.width, media.height):
        chain.append(f"scale={protected[0]}:{protected[1]}:flags=lanczos")
    chain.extend(
        [
            f"loop=loop={max(0, frame_count - 1)}:size=1:start=0",
            # V0.9.0 : une image PNG arrive en base de temps 1/25 ; N/(fps*TB)
            # était arrondi au 1/25 s (images doublées, animations décalées
            # jusqu'à une image à 30 i/s). Base de temps = durée d'une image :
            # chaque horodatage tombe juste.
            f"settb=expr=1/({fps})",
            f"setpts=N/(({fps})*TB)",
            f"trim=duration={duration_us / 1_000_000:.6f}",
        ]
    )
    return chain


def still_working_size(
    media: MediaAsset,
    clip: TimelineClip,
    output_width: int,
    output_height: int,
) -> tuple[int, int]:
    """Return a memory-safe still-image decode size without wasting zoom detail.

    At 100 % with no crop the longest decoded side only needs to match the
    output canvas.  Zoom/keyframes and crop increase the requested source
    detail proportionally, while the global 8192 px safety cap remains in
    force.  The function never upscales the source image.
    """
    source_width = max(1, int(media.width))
    source_height = max(1, int(media.height))
    source_longest = max(source_width, source_height)
    output_longest = max(
        MIN_STILL_WORKING_DIMENSION,
        int(output_width),
        int(output_height),
    )

    scale_values = [max(1.0, float(clip.scale_percent))]
    scale_values.extend(
        max(1.0, float(point.value))
        for point in clip.keyframes_for("scale_percent")
    )
    max_scale = min(4.0, max(scale_values) / 100.0)

    horizontal_keep = max(0.01, 1.0 - (
        float(clip.crop_left_percent) + float(clip.crop_right_percent)
    ) / 100.0)
    vertical_keep = max(0.01, 1.0 - (
        float(clip.crop_top_percent) + float(clip.crop_bottom_percent)
    ) / 100.0)
    crop_detail_factor = min(10.0, 1.0 / min(horizontal_keep, vertical_keep))

    requested_longest = round(output_longest * max_scale * crop_detail_factor)
    target_longest = max(
        MIN_STILL_WORKING_DIMENSION,
        min(MAX_STILL_RENDER_DIMENSION, source_longest, requested_longest),
    )
    if target_longest >= source_longest:
        return source_width, source_height
    ratio = target_longest / source_longest
    width = max(2, round(source_width * ratio / 2) * 2)
    height = max(2, round(source_height * ratio / 2) * 2)
    return width, height


def protected_image_size(width: int, height: int) -> tuple[int, int]:
    width = max(1, int(width))
    height = max(1, int(height))
    longest = max(width, height)
    if longest <= MAX_STILL_RENDER_DIMENSION:
        return width, height
    ratio = MAX_STILL_RENDER_DIMENSION / longest
    target_width = max(2, round(width * ratio / 2) * 2)
    target_height = max(2, round(height * ratio / 2) * 2)
    return target_width, target_height


_protected_image_size = protected_image_size


def _fps_value(fps: str) -> float:
    numerator, separator, denominator = fps.partition("/")
    try:
        return float(numerator) / float(denominator if separator else 1)
    except (ValueError, ZeroDivisionError):
        return 25.0


def hdr_to_sdr_filters(media: MediaAsset) -> tuple[str, ...]:
    """Normalize explicitly tagged PQ/HLG media into Cuvio's SDR space."""
    if media.color_transfer not in {"smpte2084", "arib-std-b67"}:
        return ()
    primaries = (
        media.color_primaries
        if media.color_primaries in {"bt2020", "bt709"}
        else "bt2020"
    )
    matrix = (
        media.color_space
        if media.color_space in {"bt2020nc", "bt709"}
        else "bt2020nc"
    )
    color_range = "full" if media.color_range == "pc" else "limited"
    return (
        "setparams="
        f"color_primaries={primaries}:color_trc={media.color_transfer}:"
        f"colorspace={matrix}:range={color_range}",
        "zscale=transfer=linear:npl=100",
        "format=gbrpf32le",
        "zscale=primaries=bt709",
        "tonemap=tonemap=hable:desat=0",
        "zscale=transfer=bt709:matrix=bt709:range=limited",
        "format=yuv420p",
    )
