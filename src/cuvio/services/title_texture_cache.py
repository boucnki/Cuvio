from __future__ import annotations

import ctypes
from copy import deepcopy
import hashlib
import json
import os
import struct
import sys
import tempfile
import threading
import zlib
from dataclasses import dataclass
from math import ceil, cos, exp, pi, radians, sin, sqrt
from pathlib import Path
from typing import Protocol

from cuvio.core.models import ProjectSettings, TitleClip
from cuvio.core.text_segmentation import split_graphemes, word_grapheme_spans
from cuvio.engines.title_animation_runtime import maximum_animation_scale_factor
from cuvio.services.bundled_fonts import (
    BUNDLED_FONT_BUNDLE_ID,
    bundled_font_directory,
    is_bundled_font,
    qt_font_family,
)


CDTR_ABI_VERSION = 1
CDTR_OK = 0
CDTR_CONTEXT_PREFER_WARP = 1
CDTR_CONTEXT_REQUIRE_CUSTOM_FONTS = 1 << 2
CDTR_CAP_VISUALS_V3 = 1 << 4
CDTR_CAP_BUNDLED_FONTS = 1 << 5


class TitleTextureError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class RenderedTitleTexture:
    width: int
    height: int
    bgra_premultiplied: bytes
    backend: str
    raster_scale: float = 1.0
    frame_width: int = 0
    frame_height: int = 0
    frame_count: int = 1
    atlas_columns: int = 1


@dataclass(frozen=True, slots=True)
class TitleTextureDescriptor:
    key: str
    path: Path
    width: int
    height: int
    backend: str
    raster_scale: float = 1.0
    frame_count: int = 1
    atlas_columns: int = 1


class TitleTextureRenderer(Protocol):
    @property
    def identity(self) -> str: ...

    def render(self, title: TitleClip, settings: ProjectSettings) -> RenderedTitleTexture: ...


MAX_TITLE_TEXTURE_DIMENSION = 4096
MAX_TITLE_TEXTURE_PIXELS = 8_000_000
MAX_TITLE_RASTER_SCALE = 4.0
MAX_TITLE_LAYOUT_HEIGHT = 16_384
# The complete atlas is decoded by both QImage and FFmpeg. Keep its raw BGRA
# footprint below roughly 48 MiB so a long Typewriter title cannot recreate
# the memory spikes previously seen with heavyweight video transitions.
MAX_TITLE_ATLAS_DIMENSION = 8_192
MAX_TITLE_ATLAS_PIXELS = 12_000_000
MAX_TITLE_ATLAS_FRAMES = 48


def _display_text(title: TitleClip) -> str:
    if title.style.text_case == "uppercase":
        return title.text.upper()
    if title.style.text_case == "lowercase":
        return title.text.lower()
    return title.text


def _uses_v04760_visuals(title: TitleClip) -> bool:
    style = title.style
    return any((
        abs(style.letter_spacing_px) > 0.0001,
        style.text_case != "normal",
        style.fill_gradient_enabled,
        style.secondary_outline_rgba[3] > 0.0
        and style.secondary_outline_width_px > 0.0,
        style.extrusion_rgba[3] > 0.0 and style.extrusion_depth_px > 0.0,
        style.glow_rgba[3] > 0.0 and style.glow_radius_px > 0.0,
        style.decoration_line_enabled,
    ))


def _maximum_title_scale(title: TitleClip) -> float:
    def maximum(name: str, static: float) -> float:
        points = title.keyframes_for(name)
        return max(float(point.value) for point in points) if points else float(static)

    uniform = maximum("scale_percent", title.scale_percent)
    axis = max(
        maximum("scale_x_percent", title.scale_x_percent),
        maximum("scale_y_percent", title.scale_y_percent),
    )
    return max(
        0.01,
        uniform * axis / 10_000.0 * maximum_animation_scale_factor(title),
    )


def _title_raster_scale(title: TitleClip, settings: ProjectSettings) -> float:
    """Choose a bounded supersampling factor for enlarged text."""
    target = min(MAX_TITLE_RASTER_SCALE, max(1.0, _maximum_title_scale(title)))
    base_width = max(1.0, settings.width * title.style.maximum_width_percent / 100.0)
    approximate_lines = max(1, title.text.count("\n") + 1)
    base_height = max(
        title.style.font_size_px * 1.5,
        title.style.font_size_px
        * title.style.line_spacing_multiplier
        * approximate_lines
        * 1.35,
    )
    dimension_limit = min(
        MAX_TITLE_TEXTURE_DIMENSION / base_width,
        MAX_TITLE_TEXTURE_DIMENSION / base_height,
    )
    pixel_limit = sqrt(MAX_TITLE_TEXTURE_PIXELS / max(1.0, base_width * base_height))
    return max(1.0, min(target, dimension_limit, pixel_limit))


def _maximum_layout_height(
    title: TitleClip, settings: ProjectSettings, raster_scale: float
) -> int:
    font_size = max(4.0, title.style.font_size_px * raster_scale)
    maximum_width = max(
        1.0,
        settings.width
        * title.style.maximum_width_percent
        / 100.0
        * raster_scale,
    )
    characters_per_line = max(1, int(maximum_width / max(1.0, font_size * 0.55)))
    explicit_lines = title.text.splitlines() or [" "]
    estimated_lines = sum(
        max(1, ceil(len(line) / characters_per_line)) for line in explicit_lines
    )
    estimated = (
        font_size
        * title.style.line_spacing_multiplier
        * (estimated_lines + 1)
        * 1.35
    )
    return min(
        MAX_TITLE_LAYOUT_HEIGHT,
        max(1, ceil(settings.height * raster_scale), ceil(estimated)),
    )


class _Color(ctypes.Structure):
    _fields_ = [("red", ctypes.c_float), ("green", ctypes.c_float),
                ("blue", ctypes.c_float), ("alpha", ctypes.c_float)]


class _Style(ctypes.Structure):
    _fields_ = [
        ("struct_size", ctypes.c_uint32),
        ("font_family_utf8", ctypes.c_char_p),
        ("font_size_px", ctypes.c_float),
        ("font_weight", ctypes.c_uint16),
        ("italic", ctypes.c_uint8),
        ("alignment", ctypes.c_uint8),
        ("opacity", ctypes.c_float),
        ("fill", _Color),
        ("outline", _Color),
        ("outline_width_px", ctypes.c_float),
        ("shadow", _Color),
        ("shadow_offset_x_px", ctypes.c_float),
        ("shadow_offset_y_px", ctypes.c_float),
        ("shadow_blur_px", ctypes.c_float),
        ("background", _Color),
        ("background_padding_x_px", ctypes.c_float),
        ("background_padding_y_px", ctypes.c_float),
        ("background_radius_px", ctypes.c_float),
        ("line_spacing_multiplier", ctypes.c_float),
        ("letter_spacing_px", ctypes.c_float),
        ("gradient_enabled", ctypes.c_uint8),
        ("decoration_line_enabled", ctypes.c_uint8),
        ("decoration_line_position", ctypes.c_uint8),
        ("reserved_visual_flags", ctypes.c_uint8),
        ("gradient_fill", _Color),
        ("gradient_angle_degrees", ctypes.c_float),
        ("secondary_outline", _Color),
        ("secondary_outline_width_px", ctypes.c_float),
        ("extrusion", _Color),
        ("extrusion_depth_px", ctypes.c_float),
        ("extrusion_angle_degrees", ctypes.c_float),
        ("glow", _Color),
        ("glow_radius_px", ctypes.c_float),
        ("decoration_line", _Color),
        ("decoration_line_width_px", ctypes.c_float),
        ("decoration_line_length_percent", ctypes.c_float),
        ("decoration_line_offset_px", ctypes.c_float),
    ]


class _LayoutRequest(ctypes.Structure):
    _fields_ = [
        ("struct_size", ctypes.c_uint32),
        ("text_utf8", ctypes.c_char_p),
        ("style", ctypes.POINTER(_Style)),
        ("maximum_width_px", ctypes.c_float),
        ("maximum_height_px", ctypes.c_float),
        ("dpi_scale", ctypes.c_float),
    ]


class _Metrics(ctypes.Structure):
    _fields_ = [
        ("struct_size", ctypes.c_uint32),
        ("layout_width_px", ctypes.c_float),
        ("layout_height_px", ctypes.c_float),
        ("ink_left_px", ctypes.c_float),
        ("ink_top_px", ctypes.c_float),
        ("ink_width_px", ctypes.c_float),
        ("ink_height_px", ctypes.c_float),
        ("first_baseline_px", ctypes.c_float),
        ("line_count", ctypes.c_uint32),
    ]


class _Surface(ctypes.Structure):
    _fields_ = [
        ("struct_size", ctypes.c_uint32),
        ("pixels", ctypes.POINTER(ctypes.c_uint8)),
        ("width_px", ctypes.c_uint32),
        ("height_px", ctypes.c_uint32),
        ("stride_bytes", ctypes.c_uint32),
        ("buffer_size_bytes", ctypes.c_uint64),
    ]


class _ContextOptions(ctypes.Structure):
    _fields_ = [
        ("struct_size", ctypes.c_uint32),
        ("requested_abi_version", ctypes.c_uint32),
        ("flags", ctypes.c_uint32),
        ("reserved", ctypes.c_uint32),
        ("font_directory_utf8", ctypes.c_char_p),
    ]


class _Capabilities(ctypes.Structure):
    _fields_ = [
        ("struct_size", ctypes.c_uint32),
        ("abi_version", ctypes.c_uint32),
        ("flags", ctypes.c_uint32),
        ("reserved", ctypes.c_uint32),
    ]


class NativeTitleTextureRenderer:
    """Thin ABI-1 adapter. A context is kept inside one render call only.

    Direct2D contexts are thread-affine. Creating and destroying the context
    around a cache miss makes this adapter safe when preview/export warm their
    caches from different worker threads.
    """

    def __init__(self, library_path: str | Path | None = None) -> None:
        candidate = Path(library_path) if library_path else _native_library_path()
        if candidate is None or not candidate.is_file():
            raise TitleTextureError("La DLL native de titres est introuvable.")
        try:
            self._library = ctypes.CDLL(str(candidate))
        except OSError as exc:
            raise TitleTextureError(f"Impossible de charger le moteur de titres : {exc}") from exc
        self._configure_abi()
        if int(self._library.cdtr_get_abi_version()) != CDTR_ABI_VERSION:
            raise TitleTextureError("La DLL de titres utilise une ABI incompatible.")
        build = self._library.cdtr_get_build_id()
        native_identity = (build or b"unknown").decode("utf-8", "replace")
        self._identity = f"{native_identity}-fonts-{BUNDLED_FONT_BUNDLE_ID}"
        capabilities = _Capabilities()
        capabilities.struct_size = ctypes.sizeof(_Capabilities)
        result = int(self._library.cdtr_get_capabilities(ctypes.byref(capabilities)))
        self._supports_visuals_v3 = (
            result == CDTR_OK
            and bool(capabilities.flags & CDTR_CAP_VISUALS_V3)
        )
        self._supports_bundled_fonts = (
            result == CDTR_OK
            and bool(capabilities.flags & CDTR_CAP_BUNDLED_FONTS)
        )

    @property
    def identity(self) -> str:
        return self._identity

    @property
    def supports_visuals_v3(self) -> bool:
        return self._supports_visuals_v3

    @property
    def supports_bundled_fonts(self) -> bool:
        return self._supports_bundled_fonts

    def _configure_abi(self) -> None:
        lib = self._library
        lib.cdtr_get_abi_version.argtypes = []
        lib.cdtr_get_abi_version.restype = ctypes.c_uint32
        lib.cdtr_get_build_id.argtypes = []
        lib.cdtr_get_build_id.restype = ctypes.c_char_p
        lib.cdtr_get_capabilities.argtypes = [ctypes.POINTER(_Capabilities)]
        lib.cdtr_get_capabilities.restype = ctypes.c_int
        lib.cdtr_create_context.argtypes = [ctypes.POINTER(_ContextOptions), ctypes.POINTER(ctypes.c_void_p)]
        lib.cdtr_create_context.restype = ctypes.c_int
        lib.cdtr_destroy_context.argtypes = [ctypes.c_void_p]
        lib.cdtr_destroy_context.restype = None
        lib.cdtr_context_get_backend.argtypes = [ctypes.c_void_p]
        lib.cdtr_context_get_backend.restype = ctypes.c_int
        lib.cdtr_measure_utf8.argtypes = [ctypes.c_void_p, ctypes.POINTER(_LayoutRequest), ctypes.POINTER(_Metrics)]
        lib.cdtr_measure_utf8.restype = ctypes.c_int
        lib.cdtr_render_bgra8.argtypes = [ctypes.c_void_p, ctypes.POINTER(_LayoutRequest), ctypes.POINTER(_Surface)]
        lib.cdtr_render_bgra8.restype = ctypes.c_int

    def render(self, title: TitleClip, settings: ProjectSettings) -> RenderedTitleTexture:
        bundled = is_bundled_font(title.style.font_family)
        font_directory = (
            str(bundled_font_directory()).encode("utf-8") if bundled else None
        )
        flags = CDTR_CONTEXT_PREFER_WARP
        if bundled:
            flags |= CDTR_CONTEXT_REQUIRE_CUSTOM_FONTS
        options = _ContextOptions(
            ctypes.sizeof(_ContextOptions),
            CDTR_ABI_VERSION,
            flags,
            0,
            font_directory,
        )
        context = ctypes.c_void_p()
        result = int(self._library.cdtr_create_context(ctypes.byref(options), ctypes.byref(context)))
        if result != CDTR_OK or not context.value:
            raise TitleTextureError(f"Création du contexte de titres impossible ({result}).")
        try:
            raster_scale = _title_raster_scale(title, settings)
            text = _display_text(title).encode("utf-8")
            family = title.style.font_family.encode("utf-8")
            fill = title.style.fill_rgba
            alignment = {"left": 0, "center": 1, "right": 2}[title.style.alignment]
            style = _Style(
                ctypes.sizeof(_Style), family, title.style.font_size_px * raster_scale,
                title.style.font_weight, int(title.style.italic), alignment, 1.0,
                _Color(*fill), _Color(*title.style.outline_rgba),
                title.style.outline_width_px * raster_scale,
                _Color(*title.style.shadow_rgba),
                title.style.shadow_offset_x_px * raster_scale,
                title.style.shadow_offset_y_px * raster_scale,
                title.style.shadow_blur_px * raster_scale,
                _Color(*title.style.background_rgba),
                title.style.background_padding_x_px * raster_scale,
                title.style.background_padding_y_px * raster_scale,
                title.style.background_radius_px * raster_scale,
                title.style.line_spacing_multiplier,
                title.style.letter_spacing_px * raster_scale,
                int(title.style.fill_gradient_enabled),
                int(title.style.decoration_line_enabled),
                {"top": 0, "bottom": 1, "left": 2, "right": 3}[
                    title.style.decoration_line_position
                ],
                0,
                _Color(*title.style.fill_gradient_rgba),
                title.style.fill_gradient_angle_degrees,
                _Color(*title.style.secondary_outline_rgba),
                title.style.secondary_outline_width_px * raster_scale,
                _Color(*title.style.extrusion_rgba),
                title.style.extrusion_depth_px * raster_scale,
                title.style.extrusion_angle_degrees,
                _Color(*title.style.glow_rgba),
                title.style.glow_radius_px * raster_scale,
                _Color(*title.style.decoration_line_rgba),
                title.style.decoration_line_width_px * raster_scale,
                title.style.decoration_line_length_percent,
                title.style.decoration_line_offset_px * raster_scale,
            )
            maximum_width = max(
                1,
                round(
                    settings.width
                    * title.style.maximum_width_percent
                    / 100.0
                    * raster_scale
                ),
            )
            request = _LayoutRequest(
                ctypes.sizeof(_LayoutRequest), text, ctypes.pointer(style),
                float(maximum_width),
                float(_maximum_layout_height(title, settings, raster_scale)),
                1.0,
            )
            metrics = _Metrics()
            metrics.struct_size = ctypes.sizeof(_Metrics)
            result = int(self._library.cdtr_measure_utf8(context, ctypes.byref(request), ctypes.byref(metrics)))
            if result != CDTR_OK:
                raise TitleTextureError(f"Mesure du titre impossible ({result}).")
            # Keep the requested layout width: DirectWrite alignment is defined
            # inside that box and must not change between cache and compositor.
            left, top, right, bottom = _effect_margins(
                title,
                raster_scale,
                metrics=metrics,
                maximum_width=maximum_width,
            )
            width = min(32768, maximum_width + left + right)
            text_height = ceil(
                max(
                    metrics.layout_height_px,
                    metrics.ink_top_px + metrics.ink_height_px,
                    metrics.ink_height_px,
                    1.0,
                )
            )
            height = min(32768, max(1, text_height + top + bottom))
            stride = width * 4
            storage = (ctypes.c_uint8 * (stride * height))()
            surface = _Surface(
                ctypes.sizeof(_Surface), ctypes.cast(storage, ctypes.POINTER(ctypes.c_uint8)),
                width, height, stride, stride * height,
            )
            result = int(self._library.cdtr_render_bgra8(context, ctypes.byref(request), ctypes.byref(surface)))
            if result != CDTR_OK:
                raise TitleTextureError(f"Rendu du titre impossible ({result}).")
            backend = {1: "cpu", 2: "warp"}.get(
                int(self._library.cdtr_context_get_backend(context)), "unknown"
            )
            return RenderedTitleTexture(
                width, height, bytes(storage), backend, raster_scale
            )
        finally:
            self._library.cdtr_destroy_context(context)


class QtTitleTextureRenderer:
    """C++ Qt raster fallback preserving the shared native texture contract."""

    @property
    def identity(self) -> str:
        from PySide6.QtCore import qVersion
        return f"qt-raster-fallback-{qVersion()}-fonts-{BUNDLED_FONT_BUNDLE_ID}"

    def render(self, title: TitleClip, settings: ProjectSettings) -> RenderedTitleTexture:
        from PySide6.QtCore import QPointF, QRectF, Qt
        from PySide6.QtGui import (
            QBrush, QColor, QFont, QFontMetricsF, QImage, QLinearGradient,
            QPainter, QPen,
        )
        from PySide6.QtWidgets import QApplication
        if QApplication.instance() is None:
            raise TitleTextureError("Le rendu de titres nécessite l’application graphique.")
        raster_scale = _title_raster_scale(title, settings)
        layout_width = max(
            1,
            round(
                settings.width
                * title.style.maximum_width_percent
                / 100.0
                * raster_scale
            ),
        )
        font = QFont(qt_font_family(title.style.font_family))
        font.setPixelSize(max(4, round(title.style.font_size_px * raster_scale)))
        font.setWeight(QFont.Weight.Bold if title.style.font_weight >= 600 else QFont.Weight.Normal)
        font.setItalic(title.style.italic)
        font.setLetterSpacing(
            QFont.SpacingType.AbsoluteSpacing,
            title.style.letter_spacing_px * raster_scale,
        )
        display_text = _display_text(title)
        flags = int(Qt.TextFlag.TextWordWrap) | int({
            "left": Qt.AlignmentFlag.AlignLeft,
            "center": Qt.AlignmentFlag.AlignHCenter,
            "right": Qt.AlignmentFlag.AlignRight,
        }[title.style.alignment])
        metrics = QFontMetricsF(font)
        measured = metrics.boundingRect(
            QRectF(
                0,
                0,
                layout_width,
                _maximum_layout_height(title, settings, raster_scale),
            ),
            flags,
            display_text or " ",
        )
        left, top, right, bottom = _effect_margins(title, raster_scale)
        width = layout_width + left + right
        text_height = max(1, round(max(metrics.height(), measured.height()) + 4))
        height = text_height + top + bottom
        image = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        try:
            painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
            painter.setFont(font)
            text_rect = QRectF(left, top, layout_width, text_height)
            background = QColor.fromRgbF(*title.style.background_rgba)
            if background.alphaF() > 0.0:
                content_width = min(layout_width, max(1.0, measured.width()))
                if title.style.alignment == "center":
                    content_x = left + (layout_width - content_width) / 2.0
                elif title.style.alignment == "right":
                    content_x = left + layout_width - content_width
                else:
                    content_x = left
                rect = QRectF(
                    content_x - title.style.background_padding_x_px * raster_scale,
                    top - title.style.background_padding_y_px * raster_scale,
                    content_width
                    + title.style.background_padding_x_px * raster_scale * 2.0,
                    max(1.0, measured.height())
                    + title.style.background_padding_y_px * raster_scale * 2.0,
                )
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(background)
                painter.drawRoundedRect(
                    rect,
                    title.style.background_radius_px * raster_scale,
                    title.style.background_radius_px * raster_scale,
                )
            shadow = QColor.fromRgbF(*title.style.shadow_rgba)
            if shadow.alphaF() > 0.0:
                painter.setPen(shadow)
                blur = title.style.shadow_blur_px * raster_scale
                offsets = [(0.0, 0.0)] if blur <= 0.1 else [
                    (-blur * 0.45, 0.0), (blur * 0.45, 0.0),
                    (0.0, -blur * 0.45), (0.0, blur * 0.45), (0.0, 0.0),
                ]
                for dx, dy in offsets:
                    painter.drawText(
                        text_rect.translated(
                            title.style.shadow_offset_x_px * raster_scale + dx,
                            title.style.shadow_offset_y_px * raster_scale + dy,
                        ),
                        flags, display_text,
                    )
            extrusion = QColor.fromRgbF(*title.style.extrusion_rgba)
            extrusion_depth = title.style.extrusion_depth_px * raster_scale
            if extrusion.alphaF() > 0.0 and extrusion_depth > 0.0:
                painter.setPen(extrusion)
                angle = radians(title.style.extrusion_angle_degrees)
                samples = min(64, max(1, ceil(extrusion_depth)))
                for index in range(samples, 0, -1):
                    distance = extrusion_depth * index / samples
                    painter.drawText(
                        text_rect.translated(
                            cos(angle) * distance, sin(angle) * distance
                        ),
                        flags,
                        display_text,
                    )
            glow = QColor.fromRgbF(*title.style.glow_rgba)
            glow_radius = title.style.glow_radius_px * raster_scale
            if glow.alphaF() > 0.0 and glow_radius > 0.0:
                glow.setAlphaF(glow.alphaF() * 0.14)
                painter.setPen(glow)
                for ring in range(1, 4):
                    distance = glow_radius * ring / 3.0
                    for index in range(16):
                        angle = 2.0 * pi * index / 16.0
                        painter.drawText(
                            text_rect.translated(
                                cos(angle) * distance, sin(angle) * distance
                            ),
                            flags,
                            display_text,
                        )
            secondary = QColor.fromRgbF(*title.style.secondary_outline_rgba)
            secondary_width = title.style.secondary_outline_width_px * raster_scale
            if secondary.alphaF() > 0.0 and secondary_width > 0.0:
                painter.setPen(QPen(secondary, max(1.0, secondary_width)))
                for dx, dy in ((-secondary_width, 0), (secondary_width, 0),
                               (0, -secondary_width), (0, secondary_width),
                               (-secondary_width * .7, -secondary_width * .7),
                               (secondary_width * .7, -secondary_width * .7),
                               (-secondary_width * .7, secondary_width * .7),
                               (secondary_width * .7, secondary_width * .7)):
                    painter.drawText(text_rect.translated(dx, dy), flags, display_text)
            outline = QColor.fromRgbF(*title.style.outline_rgba)
            outline_width = title.style.outline_width_px * raster_scale
            if outline.alphaF() > 0.0 and outline_width > 0.0:
                painter.setPen(QPen(outline, max(1.0, outline_width)))
                for dx, dy in ((-outline_width, 0), (outline_width, 0),
                               (0, -outline_width), (0, outline_width),
                               (-outline_width * .7, -outline_width * .7),
                               (outline_width * .7, -outline_width * .7),
                               (-outline_width * .7, outline_width * .7),
                               (outline_width * .7, outline_width * .7)):
                    painter.drawText(text_rect.translated(dx, dy), flags, display_text)
            if title.style.decoration_line_enabled:
                content_width = min(layout_width, max(1.0, measured.width()))
                content_x = left
                if title.style.alignment == "center":
                    content_x += (layout_width - content_width) / 2.0
                elif title.style.alignment == "right":
                    content_x += layout_width - content_width
                thickness = title.style.decoration_line_width_px * raster_scale
                length = content_width * title.style.decoration_line_length_percent / 100.0
                offset = title.style.decoration_line_offset_px * raster_scale
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor.fromRgbF(*title.style.decoration_line_rgba))
                position = title.style.decoration_line_position
                if position in {"top", "bottom"}:
                    x = content_x + (content_width - length) / 2.0
                    y = (top - offset - thickness if position == "top" else
                         top + max(1.0, measured.height()) + offset)
                    line_rect = QRectF(x, y, length, thickness)
                else:
                    vertical_length = max(1.0, measured.height()) * min(
                        2.0, max(0.05, length / max(1.0, content_width))
                    )
                    x = (content_x - offset - thickness if position == "left" else
                         content_x + content_width + offset)
                    y = top + (max(1.0, measured.height()) - vertical_length) / 2.0
                    line_rect = QRectF(x, y, thickness, vertical_length)
                painter.drawRoundedRect(line_rect, thickness / 2.0, thickness / 2.0)
            if title.style.fill_gradient_enabled:
                angle = radians(title.style.fill_gradient_angle_degrees)
                center = text_rect.center()
                radius = max(text_rect.width(), text_rect.height()) / 2.0
                gradient = QLinearGradient(
                    QPointF(center.x() - cos(angle) * radius,
                            center.y() - sin(angle) * radius),
                    QPointF(center.x() + cos(angle) * radius,
                            center.y() + sin(angle) * radius),
                )
                gradient.setColorAt(0.0, QColor.fromRgbF(*title.style.fill_rgba))
                gradient.setColorAt(1.0, QColor.fromRgbF(*title.style.fill_gradient_rgba))
                painter.setPen(QPen(QBrush(gradient), 1.0))
            else:
                painter.setPen(QColor.fromRgbF(*title.style.fill_rgba))
            painter.drawText(text_rect, flags, display_text)
        finally:
            painter.end()
        storage = image.bits().tobytes()
        expected = width * height * 4
        if len(storage) < expected:
            raise TitleTextureError("Le rendu Qt a produit une surface incomplète.")
        return RenderedTitleTexture(
            width, height, storage[:expected], "qt-cpu", raster_scale
        )


def _effect_margins(
    title: TitleClip,
    raster_scale: float = 1.0,
    *,
    metrics: _Metrics | None = None,
    maximum_width: int | None = None,
) -> tuple[int, int, int, int]:
    """Reserve enough transparent pixels for every effect before compositing."""
    style = title.style
    outline = (
        style.outline_width_px * raster_scale
        if style.outline_rgba[3] > 0.0 else 0.0
    )
    secondary_outline = (
        style.secondary_outline_width_px * raster_scale
        if style.secondary_outline_rgba[3] > 0.0 else 0.0
    )
    glow = (
        style.glow_radius_px * raster_scale
        if style.glow_rgba[3] > 0.0 else 0.0
    )
    extrusion = (
        style.extrusion_depth_px * raster_scale
        if style.extrusion_rgba[3] > 0.0 else 0.0
    )
    decoration = (
        (abs(style.decoration_line_offset_px) + style.decoration_line_width_px)
        * raster_scale
        if style.decoration_line_enabled else 0.0
    )
    padding_x = (
        style.background_padding_x_px * raster_scale
        if style.background_rgba[3] > 0.0 else 0.0
    )
    padding_y = (
        style.background_padding_y_px * raster_scale
        if style.background_rgba[3] > 0.0 else 0.0
    )
    if style.shadow_rgba[3] > 0.0:
        shadow_left = (
            max(0.0, -style.shadow_offset_x_px) + style.shadow_blur_px
        ) * raster_scale
        shadow_right = (
            max(0.0, style.shadow_offset_x_px) + style.shadow_blur_px
        ) * raster_scale
        shadow_top = (
            max(0.0, -style.shadow_offset_y_px) + style.shadow_blur_px
        ) * raster_scale
        shadow_bottom = (
            max(0.0, style.shadow_offset_y_px) + style.shadow_blur_px
        ) * raster_scale
    else:
        shadow_left = shadow_right = shadow_top = shadow_bottom = 0.0
    glyph_horizontal = 0.0
    glyph_vertical = 0.0
    if metrics is not None and maximum_width is not None:
        glyph_horizontal = max(
            0.0,
            -float(metrics.ink_left_px),
            float(metrics.ink_left_px + metrics.ink_width_px) - maximum_width,
        )
        glyph_vertical = max(0.0, -float(metrics.ink_top_px))
    horizontal = ceil(
        max(
            outline,
            secondary_outline,
            glow,
            extrusion,
            decoration,
            padding_x,
            shadow_left,
            shadow_right,
            glyph_horizontal,
        )
    ) + 2
    vertical = ceil(
        max(
            outline, secondary_outline, glow, extrusion, decoration,
            padding_y, shadow_top, shadow_bottom, glyph_vertical,
        )
    ) + 2
    # Symmetric transparent margins keep the text anchor perfectly stable when
    # an asymmetric drop shadow is enabled or edited.
    return horizontal, vertical, horizontal, vertical


class ResilientTitleTextureRenderer:
    """Use native rendering first and fail over permanently after an error."""

    def __init__(
        self,
        primary: TitleTextureRenderer,
        fallback: TitleTextureRenderer,
    ) -> None:
        self._primary = primary
        self._fallback = fallback
        self._native_enabled = True
        self._lock = threading.Lock()
        self._identity = (
            f"resilient-{primary.identity}-{fallback.identity}-{SOFT_EFFECTS_VERSION}"
        )

    @property
    def identity(self) -> str:
        return self._identity

    def render(
        self, title: TitleClip, settings: ProjectSettings
    ) -> RenderedTitleTexture:
        soft = _soft_effects_request(title)
        if soft is None:
            return self._render_raw(title, settings)
        # Glow and blurred shadow: the renderer draws the text with these two
        # effects invisible (same canvas, same anchor), then a real Gaussian
        # blur builds them from the text silhouette.
        texture = self._render_raw(soft, settings)
        return _apply_soft_effects(texture, title)

    def _render_raw(
        self, title: TitleClip, settings: ProjectSettings
    ) -> RenderedTitleTexture:
        with self._lock:
            native_enabled = self._native_enabled
        if (
            native_enabled
            and _uses_v04760_visuals(title)
            and not bool(getattr(self._primary, "supports_visuals_v3", False))
        ):
            # A project may be opened with an older ABI-1 DLL. That DLL safely
            # ignores appended fields, but doing so would silently lose the new
            # look. Render only this texture through Qt until the updated DLL
            # is available; do not disable native rendering for legacy titles.
            return self._fallback.render(title, settings)
        if (
            native_enabled
            and is_bundled_font(title.style.font_family)
            and not bool(getattr(self._primary, "supports_bundled_fonts", False))
        ):
            return self._fallback.render(title, settings)
        if native_enabled:
            try:
                return self._primary.render(title, settings)
            except (TitleTextureError, OSError, RuntimeError):
                with self._lock:
                    self._native_enabled = False
        return self._fallback.render(title, settings)


# ---------------------------------------------------------------------------
# Soft effects (glow, blurred drop shadow)

SOFT_EFFECTS_VERSION = "softfx1"
# Alpha small enough to be invisible once quantised to 8 bits, but non-zero
# so every renderer still reserves the effect margins and keeps the anchor.
_INVISIBLE_ALPHA = 1.0 / 4096.0


def _soft_glow(title: TitleClip) -> bool:
    style = title.style
    return style.glow_rgba[3] > _INVISIBLE_ALPHA and style.glow_radius_px > 0.0


def _soft_shadow(title: TitleClip) -> bool:
    style = title.style
    return style.shadow_rgba[3] > _INVISIBLE_ALPHA and style.shadow_blur_px > 0.1


def _soft_effects_request(title: TitleClip) -> TitleClip | None:
    glow, shadow = _soft_glow(title), _soft_shadow(title)
    if not glow and not shadow:
        return None
    variant = TitleClip.from_dict(title.to_dict())
    variant._animation_preview_source_frames = getattr(
        title, "_animation_preview_source_frames", 0
    )
    if glow:
        r, g, b, _a = variant.style.glow_rgba
        variant.style.glow_rgba = (r, g, b, _INVISIBLE_ALPHA)
    if shadow:
        r, g, b, _a = variant.style.shadow_rgba
        variant.style.shadow_rgba = (r, g, b, _INVISIBLE_ALPHA)
    return variant


def _gaussian(alpha, sigma: float):
    import numpy as np

    if sigma <= 0.05:
        return alpha
    try:
        import cv2

        return cv2.GaussianBlur(alpha, (0, 0), sigmaX=float(sigma), sigmaY=float(sigma),
                                borderType=cv2.BORDER_CONSTANT)
    except Exception:  # noqa: BLE001 - OpenCV missing: three box passes
        radius = max(1, int(round(sigma * 0.9)))
        result = alpha
        for axis in (0, 1, 0, 1, 0, 1):
            padded = np.pad(result, [(radius, radius) if a == axis else (0, 0) for a in (0, 1)])
            cumulative = np.cumsum(padded, axis=axis, dtype=np.float64)
            cumulative = np.insert(cumulative, 0, 0.0, axis=axis)
            size = 2 * radius + 1
            if axis == 0:
                result = (cumulative[size:] - cumulative[:-size]) / size
            else:
                result = (cumulative[:, size:] - cumulative[:, :-size]) / size
            result = result.astype(np.float32)
        return result


def _apply_soft_effects(texture: RenderedTitleTexture, title: TitleClip) -> RenderedTitleTexture:
    """Composite a real Gaussian glow / drop shadow under the rendered text."""

    import numpy as np

    width, height = int(texture.width), int(texture.height)
    if width <= 0 or height <= 0:
        return texture
    pixels = np.frombuffer(texture.bgra_premultiplied, dtype=np.uint8)
    if pixels.size < width * height * 4:
        return texture
    base = pixels[: width * height * 4].reshape(height, width, 4).astype(np.float32) / 255.0
    silhouette = base[:, :, 3].copy()
    scale = max(1.0, float(texture.raster_scale))
    style = title.style
    under = np.zeros_like(base)

    def add_layer(alpha, rgba) -> None:
        # Premultiplied "over": the layer drawn later sits above the earlier.
        red, green, blue, opacity = (float(v) for v in rgba)
        layer_alpha = np.clip(alpha * opacity, 0.0, 1.0)
        layer = np.empty_like(base)
        layer[:, :, 0] = blue * layer_alpha
        layer[:, :, 1] = green * layer_alpha
        layer[:, :, 2] = red * layer_alpha
        layer[:, :, 3] = layer_alpha
        under[:] = layer + under * (1.0 - layer_alpha[:, :, None])

    if _soft_shadow(title):
        dx = style.shadow_offset_x_px * scale
        dy = style.shadow_offset_y_px * scale
        shifted = np.zeros_like(silhouette)
        ix, iy = int(round(dx)), int(round(dy))
        src_x0, dst_x0 = max(0, -ix), max(0, ix)
        src_y0, dst_y0 = max(0, -iy), max(0, iy)
        span_x = width - abs(ix)
        span_y = height - abs(iy)
        if span_x > 0 and span_y > 0:
            shifted[dst_y0:dst_y0 + span_y, dst_x0:dst_x0 + span_x] = (
                silhouette[src_y0:src_y0 + span_y, src_x0:src_x0 + span_x]
            )
        # « Douceur » is the visible spread: about two standard deviations.
        add_layer(_gaussian(shifted, style.shadow_blur_px * scale / 2.0), style.shadow_rgba)

    if _soft_glow(title):
        radius = style.glow_radius_px * scale
        halo = _gaussian(silhouette, radius / 2.5)
        # A halo is brightest near the letters; boost so that 100 % colour
        # opacity really reads as a glow and not as a faint smudge.
        add_layer(np.clip(halo * 2.2, 0.0, 1.0), style.glow_rgba)

    result = base + under * (1.0 - base[:, :, 3:4])
    data = np.clip(np.rint(result * 255.0), 0, 255).astype(np.uint8).tobytes()
    return RenderedTitleTexture(
        width,
        height,
        data,
        f"{texture.backend}+{SOFT_EFFECTS_VERSION}",
        texture.raster_scale,
        texture.frame_width,
        texture.frame_height,
        texture.frame_count,
        texture.atlas_columns,
    )


class SoftEffectsTitleRenderer:
    """Adds the Gaussian glow / shadow to a renderer used on its own."""

    def __init__(self, inner: TitleTextureRenderer) -> None:
        self._inner = inner

    @property
    def identity(self) -> str:
        return f"{self._inner.identity}-{SOFT_EFFECTS_VERSION}"

    def render(self, title: TitleClip, settings: ProjectSettings) -> RenderedTitleTexture:
        soft = _soft_effects_request(title)
        if soft is None:
            return self._inner.render(title, settings)
        return _apply_soft_effects(self._inner.render(soft, settings), title)


def _texture_animation_effect(title: TitleClip) -> str:
    slot = title.animation.slot("entry")
    if slot is None or not slot.enabled:
        return ""
    return slot.effect_id if slot.effect_id in {"typewriter", "word_bounce", "letter_fade"} else ""


def _atlas_capacity(width: int, height: int) -> int:
    columns = max(1, MAX_TITLE_ATLAS_DIMENSION // max(1, width))
    rows = max(1, MAX_TITLE_ATLAS_DIMENSION // max(1, height))
    by_pixels = max(1, MAX_TITLE_ATLAS_PIXELS // max(1, width * height))
    return max(1, min(MAX_TITLE_ATLAS_FRAMES, columns * rows, by_pixels))


def _png_dimensions(path: Path) -> tuple[int, int] | None:
    """Read the PNG IHDR dimensions without decoding the complete atlas."""

    try:
        with path.open("rb") as stream:
            header = stream.read(24)
    except OSError:
        return None
    if (
        len(header) != 24
        or header[:8] != b"\x89PNG\r\n\x1a\n"
        or header[12:16] != b"IHDR"
    ):
        return None
    width, height = struct.unpack(">II", header[16:24])
    return (width, height) if width > 0 and height > 0 else None


def _transparent_frame(reference: RenderedTitleTexture) -> RenderedTitleTexture:
    return RenderedTitleTexture(
        reference.width,
        reference.height,
        bytes(reference.width * reference.height * 4),
        reference.backend,
        reference.raster_scale,
    )


def _pack_atlas(frames: list[RenderedTitleTexture]) -> RenderedTitleTexture:
    if not frames:
        raise TitleTextureError("Un atlas de titre ne peut pas être vide.")
    for frame in frames:
        expected = frame.width * frame.height * 4
        if (
            frame.width < 1
            or frame.height < 1
            or len(frame.bgra_premultiplied) != expected
        ):
            raise TitleTextureError(
                "Une image de l’atlas de titre est incomplète ou invalide."
            )
        if abs(frame.raster_scale - frames[-1].raster_scale) > 0.000001:
            raise TitleTextureError(
                "Les images d’un atlas de titre utilisent des échelles incompatibles."
            )
    cell_width = max(frame.width for frame in frames)
    cell_height = max(frame.height for frame in frames)
    maximum_columns = max(1, MAX_TITLE_ATLAS_DIMENSION // cell_width)
    columns = min(len(frames), maximum_columns)
    rows = ceil(len(frames) / columns)
    atlas_width = cell_width * columns
    atlas_height = cell_height * rows
    if (
        atlas_width > MAX_TITLE_ATLAS_DIMENSION
        or atlas_height > MAX_TITLE_ATLAS_DIMENSION
        or atlas_width * atlas_height > MAX_TITLE_ATLAS_PIXELS
    ):
        raise TitleTextureError("Le titre est trop grand pour son atlas animé.")
    storage = bytearray(atlas_width * atlas_height * 4)
    for index, frame in enumerate(frames):
        cell_x = (index % columns) * cell_width
        cell_y = (index // columns) * cell_height
        source_stride = frame.width * 4
        target_stride = atlas_width * 4
        for row in range(frame.height):
            source_start = row * source_stride
            target_start = (cell_y + row) * target_stride + cell_x * 4
            storage[target_start:target_start + source_stride] = (
                frame.bgra_premultiplied[source_start:source_start + source_stride]
            )
    reference = frames[-1]
    return RenderedTitleTexture(
        atlas_width,
        atlas_height,
        bytes(storage),
        reference.backend,
        reference.raster_scale,
        cell_width,
        cell_height,
        len(frames),
        columns,
    )


def _render_typewriter_atlas(
    renderer: TitleTextureRenderer,
    title: TitleClip,
    settings: ProjectSettings,
) -> RenderedTitleTexture:
    full = renderer.render(title, settings)
    clusters = split_graphemes(title.text)
    capacity = _atlas_capacity(full.width, full.height)
    if not clusters or capacity <= 1:
        return full
    step_count = min(len(clusters), capacity - 1)
    prefix_lengths = sorted({
        max(1, ceil(len(clusters) * step / step_count))
        for step in range(1, step_count + 1)
    })
    frames = [_transparent_frame(full)]
    for length in prefix_lengths:
        if length >= len(clusters):
            frames.append(full)
            continue
        variant = deepcopy(title)
        variant.text = "".join(clusters[:length])
        frames.append(renderer.render(variant, settings))
    return _pack_atlas(frames)


def _alpha_bounds(texture: RenderedTitleTexture) -> tuple[int, int, int, int]:
    width, height = texture.width, texture.height
    left, top, right, bottom = width, height, -1, -1
    pixels = texture.bgra_premultiplied
    for y in range(height):
        row = y * width * 4
        for x in range(width):
            if pixels[row + x * 4 + 3]:
                left = min(left, x)
                top = min(top, y)
                right = max(right, x)
                bottom = max(bottom, y)
    if right < left or bottom < top:
        return 0, 0, width, height
    return left, top, right + 1, bottom + 1


def _texture_array(texture: RenderedTitleTexture):
    import numpy as np  # type: ignore

    return np.frombuffer(texture.bgra_premultiplied, dtype=np.uint8).reshape(
        texture.height, texture.width, 4
    )


def _from_array(array, reference: RenderedTitleTexture) -> RenderedTitleTexture:
    return RenderedTitleTexture(
        reference.width,
        reference.height,
        array.astype("uint8").tobytes(),
        reference.backend,
        reference.raster_scale,
    )


def _array_alpha_bounds(array) -> tuple[int, int]:
    import numpy as np  # type: ignore

    columns = np.nonzero(array[:, :, 3].max(axis=0))[0]
    if columns.size == 0:
        return 0, array.shape[1]
    return int(columns[0]), int(columns[-1]) + 1


def _grapheme_cuts(
    renderer: TitleTextureRenderer,
    title: TitleClip,
    settings: ProjectSettings,
    full: RenderedTitleTexture,
    clusters: list[str],
    ends: list[int] | None = None,
) -> list[int]:
    """V0.12.4 : x (dans l'image complète) où finit chaque graphème demandé.

    Mesuré sur le vrai rendu : on rend le début du texte jusqu'à ce graphème
    et on lit où s'arrête l'encre. Avant (Word Bounce), les mots étaient
    découpés en parts égales par nombre de lettres : un « r » ou un « m »
    larges étaient coupés en deux.
    """

    left_full, right_full = _array_alpha_bounds(_texture_array(full))
    wanted = list(range(1, len(clusters) + 1)) if ends is None else list(ends)
    cuts: list[int] = []
    previous = left_full
    for length in wanted:
        if length >= len(clusters):
            cuts.append(full.width)
            continue
        prefix = "".join(clusters[:length]).rstrip()
        if not prefix:
            cuts.append(previous)
            continue
        variant = deepcopy(title)
        variant.text = prefix
        try:
            rendered = renderer.render(variant, settings)
            left, right = _array_alpha_bounds(_texture_array(rendered))
            x = left_full + (right - left)
        except Exception:  # noqa: BLE001 - mesure impossible : répartition régulière
            x = left_full + round((right_full - left_full) * length / max(1, len(clusters)))
        x = max(previous, min(full.width, x))
        cuts.append(x)
        previous = x
    return cuts


def _render_word_bounce_atlas(
    renderer: TitleTextureRenderer,
    title: TitleClip,
    settings: ProjectSettings,
) -> RenderedTitleTexture:
    import numpy as np  # type: ignore

    full = renderer.render(title, settings)
    clusters = split_graphemes(title.text)
    spans = word_grapheme_spans(title.text)
    if len(spans) <= 1 or "\n" in title.text or "\r" in title.text:
        return full
    slot = title.animation.slot("entry")
    requested = slot.duration_frames if slot is not None else 28
    frame_count = min(max(8, requested), _atlas_capacity(full.width, full.height))
    if frame_count <= 1:
        return full
    source = _texture_array(full).astype(np.float32)
    height, width = source.shape[:2]
    ends = _grapheme_cuts(renderer, title, settings, full, clusters,
                          [end for _start, end in spans])
    left, _right = _array_alpha_bounds(source)
    # Mot n : de la fin du mot précédent à la fin du mot n.
    columns = []
    start_x = 0
    for index, end_x in enumerate(ends):
        end_x = width if index == len(ends) - 1 else end_x
        columns.append((start_x, max(start_x + 1, end_x)))
        start_x = end_x
    # V0.12.4 : rebond bien visible (avant : 0,28 × la hauteur au plus, et
    # les mots déjà posés le restaient — l'effet passait inaperçu).
    distance = max(8.0, height * 0.45)
    count = len(columns)
    frames = []
    for index in range(frame_count):
        progress = index / max(1, frame_count - 1)
        canvas = np.zeros_like(source)
        for word_index, (x0, x1) in enumerate(columns):
            stagger = word_index * min(0.16, 0.55 / max(1, count - 1))
            local = max(0.0, min(1.0, (progress - stagger) / max(0.001, 1.0 - stagger)))
            if local <= 0.0:
                continue
            eased = 1.0 - (1.0 - local) ** 3
            offset = -distance * (1.0 - eased) + distance * 0.22 * exp(-4.0 * local) * sin(3.0 * pi * local)
            alpha = min(1.0, local * 3.0)
            dy = int(round(offset))
            block = source[:, x0:x1] * alpha
            if dy >= 0:
                canvas[dy:, x0:x1] += block[:height - dy] if dy else block
            else:
                canvas[:height + dy, x0:x1] += block[-dy:]
        frames.append(_from_array(np.clip(canvas, 0, 255), full))
    frames[-1] = full
    return _pack_atlas(frames)


LETTER_FADE_SECONDS = 0.2


def letter_fade_timing(title: TitleClip) -> tuple[float, float]:
    """(délai entre deux lettres, fondu d'une lettre) en secondes."""

    slot = title.animation.slot("entry")
    delay = 0.1
    if slot is not None:
        try:
            delay = float(slot.parameters.get("letter_delay_s", 0.1))
        except (TypeError, ValueError):
            delay = 0.1
    return max(0.01, min(5.0, delay)), LETTER_FADE_SECONDS


def _render_letter_fade_atlas(
    renderer: TitleTextureRenderer,
    title: TitleClip,
    settings: ProjectSettings,
) -> RenderedTitleTexture:
    """V0.12.4 : apparition lettre par lettre (fondu court de chaque lettre,
    un délai réglable entre deux lettres)."""

    import numpy as np  # type: ignore

    full = renderer.render(title, settings)
    clusters = split_graphemes(title.text)
    letters = [i for i, cluster in enumerate(clusters) if not cluster.isspace()]
    capacity = _atlas_capacity(full.width, full.height)
    if len(letters) <= 1 or capacity <= 1:
        return full
    if "\n" in title.text or "\r" in title.text:
        return _render_typewriter_atlas(renderer, title, settings)
    delay, fade = letter_fade_timing(title)
    total = delay * (len(letters) - 1) + fade
    fps = max(1.0, settings.fps_numerator / max(1, settings.fps_denominator))
    frame_count = min(capacity, max(2, int(ceil(total * fps)) + 1))
    source = _texture_array(full).astype(np.float32)
    width = source.shape[1]
    cuts = _grapheme_cuts(renderer, title, settings, full, clusters,
                          [i + 1 for i in letters])
    columns = []
    start_x = 0
    for number, end_x in enumerate(cuts):
        end_x = width if number == len(cuts) - 1 else end_x
        columns.append((start_x, max(start_x, end_x)))
        start_x = end_x
    frames = []
    for index in range(frame_count):
        t = total * index / max(1, frame_count - 1)
        factors = np.zeros(width, np.float32)
        for number, (x0, x1) in enumerate(columns):
            factors[x0:x1] = max(0.0, min(1.0, (t - number * delay) / fade))
        frames.append(_from_array(source * factors[None, :, None], full))
    frames[0] = _transparent_frame(full)
    frames[-1] = full
    return _pack_atlas(frames)


class TitleTextureCache:
    def __init__(
        self,
        root: str | Path,
        renderer: TitleTextureRenderer,
        *,
        max_entries: int = 256,
    ) -> None:
        self.root = Path(root)
        self.renderer = renderer
        self.max_entries = max(8, int(max_entries))
        self._lock = threading.RLock()
        self._key_memo: dict[tuple, tuple[TitleClip, str]] = {}
        self._pending: dict[str, threading.Event] = {}
        self._memory: dict[str, TitleTextureDescriptor] = {}
        self._inserted = 0

    def descriptor(self, title: TitleClip, settings: ProjectSettings) -> TitleTextureDescriptor:
        key = self.key_for(title, settings)
        with self._lock:
            cached = self._existing(key)
            if cached is not None:
                return cached
            event = self._pending.get(key)
            if event is None:
                event = threading.Event()
                self._pending[key] = event
                owner = True
            else:
                owner = False
        if not owner:
            event.wait()
            with self._lock:
                cached = self._existing(key)
                if cached is None:
                    raise TitleTextureError("La génération concurrente du titre a échoué.")
                return cached
        try:
            texture_effect = _texture_animation_effect(title)
            if getattr(title, "_subtitle_render", None):
                from cuvio.services.subtitle_word_render import render_subtitle_state

                rendered = render_subtitle_state(self.renderer, title, settings)
            elif texture_effect == "typewriter":
                rendered = _render_typewriter_atlas(self.renderer, title, settings)
            elif texture_effect == "word_bounce":
                rendered = _render_word_bounce_atlas(self.renderer, title, settings)
            elif texture_effect == "letter_fade":
                rendered = _render_letter_fade_atlas(self.renderer, title, settings)
            else:
                rendered = self.renderer.render(title, settings)
            logical_width = rendered.frame_width or rendered.width
            logical_height = rendered.frame_height or rendered.height
            self.root.mkdir(parents=True, exist_ok=True)
            png_path = self.root / f"{key}.png"
            metadata_path = self.root / f"{key}.json"
            # Subtitle states (V0.4.9.7): lighter compression, ~30 % faster to
            # write and ~45 % faster to decode during playback.
            quality = 80 if getattr(title, "_subtitle_render", None) else 50
            _atomic_write(png_path, _encode_rgba_png(rendered, quality), durable=False)
            metadata = {
                "key": key,
                "width": logical_width,
                "height": logical_height,
                "backend": rendered.backend,
                "renderer": self.renderer.identity,
                "raster_scale": rendered.raster_scale,
                "frame_count": rendered.frame_count,
                "atlas_columns": rendered.atlas_columns,
            }
            _atomic_write(
                metadata_path,
                (json.dumps(metadata, sort_keys=True) + "\n").encode("utf-8"),
                durable=False,
            )
            descriptor = TitleTextureDescriptor(
                key,
                png_path,
                logical_width,
                logical_height,
                rendered.backend,
                rendered.raster_scale,
                rendered.frame_count,
                rendered.atlas_columns,
            )
            with self._lock:
                self._memory[key] = descriptor
                self._inserted += 1
                # Listing thousands of files after every caption state would
                # cost more than rendering it: large caches prune in batches.
                prune_now = self.max_entries < 512 or self._inserted % 32 == 0
            if prune_now:
                # V0.13.10 : le parcours du disque se fait hors du verrou ; le
                # fil de l'interface (key_for / peek) n'attend plus l'élagage
                # (blocages de ~0,45 s relevés dans les diagnostics).
                # V1.9.0 : et plus du tout sur le fil de l'interface (blocage dans
                # unlink pendant la lecture chez Clément) : un fil à part élague.
                self._prune_soon()
            return descriptor
        finally:
            with self._lock:
                self._pending.pop(key, None)
                event.set()

    def peek(self, title: TitleClip, settings: ProjectSettings) -> TitleTextureDescriptor | None:
        """Already rendered texture, or None — never renders (UI-thread safe)."""

        key = self.key_for(title, settings)
        with self._lock:
            if key in self._pending:
                return None
            return self._existing(key)

    def key_for(self, title: TitleClip, settings: ProjectSettings) -> str:
        # V0.13.4 : les couches de sous-titres sont des objets figés (gardés
        # par subtitle_render) ; leur clé, redemandée à chaque image de la
        # lecture, est retenue au lieu d'être recalculée (JSON + SHA-256).
        memo_key = None
        if str(getattr(title, "id", "")).startswith("subtitle:"):
            memo_key = (id(title), settings.width, settings.height,
                        settings.fps_numerator, settings.fps_denominator)
            with self._lock:
                found = self._key_memo.get(memo_key)
            if found is not None and found[0] is title:
                return found[1]
        key = self._compute_key(title, settings)
        if memo_key is not None:
            with self._lock:
                self._key_memo[memo_key] = (title, key)
                while len(self._key_memo) > 1024:
                    self._key_memo.pop(next(iter(self._key_memo)))
        return key

    def _compute_key(self, title: TitleClip, settings: ProjectSettings) -> str:
        texture_effect = _texture_animation_effect(title)
        entry = title.animation.slot("entry")
        payload = {
            "contract": 3,
            "renderer": self.renderer.identity,
            "width": settings.width,
            "height": settings.height,
            "text": title.text,
            "style": title.style.to_dict(),
            "raster_scale": _title_raster_scale(title, settings),
            "texture_animation": {
                "effect_id": texture_effect,
                "duration_frames": (
                    entry.duration_frames
                    if texture_effect == "word_bounce" and entry is not None
                    else 0
                ),
            },
        }
        # V0.12.4 : clés nouvelles seulement pour ces effets (les autres
        # titres gardent leur cache).
        if texture_effect == "word_bounce":
            payload["texture_animation"]["version"] = 2
        elif texture_effect == "letter_fade":
            payload["texture_animation"]["letter_fade"] = list(letter_fade_timing(title))
            payload["texture_animation"]["fps"] = [settings.fps_numerator,
                                                   settings.fps_denominator]
        subtitle_render = getattr(title, "_subtitle_render", None)
        if subtitle_render:
            # Word-by-word subtitle state (V0.4.8.4): only present for those
            # layers, so every existing cache key stays the same.
            payload["subtitle_render"] = subtitle_render
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def _existing(self, key: str) -> TitleTextureDescriptor | None:
        descriptor = self._memory.get(key)
        if descriptor is not None and descriptor.path.is_file():
            return descriptor
        png = self.root / f"{key}.png"
        metadata = self.root / f"{key}.json"
        if not png.is_file() or not metadata.is_file():
            return None
        try:
            data = json.loads(metadata.read_text(encoding="utf-8"))
            width = int(data["width"])
            height = int(data["height"])
            frame_count = int(data.get("frame_count", 1))
            atlas_columns = int(data.get("atlas_columns", 1))
            atlas_rows = ceil(frame_count / max(1, atlas_columns))
            if (
                width < 1
                or height < 1
                or width > MAX_TITLE_ATLAS_DIMENSION
                or height > MAX_TITLE_ATLAS_DIMENSION
                or frame_count < 1
                or frame_count > MAX_TITLE_ATLAS_FRAMES
                or atlas_columns < 1
                or atlas_columns > frame_count
                or width * atlas_columns > MAX_TITLE_ATLAS_DIMENSION
                or height * atlas_rows > MAX_TITLE_ATLAS_DIMENSION
                or width * height * atlas_columns * atlas_rows
                > MAX_TITLE_ATLAS_PIXELS
            ):
                return None
            if _png_dimensions(png) != (
                width * atlas_columns,
                height * atlas_rows,
            ):
                return None
            descriptor = TitleTextureDescriptor(
                key,
                png,
                width,
                height,
                str(data.get("backend", "unknown")),
                max(1.0, float(data.get("raster_scale", 1.0))),
                frame_count,
                atlas_columns,
            )
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
            return None
        self._memory[key] = descriptor
        try:
            os.utime(png, None)
        except OSError:
            pass
        return descriptor

    # Disk budget of the texture cache (V0.4.8.5): thousands of word states in
    # 4K must not fill the disk.
    max_bytes = 3 * 1024 ** 3

    _pruning = False
    _prune_again = False
    _pruned: threading.Event | None = None

    def _prune_soon(self) -> None:
        if threading.current_thread() is not threading.main_thread():
            self._prune()
            return
        with self._lock:
            if self._pruning:
                self._prune_again = True  # refait à la fin de l'élagage en cours
                return
            self._pruning = True
            self._pruned = threading.Event()
            done = self._pruned

        def work() -> None:
            try:
                while True:
                    self._prune()
                    with self._lock:
                        if not self._prune_again:
                            self._pruning = False
                            break
                        self._prune_again = False
            finally:
                with self._lock:
                    self._pruning = False
                done.set()

        threading.Thread(target=work, name="cuvio-title-prune", daemon=True).start()

    def wait_pruned(self, timeout: float = 10.0) -> bool:
        """Attend la fin de l'élagage en cours (essais, fermeture)."""

        event = self._pruned
        return True if event is None else event.wait(timeout)

    def _prune(self) -> None:
        try:
            entries = []
            for path in self.root.glob("*.png"):
                stat = path.stat()
                entries.append((stat.st_mtime, stat.st_size, path))
        except OSError:
            return
        entries.sort(key=lambda item: item[0], reverse=True)
        total = 0
        doomed = []
        for position, (_mtime, size, stale) in enumerate(entries):
            total += size
            if position < self.max_entries and total <= self.max_bytes:
                continue
            doomed.append(stale)
        for stale in doomed:
            with self._lock:
                if stale.stem in self._pending:
                    continue
                self._memory.pop(stale.stem, None)
            try:
                stale.unlink(missing_ok=True)
                stale.with_suffix(".json").unlink(missing_ok=True)
            except OSError:
                pass


_shared_lock = threading.Lock()
_shared_cache: TitleTextureCache | None = None


def shared_title_texture_cache() -> TitleTextureCache:
    global _shared_cache
    with _shared_lock:
        if _shared_cache is None:
            local = os.environ.get("LOCALAPPDATA", "").strip()
            base = Path(local) if local else Path(tempfile.gettempdir()) / "Cuvio"
            try:
                renderer: TitleTextureRenderer = ResilientTitleTextureRenderer(
                    NativeTitleTextureRenderer(), QtTitleTextureRenderer()
                )
            except TitleTextureError:
                renderer = SoftEffectsTitleRenderer(QtTitleTextureRenderer())
            # Word-by-word subtitles need one image per spoken word: keep
            # enough of them for long videos (V0.4.8.4, was 256).
            _shared_cache = TitleTextureCache(
                base / "cache" / "title-textures-v1",
                renderer,
                max_entries=4000,
            )
        return _shared_cache


def _native_library_path() -> Path | None:
    override = os.environ.get("CUVIO_TITLE_NATIVE_LIBRARY", "").strip()
    if override:
        return Path(override)
    if getattr(sys, "frozen", False):
        roots = [Path(sys.executable).resolve().parent]
        if hasattr(sys, "_MEIPASS"):
            roots.insert(0, Path(sys._MEIPASS))  # type: ignore[attr-defined]
    else:
        roots = [Path(__file__).resolve().parents[3]]
    for root in roots:
        for relative in (
            Path("resources/native/cutdeck_text_renderer.dll"),
            Path("native/bin/cutdeck_text_renderer.dll"),
        ):
            candidate = root / relative
            if candidate.is_file():
                return candidate
    return None


def _atomic_write(path: Path, content: bytes, *, durable: bool = True) -> None:
    handle, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(content)
            stream.flush()
            if durable:
                os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def _encode_rgba_png(rendered: RenderedTitleTexture, quality: int = 50) -> bytes:
    width, height = rendered.width, rendered.height
    expected = width * height * 4
    if width < 1 or height < 1 or len(rendered.bgra_premultiplied) != expected:
        raise TitleTextureError("La surface native du titre est invalide.")
    # PySide is mandatory in the Windows application. Let Qt's C++ codec
    # convert premultiplied BGRA and compress the PNG without a Python loop.
    try:
        from PySide6.QtCore import QBuffer, QByteArray, QIODevice
        from PySide6.QtGui import QImage

        payload = QByteArray()
        buffer = QBuffer(payload)
        if not buffer.open(QIODevice.OpenModeFlag.WriteOnly):
            raise RuntimeError("QBuffer")
        image = QImage(
            rendered.bgra_premultiplied,
            width,
            height,
            width * 4,
            QImage.Format.Format_ARGB32_Premultiplied,
        )
        if image.isNull() or not image.save(buffer, "PNG", int(quality)):
            raise RuntimeError("QImage PNG")
        buffer.close()
        return bytes(payload)
    except (ImportError, RuntimeError, TypeError):
        pass
    source = rendered.bgra_premultiplied
    raw = bytearray()
    for y in range(height):
        raw.append(0)  # PNG filter: None
        row = y * width * 4
        for x in range(width):
            offset = row + x * 4
            blue, green, red, alpha = source[offset:offset + 4]
            if alpha not in (0, 255):
                red = min(255, round(red * 255 / alpha))
                green = min(255, round(green * 255 / alpha))
                blue = min(255, round(blue * 255 / alpha))
            raw.extend((red, green, blue, alpha))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(bytes(raw), level=6))
        + chunk(b"IEND", b"")
    )
