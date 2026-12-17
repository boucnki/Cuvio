from __future__ import annotations

import os

from copy import deepcopy
from math import atan2, ceil, degrees, hypot, radians, cos, sin
import threading
import time

from PySide6.QtCore import QElapsedTimer, QEvent, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBitmap,
    QColor,
    QImage,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPen,
    QPolygonF,
    QResizeEvent,
    QRegion,
)
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSlider,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from cuvio.core.timecode import format_time
from cuvio.core.models import Project, TITLE_SCALE_MAX_PERCENT
from cuvio.core.title_guides import snap_title_position
from cuvio.core.transform_geometry import cropped_media_size, fitted_size
from cuvio.services.title_texture_cache import (
    TitleTextureError,
    shared_title_texture_cache,
)
from cuvio.engines.title_animation_runtime import (
    effective_title_values,
    title_animation_texture_frame,
)
from cuvio.engines.subtitle_render import (
    SUBTITLE_LAYER_ID_PREFIX,
    active_subtitle_titles,
    nearby_subtitle_titles,
    preview_subtitle_project,
    renderable_subtitle_titles,
    signature_scope,
    subtitle_cue_id,
    subtitle_title_layer,
)


MAX_MONITOR_TITLE_CACHE_PIXELS = 24_000_000
# Decoded caption images prepared by the background thread (V0.4.8.3.1).
MAX_READY_SUBTITLE_IMAGES = 128
# Decoded caption images are reduced to the monitor size (V0.4.9.7): a 4K
# caption was decoded and smooth-scaled at full size on every paint.
MAX_READY_SUBTITLE_PIXELS = 24_000_000
NEAR_WARM_SUBTITLE_LAYERS = 24
NEAR_WARM_SUBTITLE_MAX = 96
NEAR_WARM_SUBTITLE_US = 3_000_000


# Caption images are rendered by 3 workers (V0.4.9.9): on Windows one 4K
# word-by-word state takes 0.1–0.5 s with DirectWrite, a single thread could
# not keep up with playback right after a style change. The renderer and its
# memo caches are already used in parallel by the export.
_RENDER_POOL = None
_RENDER_POOL_LOCK = threading.Lock()


def _render_pool():
    global _RENDER_POOL
    with _RENDER_POOL_LOCK:
        if _RENDER_POOL is None:
            from concurrent.futures import ThreadPoolExecutor

            _RENDER_POOL = ThreadPoolExecutor(
                max_workers=3, thread_name_prefix="cuvio-subtitle-render"
            )
        return _RENDER_POOL


# V0.13.5 : durée de rendu des images de sous-titres (diagnostic).
_SUBTITLE_RENDER_MS: list[float] = []


def _timed_descriptor(cache, layer, settings):
    started = time.perf_counter()
    try:
        return cache.descriptor(layer, settings)
    finally:
        if len(_SUBTITLE_RENDER_MS) < 5000:
            _SUBTITLE_RENDER_MS.append((time.perf_counter() - started) * 1000.0)


class _FarSubtitleWindow:
    """Les sous-titres à préparer d'avance (jusqu'à ``limit`` images), calculés
    à la demande par le fil de préparation (V0.13.9)."""

    def __init__(self, view, position_us: int, limit: int) -> None:
        self._view = view
        self._position_us = int(position_us)
        self._limit = int(limit)
        self._layers: tuple | None = None

    def __bool__(self) -> bool:
        return self._view is not None

    def __iter__(self):
        return iter(self.layers())

    def __len__(self) -> int:
        return len(self.layers())

    def layers(self) -> tuple:
        if self._layers is None:
            self._layers = (
                nearby_subtitle_titles(self._view, self._position_us, limit=self._limit)
                if self._view is not None else ()
            )
        return self._layers


def _first_states_first(layers) -> list:
    """The first image of every caption, then the other word states: a
    caption is never left blank while its later states are prepared."""

    first, rest, seen = [], [], set()
    for layer in layers:
        cue = subtitle_cue_id(str(getattr(layer, "id", ""))) or ""
        if cue in seen:
            rest.append(layer)
        else:
            seen.add(cue)
            first.append(layer)
    return first + rest


def _preview_scale(needed: float) -> float:
    """Texture reduction for the monitor, in 1/8 steps, never below needed."""

    if needed >= 0.875:
        return 1.0
    return max(0.125, min(1.0, ceil(needed * 8.0) / 8.0))
MAX_WARM_SUBTITLE_LAYERS = 300


def _render_title_entry(cache, title, settings) -> tuple | None:
    """Texture d'un titre rendue et chargée hors du fil de l'interface (V1.5.0)."""

    try:
        descriptor = cache.descriptor(title, settings)
    except (TitleTextureError, OSError, RuntimeError):
        return None
    return _decode_texture_entry(descriptor, 1.0)


def _decode_texture_entry(descriptor, scale: float = 1.0) -> tuple | None:
    """Load + convert a cached PNG off the UI thread (QImage is reentrant).

    Alpha bounds use numpy instead of QBitmap/QRegion, which are GUI-thread
    objects.  Returns the same tuple shape as ``FrameCanvas._title_image``.
    """

    image = QImage(str(descriptor.path))
    if image.isNull():
        return None
    image = image.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    frame_count = max(1, descriptor.frame_count)
    atlas_columns = max(1, descriptor.atlas_columns)
    cell_width = max(1, descriptor.width)
    cell_height = max(1, descriptor.height)
    raster_scale = max(1.0, descriptor.raster_scale)
    if scale < 0.999 and frame_count == 1:
        width = max(1, round(cell_width * scale))
        height = max(1, round(cell_height * scale))
        image = image.copy(0, 0, cell_width, cell_height).scaled(
            width, height,
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        ).convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
        # Same displayed size: the geometry divides by the raster scale.
        raster_scale *= width / cell_width
        cell_width, cell_height = width, height
    final_index = frame_count - 1
    left0 = (final_index % atlas_columns) * cell_width
    top0 = (final_index // atlas_columns) * cell_height
    bounds = QRect(0, 0, cell_width, cell_height)
    try:
        import numpy as np

        data = np.frombuffer(image.constBits(), np.uint8).reshape(
            image.height(), image.bytesPerLine()
        )
        cell = data[top0:top0 + cell_height, left0 * 4:(left0 + cell_width) * 4]
        alpha = cell.reshape(cell.shape[0], -1, 4)[:, :, 3]
        ys, xs = np.nonzero(alpha)
        if len(xs):
            bounds = QRect(
                int(xs.min()), int(ys.min()),
                int(xs.max() - xs.min()) + 1, int(ys.max() - ys.min()) + 1,
            )
    except Exception:  # noqa: BLE001 - bounds only drive selection handles
        pass
    return (
        image,
        bounds,
        raster_scale,
        frame_count,
        atlas_columns,
        cell_width,
        cell_height,
    )


class FrameCanvas(QWidget):
    """Small RGB canvas fed by the live FFmpeg decoder."""

    framePainted = Signal(object)
    directEditStarted = Signal(str)
    transformPreviewRequested = Signal(str, object)
    transformCommitted = Signal(str, object)
    cropPreviewRequested = Signal(str, object)
    cropCommitted = Signal(str, object)
    textPlacementRequested = Signal(object)
    textToolChanged = Signal(bool)
    titleSelected = Signal(object)
    titleTextEdited = Signal(str, object)  # V0.21.2 : texte modifié dans l'écran
    titleDirectEditStarted = Signal(str)
    titleTransformPreviewRequested = Signal(str, object)
    titleTransformCommitted = Signal(str, object)
    subtitleSelected = Signal(object)
    subtitleDirectEditStarted = Signal(str)
    subtitlePositionPreviewRequested = Signal(str, object)
    subtitlePositionCommitted = Signal(str, object)
    subtitleEditRequested = Signal(str)
    # V0.13.9 : (sous-titre, nouveau texte, libellé d'annulation).
    subtitleTextEditRequested = Signal(str, str, str)
    subjectRectDrawn = Signal(object)
    maskRectDrawn = Signal(object)  # V0.10.8 : (forme, (x, y, l, h) en fraction du clip)
    maskEdited = Signal(object)  # V0.10.9 : (clip_id, mask_id, (x, y, l, h))
    colorPicked = Signal(object)  # V0.10.9 : (clip_id, fx, fy) pipette du fond vert
    subjectDrawModeChanged = Signal(bool)
    _subjectBoundsReady = Signal()  # V0.13.7 : zone du sujet détouré calculée
    _titleTextureReady = Signal(str, str, object)  # V1.5.0 : (clé, titre, future)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._subjectBoundsReady.connect(self.update)
        self._subject_draw = False
        self._mask_draw_shape: str | None = None
        # V0.10.9 : onglet Calque ouvert -> les masques s'attrapent à la souris.
        self._mask_edit = False
        self._color_pick = False
        self._mask_drag: dict | None = None
        self._mask_live: dict[str, tuple[float, float, float, float]] = {}
        self._subject_drag_start: QPointF | None = None
        self._subject_drag_now: QPointF | None = None
        self._subject_clip_id: str | None = None
        self._subject_track = None
        self._subject_draft = False
        self._subject_rect_visible = True
        self._image: QImage | None = None
        self._frame_data: bytes | None = None
        self._playing = False
        self._frame_serial = 0
        self._painted_serial = -1
        self._frame_token: object = None
        self._project: Project | None = None
        self._clip_id: str | None = None
        self._title_id: str | None = None
        self._subtitle_id: str | None = None
        self._position_us = 0
        self._crop_mode = False
        self._text_tool_active = False
        self._guides_enabled = True
        self._snap_guide_x: float | None = None
        self._snap_guide_y: float | None = None
        self._drag_kind: str | None = None
        self._drag_item_kind = ""
        self._drag_item_id: str | None = None
        self._drag_handle = ""
        self._drag_origin = QPointF()
        self._drag_values: dict[str, float] = {}
        self._last_drag_values: dict[str, object] = {}
        self._preview_clock = QElapsedTimer()
        self._title_images: dict[
            str, tuple[QImage, QRect, float, int, int, int, int]
        ] = {}
        self._title_warm_signature: tuple[str, ...] = ()
        self._subtitle_async_signature: tuple[str, ...] = ()
        # V0.13.9 : mot choisi dans le lecteur (Entrée : à la ligne du
        # dessous ; Suppr : à la ligne du dessus ; ← → : mot voisin).
        self._subtitle_word: tuple[str, int] | None = None
        self._word_click: tuple[str, QPointF] | None = None
        self._word_targets_memo: tuple | None = None
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self._subtitle_warm_clock = 0.0
        self._subtitle_warm_position = -10_000_000
        self._subtitle_view_memo: tuple | None = None
        self._subtitle_warm_lock = threading.Lock()
        self._subtitle_warm_pending = None
        self._subtitle_warm_thread: threading.Thread | None = None
        # Decoded caption images ready to paint, filled by the warm thread.
        self._subtitle_ready: dict[str, tuple] = {}
        # Last image shown for each caption (V0.4.9.4): a word fade switches
        # image every frame; if the next one is not ready yet during playback,
        # the caption keeps its previous look instead of blinking.
        self._subtitle_last_image: dict[str, tuple] = {}
        # Playback counters for the diagnostic (V0.4.9.8).
        self._subtitle_painted = 0
        self._subtitle_fallbacks = 0
        # Every cue of the project, rendered to disk in the background once
        # the subtitles or their style change (V0.4.8.3.1).
        self._subtitle_full_signature: object = None
        self._subtitle_full_layers: tuple = ()
        self._subtitle_bucket = -1
        self.setMinimumSize(160, 90)
        self.setAutoFillBackground(False)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setMouseTracking(True)

    def set_text_tool_active(self, active: bool) -> None:
        self._text_tool_active = bool(active)
        self.setCursor(
            Qt.CursorShape.CrossCursor if self._text_tool_active
            else Qt.CursorShape.ArrowCursor
        )
        self.textToolChanged.emit(self._text_tool_active)
        self.update()

    def set_color_pick_mode(self, active: bool) -> None:
        self._color_pick = bool(active)
        self.setCursor(
            Qt.CursorShape.CrossCursor if self._color_pick else Qt.CursorShape.ArrowCursor
        )
        self.update()

    def set_mask_edit_mode(self, active: bool) -> None:
        self._mask_edit = bool(active)
        self._mask_drag = None
        self._mask_live.clear()
        self.update()

    def _to_clip_fraction(self, point: QPointF, geometry) -> tuple[float, float]:
        center: QPointF = geometry["center"]
        local = self._rotate(point, center, -float(geometry["rotation"]))
        width, height = float(geometry["width"]), float(geometry["height"])
        return (
            (local.x() - center.x() + width / 2.0) / width,
            (local.y() - center.y() + height / 2.0) / height,
        )

    def _from_clip_fraction(self, fx: float, fy: float, geometry) -> QPointF:
        center: QPointF = geometry["center"]
        width, height = float(geometry["width"]), float(geometry["height"])
        point = QPointF(center.x() - width / 2.0 + fx * width,
                        center.y() - height / 2.0 + fy * height)
        return self._rotate(point, center, float(geometry["rotation"]))

    def _mask_area(self, mask) -> tuple[float, float, float, float]:
        live = self._mask_live.get(mask.id)
        if live is None:
            return (mask.x, mask.y, mask.w, mask.h)
        if self._mask_drag is None and all(
            abs(a - b) < 1e-4 for a, b in zip(live, (mask.x, mask.y, mask.w, mask.h))
        ):
            self._mask_live.pop(mask.id, None)  # enregistré : plus besoin
        return live

    def _start_mask_drag(self, point: QPointF) -> bool:
        """Clic sur un masque (onglet Calque ouvert) : on déplace le masque,
        pas le clip. Coins = redimensionner, intérieur = déplacer."""

        if not self._mask_edit:
            return False
        geometry = self._overlay_geometry()
        if geometry is None or geometry.get("kind") != "clip":
            return False
        clip = geometry["item"]
        masks = list(getattr(clip, "masks", []) or [])
        if not masks:
            return False
        fx, fy = self._to_clip_fraction(point, geometry)
        for mask in reversed(masks):
            x, y, w, h = self._mask_area(mask)
            corners = {"tl": (x, y), "tr": (x + w, y), "br": (x + w, y + h), "bl": (x, y + h)}
            for name, (cx, cy) in corners.items():
                handle = self._from_clip_fraction(cx, cy, geometry)
                if hypot(point.x() - handle.x(), point.y() - handle.y()) <= 10.0:
                    self._mask_drag = {"clip": clip.id, "mask": mask.id, "kind": name,
                                       "origin": (fx, fy), "start": (x, y, w, h)}
                    return True
        for mask in reversed(masks):
            x, y, w, h = self._mask_area(mask)
            if x <= fx <= x + w and y <= fy <= y + h:
                self._mask_drag = {"clip": clip.id, "mask": mask.id, "kind": "move",
                                   "origin": (fx, fy), "start": (x, y, w, h)}
                return True
        return False

    def _update_mask_drag(self, point: QPointF) -> None:
        geometry = self._overlay_geometry()
        drag = self._mask_drag
        if geometry is None or drag is None:
            return
        fx, fy = self._to_clip_fraction(point, geometry)
        dx, dy = fx - drag["origin"][0], fy - drag["origin"][1]
        x, y, w, h = drag["start"]
        kind = drag["kind"]
        if kind == "move":
            x, y = x + dx, y + dy
        else:
            left, top, right, bottom = x, y, x + w, y + h
            if "l" in kind:
                left = min(left + dx, right - 0.02)
            if "r" in kind:
                right = max(right + dx, left + 0.02)
            if "t" in kind:
                top = min(top + dy, bottom - 0.02)
            if "b" in kind:
                bottom = max(bottom + dy, top + 0.02)
            x, y, w, h = left, top, right - left, bottom - top
        self._mask_live[drag["mask"]] = (x, y, w, h)
        self.update()

    def set_mask_draw_mode(self, shape: str | None) -> None:
        """V0.10.8 : dessiner un masque sur le clip sélectionné."""

        self.set_subject_draw_mode(bool(shape))
        self._mask_draw_shape = shape or None

    def set_subject_draw_mode(self, active: bool) -> None:
        if not active:
            self._mask_draw_shape = None
        self._subject_draw = bool(active)
        self._subject_drag_start = self._subject_drag_now = None
        self.setCursor(
            Qt.CursorShape.CrossCursor if self._subject_draw else Qt.CursorShape.ArrowCursor
        )
        self.subjectDrawModeChanged.emit(self._subject_draw)
        self.update()

    def set_subject_track(self, clip_id: str | None, track, draft: bool = False) -> None:
        """Rectangle du sujet suivi, dessiné sur l'image (``draft`` = avant le suivi)."""

        self._subject_clip_id = str(clip_id) if clip_id else None
        self._subject_track = track
        self._subject_draft = bool(draft)
        self.update()

    def set_subject_rect_visible(self, visible: bool) -> None:
        """Affiche ou masque le rectangle du suivi terminé (le brouillon et le tracé restent visibles)."""

        self._subject_rect_visible = bool(visible)
        self.update()

    def _subject_canvas_rect(self) -> QRectF | None:
        """Rectangle du sujet à la position courante, en pixels du widget."""

        track, frame = self._subject_track, self._frame_rect()
        project, clip_id = self._project, self._subject_clip_id
        if track is None or frame is None or project is None or not clip_id:
            return None
        index = project.timeline.clip_index(clip_id)
        if index < 0:
            return None
        clip = project.timeline.clips[index]
        media = project.media.get(clip.media_id)
        if media is None or not (clip.timeline_start_us <= self._position_us < clip.timeline_end_us):
            return None
        from cuvio.engines.ai.subject_tracking import source_time, source_to_canvas

        box = track.box_at(source_time(clip, self._position_us))
        settings = project.settings
        corners = [
            source_to_canvas(clip, media, settings.width, settings.height, self._position_us, fx, fy)
            for fx, fy in ((box.x, box.y), (box.x + box.w, box.y),
                           (box.x + box.w, box.y + box.h), (box.x, box.y + box.h))
        ]
        scale_x = frame.width() / max(1.0, float(settings.width))
        scale_y = frame.height() / max(1.0, float(settings.height))
        xs = [frame.center().x() + c[0] * scale_x for c in corners]
        ys = [frame.center().y() + c[1] * scale_y for c in corners]
        return QRectF(min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))

    def _paint_subject(self, painter: QPainter) -> None:
        rubber = None
        if self._subject_drag_start is not None and self._subject_drag_now is not None:
            rubber = QRectF(self._subject_drag_start, self._subject_drag_now).normalized()
        hidden = (
            rubber is None and not self._subject_draft and not self._subject_rect_visible
        )
        rect = rubber or (None if hidden else self._subject_canvas_rect())
        if rect is None:
            if self._subject_draw:
                painter.setPen(QColor("white"))
                frame = self._frame_rect()
                if frame is not None:
                    painter.drawText(
                        frame.toAlignedRect().adjusted(10, 10, -10, -10),
                        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
                        (
                            "Dessinez la forme du masque sur le clip"
                            if self._mask_draw_shape else
                            "Dessinez un rectangle autour du sujet à suivre"
                        ),
                    )
            return
        color = QColor("#ffd23f") if (rubber is not None or self._subject_draft) else QColor("#38e0a0")
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(0, 0, 0, 170), 4.0))
        painter.drawRect(rect)
        painter.setPen(QPen(color, 2.0, Qt.PenStyle.DashLine if rubber is not None else Qt.PenStyle.SolidLine))
        painter.drawRect(rect)
        centre = rect.center()
        painter.setPen(QPen(color, 2.0))
        painter.drawLine(QPointF(centre.x() - 6, centre.y()), QPointF(centre.x() + 6, centre.y()))
        painter.drawLine(QPointF(centre.x(), centre.y() - 6), QPointF(centre.x(), centre.y() + 6))

    def set_guides_enabled(self, enabled: bool) -> None:
        self._guides_enabled = bool(enabled)
        self._snap_guide_x = None
        self._snap_guide_y = None
        self.update()

    def set_frame(
        self, data: bytes, width: int, height: int, frame_token: object = None
    ) -> None:
        width = max(1, int(width))
        height = max(1, int(height))
        rgb_bytes = width * height * 3
        rgba_bytes = width * height * 4
        if len(data) == rgba_bytes:
            bytes_per_line = width * 4
            # V0.12.2 : l'image est opaque ; son canal alpha porte la
            # visibilité des titres « derrière la personne ».
            image_format = QImage.Format.Format_RGBX8888
        elif len(data) == rgb_bytes:
            # Keep compatibility with older preview/test paths while V0.4.5.20
            # switches live playback to RGBA for zero-copy native transitions.
            bytes_per_line = width * 3
            image_format = QImage.Format.Format_RGB888
        else:
            return
        self._frame_data = data
        self._frame_token = frame_token
        if (
            isinstance(frame_token, tuple)
            and len(frame_token) >= 3
            and isinstance(frame_token[2], int)
        ):
            self._position_us = max(0, int(frame_token[2]))
        self._image = QImage(
            data,
            width,
            height,
            bytes_per_line,
            image_format,
        )
        self._frame_serial += 1
        self.update()

    def set_playing(self, playing: bool) -> None:
        if not playing and self._playing and self._subtitle_painted:
            try:
                from cuvio.services.diagnostic_service import diagnostic_log

                timings = list(_SUBTITLE_RENDER_MS)
                _SUBTITLE_RENDER_MS.clear()
                view = self._subtitle_project()
                diagnostic_log(
                    "subtitle_playback_summary",
                    caption_images=self._subtitle_painted,
                    not_ready=self._subtitle_fallbacks,
                    preview_scale=self._subtitle_preview_scale(),
                    caption_canvas=[view.settings.width, view.settings.height]
                    if view is not None else None,
                    renders=len(timings),
                    render_ms_mean=round(sum(timings) / len(timings), 1) if timings else None,
                    render_ms_max=round(max(timings), 1) if timings else None,
                )
            except Exception:  # noqa: BLE001 - diagnostics never break playback
                pass
        if playing and not self._playing:
            self._subtitle_painted = 0
            self._subtitle_fallbacks = 0
            # Only the active and next few subtitle textures are warmed.  This
            # keeps Play immediate even when the project contains thousands of
            # cues, while avoiding work in paintEvent for the first captions.
            # V0.13.9 : déjà « en lecture » pour la préparation : pendant la
            # lecture, seuls les sous-titres des prochaines secondes sont
            # dessinés (le reste attend la pause et ne vole plus le processeur
            # au son et à l'image).
            self._playing = True
            self._subtitle_async_signature = ()
            self._warm_title_images()
            self._refresh_full_subtitle_warmup()
            self._queue_subtitle_texture_warmup()
        stopping = self._playing and not playing
        self._playing = bool(playing)
        if self._playing:
            self._drag_kind = None
            self._snap_guide_x = None
            self._snap_guide_y = None
        elif stopping:
            # À la pause, la préparation de tout le reste reprend.
            self._subtitle_async_signature = ()
            self._queue_subtitle_texture_warmup()
        self.update()

    def set_context(
        self,
        project: Project | None,
        clip_id: str | None,
        position_us: int,
        title_id: str | None = None,
        subtitle_id: str | None = None,
    ) -> None:
        if self._clip_id != (str(clip_id) if clip_id else None):
            self._crop_mode = False
            self._drag_kind = None
        self._project = project
        self._clip_id = str(clip_id) if clip_id else None
        self._title_id = str(title_id) if title_id else None
        self._subtitle_id = str(subtitle_id) if subtitle_id else None
        self._position_us = max(0, int(position_us))
        self._refresh_offline_media(force=True)
        self._warm_title_images()
        self._refresh_full_subtitle_warmup()
        self._queue_subtitle_texture_warmup()
        self.update()

    def set_title_selection(self, title_id: str | None) -> None:
        next_id = str(title_id) if title_id else None
        if self._title_id != next_id:
            self._drag_kind = None
        self._title_id = next_id
        self.update()

    def set_subtitle_selection(self, cue_id: str | None) -> None:
        next_id = str(cue_id) if cue_id else None
        if self._subtitle_id != next_id:
            self._drag_kind = None
            if self._subtitle_word is not None and self._subtitle_word[0] != next_id:
                self._subtitle_word = None
        self._subtitle_id = next_id
        self.update()

    def set_position(self, position_us: int) -> None:
        self._position_us = max(0, int(position_us))
        # Transform/crop overlays are hidden during playback. Repainting the
        # monitor again for every playhead update used to compete with the real
        # video-frame paint and reduced the Windows presenter to ~14-23 fps.
        if not self._playing:
            self._warm_title_images()
            self.update()
        else:
            # Native DirectWrite contexts are thread-affine and created per
            # render call, so upcoming caption PNGs can safely be prepared off
            # the UI thread. QImage loading still remains on the UI thread.
            if self._position_us // 45_000_000 != self._subtitle_bucket:
                self._subtitle_bucket = self._position_us // 45_000_000
                self._refresh_full_subtitle_warmup()
            # V0.13.8 : la fenêtre préparée couvre 3 s devant la tête de
            # lecture ; la recalculer 30 fois par seconde coûtait ~5 ms par
            # image au fil de l'interface. Toutes les 150 ms suffit (et tout
            # de suite après un saut en arrière ou un grand saut).
            self._throttled_subtitle_warmup()

    def _throttled_subtitle_warmup(self) -> None:
        now = time.monotonic()
        jumped = abs(self._position_us - self._subtitle_warm_position) > 500_000
        if jumped or now - self._subtitle_warm_clock >= 0.15:
            self._subtitle_warm_clock = now
            self._subtitle_warm_position = self._position_us
            with signature_scope():
                self._queue_subtitle_texture_warmup()

    def set_crop_mode(self, clip_id: str, enabled: bool) -> None:
        if self._clip_id == str(clip_id):
            self._crop_mode = bool(enabled)
            self._drag_kind = None
            self.update()

    def clear(self) -> None:
        self._image = None
        self._frame_data = None
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        with signature_scope():
            self._paint_frame(event)

    def _paint_frame(self, event: QPaintEvent) -> None:
        del event
        painter = QPainter(self)
        # A neutral slate around the sequence makes black letterboxing and a
        # vertical canvas clearly different from the application background.
        painter.fillRect(self.rect(), QColor("#1b1825"))
        if self._image is None or self._image.isNull():
            painter.setPen(QColor("#778196"))
            painter.drawText(
                self.rect(),
                Qt.AlignmentFlag.AlignCenter,
                "Aucune image à afficher",
            )
            return
        frame = self._frame_rect()
        if frame is None:
            return
        target = frame.toAlignedRect()
        shadow = target.adjusted(-7, -7, 7, 7)
        painter.fillRect(shadow, QColor(0, 0, 0, 115))
        if not self._playing:
            # Live playback frames are opaque RGBA composited on black by
            # FFmpeg: the extra full-frame fill was pure overdraw.
            painter.fillRect(target, QColor("#000000"))
        painter.setRenderHint(
            QPainter.RenderHint.SmoothPixmapTransform,
            not self._playing,
        )
        painter.drawImage(target, self._image)
        self._paint_offline_slate(painter, target)
        self._paint_title_layers(painter)
        if not self._playing:
            self._paint_title_guides(painter)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor("#667187"), 1.5))
        painter.drawRect(target.adjusted(0, 0, -1, -1))
        if not self._playing:
            self._paint_transform_overlay(painter)
        if self._subject_draw or self._subject_track is not None:
            self._paint_subject(painter)
        if self._text_tool_active:
            painter.setPen(QColor("white"))
            painter.drawText(
                target.adjusted(10, 10, -10, -10),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
                "T — cliquez pour placer le texte",
            )
        if self._painted_serial != self._frame_serial:
            self._painted_serial = self._frame_serial
            # A playback frame is only acknowledged after Qt has really drawn
            # that exact generation/serial. This prevents update() coalescing
            # from making the engine believe an image was shown when it was not.
            self.framePainted.emit(self._frame_token)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self.update()

    def render_program_image(self, width: int, height: int, *,
                             with_titles: bool = True) -> QImage | None:
        """Image du programme telle que le lecteur l'affiche (vidéo + titres +
        sous-titres), sans repères ni poignées, à ``width`` x ``height``.

        V0.9.0 : sert au banc de parité lecteur/export ; même code de dessin que
        ``paintEvent``.
        """

        if self._image is None or self._image.isNull():
            return None
        width, height = max(1, int(width)), max(1, int(height))
        output = QImage(width, height, QImage.Format.Format_RGB32)
        output.fill(QColor("#000000"))
        target = QRectF(0.0, 0.0, float(width), float(height))
        self._frame_rect = lambda: target  # type: ignore[method-assign]
        try:
            painter = QPainter(output)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            painter.drawImage(target, self._image)
            if with_titles:      # V0.18.6 : miniature sans titres ni sous-titres
                self._paint_title_layers(painter)
            painter.end()
        finally:
            del self._frame_rect  # retour à la méthode de la classe
        return output

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton or self._playing:
            super().mousePressEvent(event)
            return
        if self._subject_draw:
            frame = self._frame_rect()
            if frame is not None and frame.contains(event.position()):
                self._subject_drag_start = QPointF(event.position())
                self._subject_drag_now = QPointF(event.position())
                self.grabMouse()
                event.accept()
                return
        if self._text_tool_active:
            frame = self._frame_rect()
            if frame is not None and frame.contains(event.position()) and self._project is not None:
                scale_x = self._project.settings.width / max(1.0, frame.width())
                scale_y = self._project.settings.height / max(1.0, frame.height())
                position_x = (event.position().x() - frame.center().x()) * scale_x
                position_y = (event.position().y() - frame.center().y()) * scale_y
                if abs(event.position().x() - frame.center().x()) <= 8.0:
                    position_x = 0.0
                if abs(event.position().y() - frame.center().y()) <= 8.0:
                    position_y = 0.0
                self.textPlacementRequested.emit({
                    "position_x": position_x,
                    "position_y": position_y,
                })
                self.set_text_tool_active(False)
                event.accept()
                return
        if self._color_pick:
            geometry = self._overlay_geometry()
            self.set_color_pick_mode(False)
            if geometry is not None and geometry.get("kind") == "clip" and geometry[
                "polygon"
            ].containsPoint(event.position(), Qt.FillRule.OddEvenFill):
                fx, fy = self._to_clip_fraction(event.position(), geometry)
                self.colorPicked.emit((geometry["item"].id, fx, fy))
            event.accept()
            return
        if self._start_mask_drag(event.position()):
            self.grabMouse()
            event.accept()
            return
        point = event.position()
        geometry = self._overlay_geometry()
        if geometry is None or not self._geometry_contains(point, geometry):
            hit_title = self._title_at(point)
            if hit_title is not None:
                self._title_id = hit_title.id
                self._subtitle_id = None
                self.titleSelected.emit(hit_title.id)
                geometry = self._title_geometry(hit_title)
            else:
                hit_subtitle = self._subtitle_at(point)
                if hit_subtitle is not None:
                    cue, layer = hit_subtitle
                    self._subtitle_id = cue.id
                    self._title_id = None
                    self.subtitleSelected.emit(cue.id)
                    geometry = self._title_geometry(layer)
                    if geometry is not None:
                        geometry["kind"] = "subtitle"
                        geometry["cue_id"] = cue.id
                elif geometry is None:
                    super().mousePressEvent(event)
                    return
        if geometry is None:
            super().mousePressEvent(event)
            return
        handle = self._hit_handle(point, geometry)
        polygon: QPolygonF = geometry["polygon"]
        item_kind = str(geometry.get("kind", "clip"))
        if (
            item_kind == "subtitle"
            and self._project is not None
            and self._project.subtitle_track.locked
        ):
            event.accept()
            return
        if self._crop_mode and item_kind == "clip":
            if not handle:
                super().mousePressEvent(event)
                return
            self._drag_kind = "crop"
            self._drag_handle = handle
        elif handle == "rotate":
            self._drag_kind = "rotate"
            self._drag_handle = handle
        elif handle:
            self._drag_kind = "scale"
            self._drag_handle = handle
        elif polygon.containsPoint(point, Qt.FillRule.OddEvenFill):
            self._drag_kind = "move"
            self._drag_handle = "inside"
        else:
            super().mousePressEvent(event)
            return
        item = geometry["item"]
        item_id = (
            str(geometry.get("cue_id"))
            if item_kind == "subtitle"
            else str(item.id)
        )
        self._drag_origin = point
        self._drag_values = {
            "position_x": float(item.property_value_at("position_x", self._position_us)),
            "position_y": float(item.property_value_at("position_y", self._position_us)),
            "scale_percent": float(item.property_value_at("scale_percent", self._position_us)),
            "rotation_degrees": float(item.property_value_at("rotation_degrees", self._position_us)),
            "crop_left_percent": float(getattr(item, "crop_left_percent", 0.0)),
            "crop_right_percent": float(getattr(item, "crop_right_percent", 0.0)),
            "crop_top_percent": float(getattr(item, "crop_top_percent", 0.0)),
            "crop_bottom_percent": float(getattr(item, "crop_bottom_percent", 0.0)),
        }
        if item_kind == "subtitle" and self._project is not None:
            position = float(self._project.subtitle_track.position_y_percent)
            cue = next((c for c in self._project.subtitles if c.id == str(item_id)), None)
            if cue is not None and "position_y_percent" in cue.look:
                position = float(cue.look["position_y_percent"])  # own position (V0.4.9.11)
            self._drag_values["position_y_percent"] = position
            self._drag_values["font_size_px"] = float(
                self._project.subtitle_track.style.font_size_px
            )
        pivot = geometry.get("pivot")
        if item_kind == "clip" and pivot is not None:
            # Écart du sujet au centre du clip, en pixels du projet : le sujet
            # reste en place quand on change l'échelle par un coin.
            self._drag_values["pivot_x"] = (
                pivot.x() - geometry["center"].x()
            ) / max(0.0001, float(geometry["canvas_scale_x"]))
            self._drag_values["pivot_y"] = (
                pivot.y() - geometry["center"].y()
            ) / max(0.0001, float(geometry["canvas_scale_y"]))
        self._drag_item_kind = item_kind
        self._drag_item_id = item_id
        self._last_drag_values = {}
        self._snap_guide_x = None
        self._snap_guide_y = None
        self._preview_clock.start()
        self._word_click = (
            (item_id, QPointF(point))
            if item_kind == "subtitle" and self._drag_kind == "move" else None
        )
        if item_kind == "subtitle":
            self.subtitleDirectEditStarted.emit(item_id)
        elif item_kind == "title":
            self.titleDirectEditStarted.emit(item_id)
        else:
            self.directEditStarted.emit(item_id)
        self.grabMouse()
        event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._mask_drag is not None:
            self._update_mask_drag(event.position())
            event.accept()
            return
        if self._subject_drag_start is not None:
            self._subject_drag_now = QPointF(event.position())
            self.update()
            event.accept()
            return
        if self._drag_kind is None or self._drag_item_id is None:
            super().mouseMoveEvent(event)
            return
        geometry = self._overlay_geometry()
        if geometry is None:
            return
        values = self._drag_update(event.position(), geometry)
        if not values:
            return
        self._last_drag_values = values
        if not self._preview_clock.isValid() or self._preview_clock.elapsed() >= 70:
            self._preview_clock.restart()
            if self._drag_kind == "crop":
                self.cropPreviewRequested.emit(self._drag_item_id, values)
            elif self._drag_item_kind == "subtitle":
                self.subtitlePositionPreviewRequested.emit(
                    self._drag_item_id, values
                )
            elif self._drag_item_kind == "title":
                self.titleTransformPreviewRequested.emit(self._drag_item_id, values)
            else:
                self.transformPreviewRequested.emit(self._drag_item_id, values)
            self.update()
        event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._mask_drag is not None and event.button() == Qt.MouseButton.LeftButton:
            drag, self._mask_drag = self._mask_drag, None
            self.releaseMouse()
            area = self._mask_live.get(drag["mask"])
            if area is not None and any(
                abs(a - b) > 1e-4 for a, b in zip(area, drag["start"])
            ):
                self.maskEdited.emit((drag["clip"], drag["mask"], area))
            else:
                self._mask_live.pop(drag["mask"], None)
            self.update()
            event.accept()
            return
        if self._subject_drag_start is not None and event.button() == Qt.MouseButton.LeftButton:
            start, end = self._subject_drag_start, QPointF(event.position())
            self._subject_drag_start = self._subject_drag_now = None
            self.releaseMouse()
            frame, project = self._frame_rect(), self._project
            rect = QRectF(start, end).normalized()
            if self._mask_draw_shape:
                shape = self._mask_draw_shape
                fractions = self._mask_fractions(rect)
                self.set_subject_draw_mode(False)
                if fractions is not None and rect.width() > 6 and rect.height() > 6:
                    self.maskRectDrawn.emit((shape, fractions))
                self.update()
                event.accept()
                return
            if frame is not None and project is not None and rect.width() > 6 and rect.height() > 6:
                settings = project.settings
                scale_x = settings.width / max(1.0, frame.width())
                scale_y = settings.height / max(1.0, frame.height())
                # Coins en pixels du projet depuis le centre.
                self.subjectRectDrawn.emit((
                    (rect.left() - frame.center().x()) * scale_x,
                    (rect.top() - frame.center().y()) * scale_y,
                    (rect.right() - frame.center().x()) * scale_x,
                    (rect.bottom() - frame.center().y()) * scale_y,
                ))
                self.set_subject_draw_mode(False)
            self.update()
            event.accept()
            return
        if event.button() != Qt.MouseButton.LeftButton or self._drag_kind is None:
            super().mouseReleaseEvent(event)
            return
        item_id = self._drag_item_id
        item_kind = self._drag_item_kind
        kind = self._drag_kind
        geometry = self._overlay_geometry()
        values = (
            self._drag_update(event.position(), geometry)
            if geometry is not None
            else self._last_drag_values
        )
        self._drag_kind = None
        self._drag_handle = ""
        self._drag_item_id = None
        self._drag_item_kind = ""
        self._snap_guide_x = None
        self._snap_guide_y = None
        self.releaseMouse()
        click, self._word_click = self._word_click, None
        if (
            click is not None and item_kind == "subtitle" and kind == "move"
            and hypot(event.position().x() - click[1].x(),
                      event.position().y() - click[1].y()) < 4.0
        ):
            # Simple clic (sans glisser) : choisir le mot sous la souris.
            values = {}
            self._pick_subtitle_word(click[0], event.position())
            self.subtitlePositionCommitted.emit(item_id, {})
        if item_id and values:
            if kind == "crop":
                self.cropCommitted.emit(item_id, values)
            elif item_kind == "subtitle":
                self.subtitlePositionCommitted.emit(item_id, values)
            elif item_kind == "title":
                self.titleTransformCommitted.emit(item_id, values)
            else:
                self.transformCommitted.emit(item_id, values)
        self.update()
        event.accept()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and not self._playing:
            title = self._title_at(event.position())
            if title is not None:
                self._title_id = title.id
                self.titleSelected.emit(title.id)
                self.start_title_text_edit(title)
                event.accept()
                return
            hit = self._subtitle_at(event.position())
            if hit is not None:
                cue, _layer = hit
                self._subtitle_id = cue.id
                self.subtitleSelected.emit(cue.id)
                self.subtitleEditRequested.emit(cue.id)
                event.accept()
                return
        super().mouseDoubleClickEvent(event)

    # -- V0.21.2 : modifier le texte d'un titre directement dans l'écran -------------

    def start_title_text_edit(self, title) -> bool:
        """Double-clic sur un titre : une zone de saisie se pose sur le titre.
        Entrée valide (Maj+Entrée = nouvelle ligne), Échap annule, cliquer
        ailleurs valide."""

        from PySide6.QtWidgets import QPlainTextEdit

        geometry = self._title_geometry(title)
        if geometry is None:
            return False
        self.finish_title_text_edit(commit=True)
        canvas = self

        class _Editor(QPlainTextEdit):
            def keyPressEvent(self, event):  # noqa: N802 - Qt
                key = event.key()
                if key == Qt.Key.Key_Escape:
                    canvas.finish_title_text_edit(commit=False)
                    return
                if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not (
                    event.modifiers() & Qt.KeyboardModifier.ShiftModifier
                ):
                    canvas.finish_title_text_edit(commit=True)
                    return
                super().keyPressEvent(event)

            def focusOutEvent(self, event):  # noqa: N802 - Qt
                super().focusOutEvent(event)
                QTimer.singleShot(0, lambda: canvas.finish_title_text_edit(commit=True))

        rect = geometry["polygon"].boundingRect().toAlignedRect()
        editor = _Editor(self)
        editor.setObjectName("titleInlineEditor")
        editor.setPlainText(str(title.text))
        editor.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        editor.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        editor.setStyleSheet(
            "QPlainTextEdit#titleInlineEditor{background:rgba(10,16,28,240);color:white;"
            "border:2px solid #9156f8;border-radius:4px;padding:2px;}")
        lines = max(1, str(title.text).count("\n") + 1)
        font = editor.font()
        font.setPixelSize(int(max(14, min(48, rect.height() / lines * 0.78))))
        editor.setFont(font)
        width = max(rect.width() + 24, 160)
        height = max(rect.height() + 12, editor.fontMetrics().lineSpacing() * lines + 16)
        center = rect.center()
        box = QRect(0, 0, int(width), int(height))
        box.moveCenter(center)
        box = box.intersected(self.rect()) if self.rect().contains(center) else box
        editor.setGeometry(box)
        editor.selectAll()
        editor.show()
        editor.setFocus()
        self._title_text_editor = (title.id, str(title.text), editor)
        return True

    def finish_title_text_edit(self, commit: bool = True) -> None:
        state = getattr(self, "_title_text_editor", None)
        if state is None:
            return
        self._title_text_editor = None
        title_id, original, editor = state
        text = editor.toPlainText()
        editor.hide()
        editor.deleteLater()
        self.setFocus()
        if commit and text.strip() and text != original:
            self.titleTextEdited.emit(title_id, text)

    # -- V0.14.3 : mire « média hors ligne » -----------------------------------------

    def _refresh_offline_media(self, force: bool = False) -> None:
        """Un stat par média, pas plus d'une fois par seconde."""

        import time

        from cuvio.engines.offline_media import offline_media_ids

        now = time.monotonic()
        if not force and now - getattr(self, "_offline_checked_at", 0.0) < 1.0:
            return
        self._offline_checked_at = now
        self._offline_media = offline_media_ids(self._project) if self._project is not None else set()

    def offline_clips_under_playhead(self) -> list:
        from cuvio.engines.offline_media import offline_clips_at

        if self._project is None:
            return []
        self._refresh_offline_media()
        offline = getattr(self, "_offline_media", set())
        if not offline:
            return []
        return offline_clips_at(self._project, self._position_us, offline)

    def _paint_offline_slate(self, painter: QPainter, target) -> None:
        clips = self.offline_clips_under_playhead()
        if not clips or self._project is None:
            return
        timeline = self._project.timeline
        video = [c for c in clips if timeline.is_video_track(c.track)]
        names = []
        for clip in clips:
            media = self._project.media.get(clip.media_id)
            if media is not None and media.filename not in names:
                names.append(media.filename)
        painter.save()
        if video:
            painter.fillRect(target, QColor(30, 28, 36, 235))
            stripe = QPen(QColor("#f5c76b"), 6)
            painter.setPen(stripe)
            painter.drawRect(target.adjusted(3, 3, -3, -3))
            title_font = painter.font()
            title_font.setPointSizeF(max(11.0, min(26.0, target.height() / 22)))
            title_font.setBold(True)
            painter.setFont(title_font)
            painter.setPen(QColor("#f5c76b"))
            upper = target.adjusted(12, 0, -12, -target.height() // 2)
            painter.drawText(upper, int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom),
                             "MÉDIA HORS LIGNE")
            body_font = painter.font()
            body_font.setBold(False)
            body_font.setPointSizeF(max(9.0, title_font.pointSizeF() * 0.55))
            painter.setFont(body_font)
            painter.setPen(QColor("#e8eefb"))
            lower = target.adjusted(12, target.height() // 2 + 8, -12, -12)
            painter.drawText(lower, int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop
                                        | Qt.TextFlag.TextWordWrap),
                             "\n".join(names) + "\n\nFichier › Retrouver les médias manquants…")
        else:
            band = target.adjusted(0, target.height() - 30, 0, 0)
            painter.fillRect(band, QColor(30, 28, 36, 220))
            painter.setPen(QColor("#f5c76b"))
            painter.drawText(band, int(Qt.AlignmentFlag.AlignCenter),
                             "Son hors ligne : " + ", ".join(names))
        painter.restore()

    def _frame_rect(self) -> QRectF | None:
        if self._image is None or self._image.isNull():
            return None
        available = self.rect().adjusted(10, 10, -10, -10).size()
        target = self._image.size().scaled(
            available, Qt.AspectRatioMode.KeepAspectRatio
        )
        return QRectF(
            (self.width() - target.width()) / 2.0,
            (self.height() - target.height()) / 2.0,
            float(target.width()),
            float(target.height()),
        )

    def _selected_clip(self):
        if self._project is None or self._clip_id is None:
            return None
        index = self._project.timeline.clip_index(self._clip_id)
        if index < 0:
            return None
        clip = self._project.timeline.clips[index]
        media = self._project.media.get(clip.media_id)
        if (
            media is None
            or not media.has_video
            or not (
                clip.timeline_start_us
                <= self._position_us
                < clip.timeline_end_us
            )
        ):
            return None
        return clip, media

    def _overlay_geometry(self) -> dict[str, object] | None:
        selected_title = self._selected_title()
        if selected_title is not None:
            return self._title_geometry(selected_title)
        selected_subtitle = self._selected_subtitle()
        if selected_subtitle is not None:
            cue, layer = selected_subtitle
            geometry = self._title_geometry(layer)
            if geometry is not None:
                geometry["kind"] = "subtitle"
                geometry["cue_id"] = cue.id
            return geometry
        selected = self._selected_clip()
        frame = self._frame_rect()
        if selected is None or frame is None or self._project is None:
            return None
        clip, media = selected
        settings = self._project.settings
        if settings.width <= 0 or settings.height <= 0:
            return None
        crop_w, crop_h = cropped_media_size(
            media.width,
            media.height,
            clip.crop_left_percent,
            clip.crop_right_percent,
            clip.crop_top_percent,
            clip.crop_bottom_percent,
        )
        scale_percent = clip.property_value_at("scale_percent", self._position_us)
        media_w, media_h = fitted_size(
            crop_w, crop_h, settings.width, settings.height, scale_percent
        )
        canvas_scale_x = frame.width() / float(settings.width)
        canvas_scale_y = frame.height() / float(settings.height)
        center = QPointF(
            frame.center().x()
            + clip.property_value_at("position_x", self._position_us) * canvas_scale_x,
            frame.center().y()
            + clip.property_value_at("position_y", self._position_us) * canvas_scale_y,
        )
        half_w = media_w * canvas_scale_x / 2.0
        half_h = media_h * canvas_scale_y / 2.0
        rotation = clip.property_value_at("rotation_degrees", self._position_us)
        # V0.13.7 : fond vert retiré -> la boîte entoure le sujet visible, pas
        # toute la vidéo (décalage du sujet par rapport au centre du clip).
        offset_x = offset_y = 0.0
        box_half_w, box_half_h = half_w, half_h
        subject_box = self._subject_box(clip, media) if not self._crop_mode else None
        if subject_box is not None:
            left, top, right, bottom = subject_box
            offset_x = ((left + right) / 2.0 - 0.5) * 2.0 * half_w
            offset_y = ((top + bottom) / 2.0 - 0.5) * 2.0 * half_h
            box_half_w = max(6.0, (right - left) * half_w)
            box_half_h = max(6.0, (bottom - top) * half_h)
        box_center = QPointF(center.x() + offset_x, center.y() + offset_y)
        pivot = self._rotate(box_center, center, rotation)
        corners = [
            self._rotate(QPointF(box_center.x() - box_half_w, box_center.y() - box_half_h), center, rotation),
            self._rotate(QPointF(box_center.x() + box_half_w, box_center.y() - box_half_h), center, rotation),
            self._rotate(QPointF(box_center.x() + box_half_w, box_center.y() + box_half_h), center, rotation),
            self._rotate(QPointF(box_center.x() - box_half_w, box_center.y() + box_half_h), center, rotation),
        ]
        polygon = QPolygonF(corners)
        edge_midpoints = [
            (corners[index] + corners[(index + 1) % 4]) / 2.0
            for index in range(4)
        ]
        top_mid = edge_midpoints[0]
        vector_x = top_mid.x() - pivot.x()
        vector_y = top_mid.y() - pivot.y()
        length = max(1.0, hypot(vector_x, vector_y))
        rotate_handle = QPointF(
            top_mid.x() + vector_x / length * 28.0,
            top_mid.y() + vector_y / length * 28.0,
        )
        return {
            "kind": "clip",
            "item": clip,
            "media": media,
            "frame": frame,
            "center": center,
            "pivot": pivot,
            "corners": corners,
            "edges": edge_midpoints,
            "polygon": polygon,
            "rotate": rotate_handle,
            "canvas_scale_x": canvas_scale_x,
            "canvas_scale_y": canvas_scale_y,
            "width": max(1.0, media_w * canvas_scale_x),
            "height": max(1.0, media_h * canvas_scale_y),
            "rotation": float(rotation),
        }

    def _subject_box(self, clip, media):
        """Boîte du sujet d'un clip en fond vert (fractions du clip rogné), ou
        ``None`` : pas de fond vert, calcul en cours ou rien de visible."""

        if not clip.chroma_enabled or getattr(media, "is_image", False):
            return None
        from cuvio.services.subject_bounds import (
            cached_bounds, crop_to_clip, request_bounds,
        )

        bounds = cached_bounds(clip, media)
        if bounds is None:
            request_bounds(clip, media, done=self._subjectBoundsReady.emit)
            return None
        return crop_to_clip(bounds, clip)

    def _selected_title(self):
        if self._project is None or self._title_id is None:
            return None
        index = self._project.timeline.title_clip_index(self._title_id)
        if index < 0:
            return None
        title = self._project.timeline.title_clips[index]
        if not (
            title.text
            and self._project.timeline.is_video_enabled(title.track)
            and title.timeline_start_us <= self._position_us < title.timeline_end_us
        ):
            return None
        return title

    def _selected_subtitle(self):
        if self._project is None or self._subtitle_id is None:
            return None
        if not (
            self._project.subtitle_track.burn_in
            and self._project.subtitle_track.visible
        ):
            return None
        cue = next(
            (
                cue for cue in self._project.subtitles
                if cue.id == self._subtitle_id
                and cue.start_us <= self._position_us < cue.end_us
            ),
            None,
        )
        if cue is None:
            return None
        return cue, subtitle_title_layer(self._subtitle_project(), cue)

    def _active_titles(self):
        if self._project is None:
            return []
        return [
            title for title in self._project.timeline.sorted_title_clips()
            if title.text
            and self._project.timeline.is_video_enabled(title.track)
            and title.timeline_start_us <= self._position_us < title.timeline_end_us
        ]

    def _active_subtitles(self):
        if self._project is None:
            return []
        return list(active_subtitle_titles(self._subtitle_project(), self._position_us))

    def _subtitle_project(self):
        """Le projet sur une toile à la taille de l'aperçu (V0.13.5) : les
        sous-titres du lecteur sont dessinés directement à la bonne taille."""

        # Deux fois la taille affichée : le texte reste net et placé au pixel
        # près, pour 4 à 7 fois moins de pixels qu'en 4K.
        scale = _preview_scale(min(1.0, self._subtitle_preview_scale() * 2.0))
        project = self._project
        if project is None:
            return None
        # V0.13.8 : la même vue sert tant que la toile ne change pas (elle était
        # refaite 4 fois par image).
        settings = project.settings
        key = (id(project), settings.width, settings.height, settings.fps_numerator,
               settings.fps_denominator, scale)
        memo = self._subtitle_view_memo
        if memo is not None and memo[0] == key:
            return memo[1]
        view = preview_subtitle_project(project, scale)
        self._subtitle_view_memo = (key, view)
        return view

    def _settings_for(self, title):
        if str(getattr(title, "id", "")).startswith(SUBTITLE_LAYER_ID_PREFIX):
            view = self._subtitle_project()
            if view is not None:
                return view.settings
        return self._project.settings

    def _title_image(
        self, title
    ) -> tuple[QImage, QRect, float, int, int, int, int] | None:
        if self._project is None:
            return None
        cache = shared_title_texture_cache()
        subtitle = str(getattr(title, "id", "")).startswith(SUBTITLE_LAYER_ID_PREFIX)
        # V0.13.5 : la couche d'un sous-titre est déjà à la taille de l'aperçu.
        scale = 1.0
        settings = self._settings_for(title)
        if subtitle and self._playing:
            self._subtitle_painted += 1
        cache_key = self._entry_key(cache.key_for(title, settings), scale)
        cached = self._title_images.get(cache_key)
        if cached is not None:
            if subtitle:
                self._remember_subtitle_image(title, cached)
            return cached
        if subtitle:
            with self._subtitle_warm_lock:
                ready = self._subtitle_ready.pop(cache_key, None)
            if ready is not None:
                self._store_title_image(cache_key, ready)
                self._remember_subtitle_image(title, ready)
                return ready
            if self._playing:
                # Never render or decode a caption on the UI thread during
                # playback: a first 4K caption used to block the paint for
                # ~500 ms.  It appears as soon as the worker has it ready.
                # V0.13.9 : au plus toutes les 150 ms (5 ms par appel, à
                # chaque image tant que le sous-titre n'était pas prêt).
                self._throttled_subtitle_warmup()
                self._subtitle_fallbacks += 1
                last = self._subtitle_last_image.get(subtitle_cue_id(title.id) or "")
                if last is not None:
                    return last
                # V0.4.9.9: nothing shown yet for this caption (it used to stay
                # invisible). If its image already exists on disk, decoding it
                # here costs a few milliseconds: better than no caption.
                try:
                    descriptor = cache.peek(title, settings)
                except (TitleTextureError, OSError, RuntimeError):
                    descriptor = None
                if descriptor is None:
                    descriptor = self._any_ready_state(title, cache)
                if descriptor is None:
                    return None
                entry = _decode_texture_entry(descriptor, scale)
                if entry is not None:
                    self._store_title_image(cache_key, entry)
                    self._remember_subtitle_image(title, entry)
                return entry
        if not subtitle and self._async_titles():
            return self._title_image_async(cache, title, settings, cache_key)
        try:
            descriptor = cache.descriptor(title, settings)
        except (TitleTextureError, OSError, RuntimeError):
            return None
        if subtitle:
            entry = _decode_texture_entry(descriptor, scale)
            if entry is None:
                return None
            self._store_title_image(cache_key, entry)
            self._remember_subtitle_image(title, entry)
            return entry
        image = QImage(str(descriptor.path))
        if image.isNull():
            return None
        # PNG textures load as straight-alpha ARGB32.  Drawing that format
        # with a scaling transform makes Qt convert every source pixel on every
        # paint; the premultiplied format is the raster engine's native path
        # (~3x faster per title, and up to 9 draws when directional blur is on).
        image = image.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
        frame_count = max(1, descriptor.frame_count)
        atlas_columns = max(1, descriptor.atlas_columns)
        cell_width = max(1, descriptor.width)
        cell_height = max(1, descriptor.height)
        final_index = frame_count - 1
        final_cell = image.copy(
            QRect(
                (final_index % atlas_columns) * cell_width,
                (final_index // atlas_columns) * cell_height,
                cell_width,
                cell_height,
            )
        )
        try:
            alpha = QBitmap.fromImage(final_cell.createAlphaMask())
            bounds = QRegion(alpha).boundingRect()
        except (TypeError, RuntimeError):
            bounds = final_cell.rect()
        if bounds.isEmpty():
            bounds = final_cell.rect()
        entry = (
            image,
            bounds,
            max(1.0, descriptor.raster_scale),
            frame_count,
            atlas_columns,
            cell_width,
            cell_height,
        )
        self._store_title_image(descriptor.key, entry)
        self.__dict__.setdefault("_title_last", {})[str(getattr(title, "id", ""))] = entry
        return entry

    # -- V1.5.0 : titres préparés hors de l'interface ------------------------------------
    # Changer le style d'un titre rendait sa texture (et toutes ses images
    # animées) sur le fil de l'interface : 0,5 s de gel chez Clément à chaque
    # préréglage. L'écran garde l'image précédente du titre le temps du rendu.

    def _async_titles(self) -> bool:
        return self.isVisible() and os.environ.get("CUVIO_SYNC_TITLES") != "1"

    def _title_pool(self):
        pool = self.__dict__.get("_title_executor")
        if pool is None:
            from concurrent.futures import ThreadPoolExecutor

            pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="cuvio-title-render")
            self._title_executor = pool
            self._titleTextureReady.connect(self._on_title_texture_ready)
        return pool

    def _title_image_async(self, cache, title, settings, cache_key: str):
        jobs = self.__dict__.setdefault("_title_jobs", {})
        title_id = str(getattr(title, "id", ""))
        if cache_key not in jobs:
            import copy

            snapshot = copy.deepcopy(title)
            future = self._title_pool().submit(_render_title_entry, cache, snapshot, settings)
            jobs[cache_key] = future

            def done(finished, key=cache_key, owner=title_id) -> None:
                try:
                    self._titleTextureReady.emit(key, owner, finished)
                except RuntimeError:  # écran fermé entre-temps
                    pass

            future.add_done_callback(done)
        return self.__dict__.get("_title_last", {}).get(title_id)

    def _wait_title_image(self, title):
        """Clic sur un titre pas encore affiché : on attend son rendu (geste voulu)."""

        jobs = self.__dict__.get("_title_jobs") or {}
        if not jobs or self._project is None:
            return None
        try:
            cache = shared_title_texture_cache()
            key = self._entry_key(cache.key_for(title, self._settings_for(title)), 1.0)
        except Exception:  # noqa: BLE001
            return None
        future = jobs.get(key)
        if future is None:
            return None
        try:
            future.result(timeout=15)
        except Exception:  # noqa: BLE001
            return None
        self._on_title_texture_ready(key, str(getattr(title, "id", "")), future)
        return self._title_images.get(key)

    def _on_title_texture_ready(self, key: str, title_id: str, future) -> None:
        self.__dict__.setdefault("_title_jobs", {}).pop(key, None)
        try:
            entry = future.result()
        except Exception:  # noqa: BLE001 - titre illisible : rien à afficher
            entry = None
        if entry is None:
            return
        self._store_title_image(key, entry)
        self.__dict__.setdefault("_title_last", {})[title_id] = entry
        self.update()

    def _any_ready_state(self, title, cache):
        """Another image of the same caption already on disk (V0.4.9.9): its
        exact word state is still being prepared, but the caption shows."""

        cue_id = subtitle_cue_id(str(getattr(title, "id", ""))) or ""
        cue = next((c for c in self._project.subtitles if c.id == cue_id), None)
        if cue is None:
            return None
        from cuvio.engines.subtitle_render import subtitle_cue_layers

        view = self._subtitle_project()
        try:
            layers = subtitle_cue_layers(view, cue)
        except Exception:  # noqa: BLE001
            return None
        before = [l for l in layers if l.timeline_start_us <= self._position_us]
        after = [l for l in layers if l.timeline_start_us > self._position_us]
        for layer in [*reversed(before), *after]:
            try:
                descriptor = cache.peek(layer, view.settings)
            except (TitleTextureError, OSError, RuntimeError):
                descriptor = None
            if descriptor is not None:
                return descriptor
        return None

    @staticmethod
    def _entry_key(cache_key: str, scale: float) -> str:
        return cache_key if scale >= 0.999 else f"{cache_key}@{scale:g}"

    def _subtitle_preview_scale(self) -> float:
        """Size of caption images actually needed by this monitor."""

        if self._project is None:
            return 1.0
        frame = self._frame_rect()
        if frame is None:
            return 1.0
        try:
            ratio = float(self.devicePixelRatioF())
        except Exception:  # noqa: BLE001
            ratio = 1.0
        width = max(1.0, float(self._project.settings.width))
        height = max(1.0, float(self._project.settings.height))
        needed = max(frame.width() / width, frame.height() / height) * ratio * 1.15
        return _preview_scale(needed)

    def _store_title_image(self, key: str, entry: tuple) -> None:
        image = entry[0]
        new_pixels = image.width() * image.height()
        cached_pixels = sum(
            value[0].width() * value[0].height()
            for value in self._title_images.values()
        )
        while self._title_images and (
            len(self._title_images) >= 64
            or cached_pixels + new_pixels > MAX_MONITOR_TITLE_CACHE_PIXELS
        ):
            oldest = next(iter(self._title_images))
            evicted = self._title_images.pop(oldest)
            cached_pixels -= evicted[0].width() * evicted[0].height()
        self._title_images[key] = entry

    def _remember_subtitle_image(self, title, entry) -> None:
        cue_id = subtitle_cue_id(title.id) or ""
        self._subtitle_last_image[cue_id] = entry
        while len(self._subtitle_last_image) > 4:
            self._subtitle_last_image.pop(next(iter(self._subtitle_last_image)))

    def _warm_title_images(self) -> None:
        """Materialise title textures while the editing context is updated.

        Previously the first texture was rendered and its alpha mask calculated
        from ``paintEvent`` at the exact title in-point.  A measured 141 ms UI
        stall then made live video fall behind audio.  Keeping the same shared
        cache but warming it before Play removes all file/render work from the
        frame paint path.
        """
        if self._project is None:
            self._title_warm_signature = ()
            return
        cache = shared_title_texture_cache()
        titles = list(self._project.timeline.sorted_title_clips())
        subtitle_layers = list(
            nearby_subtitle_titles(self._subtitle_project(), self._position_us, limit=2)
        )
        layers = [title for title in titles if title.text] + subtitle_layers
        signature = tuple(
            cache.key_for(layer, self._settings_for(layer)) for layer in layers
        )
        if signature == self._title_warm_signature:
            return
        self._title_warm_signature = signature
        valid_keys = set(signature)
        self._title_images = {
            key: value for key, value in self._title_images.items()
            if key in valid_keys
        }
        for layer in layers:
            self._title_image(layer)

    def _refresh_full_subtitle_warmup(self) -> None:
        """Queue every cue for background rendering when subtitles change.

        Cheap signature (no rendering, no hashing of textures) so it can run
        on each context update.  The textures land in the shared disk cache,
        so the first playback after a transcription or a style change no
        longer renders 4K captions while the video plays.
        """

        project = self._project
        if project is None:
            self._subtitle_full_signature = None
            self._subtitle_full_layers = ()
            return
        track = project.subtitle_track
        if not (track.burn_in and track.visible) or not project.subtitles:
            self._subtitle_full_signature = None
            self._subtitle_full_layers = ()
            return
        try:
            style_key = repr(sorted(track.style.to_dict().items()))
        except Exception:  # noqa: BLE001
            style_key = repr(track.style)
        signature = (
            project.settings.width,
            # V0.13.5 : la taille de l'aperçu choisit la toile des sous-titres.
            (project.settings.height, self._subtitle_preview_scale()),
            project.settings.fps_numerator,
            project.settings.fps_denominator,
            # The window ahead of the playhead moves every 45 s (V0.4.8.5).
            self._position_us // 45_000_000,
            style_key,
            track.position_y_percent,
            track.word_effect,
            repr(sorted((track.style_parameters or {}).items())),
            tuple(
                (cue.id, cue.text, cue.start_us, cue.end_us, len(cue.words),
                 repr(sorted(cue.look.items())) if cue.look else "")
                for cue in project.subtitles
            ),
        )
        if signature == self._subtitle_full_signature:
            return
        previous = self._subtitle_full_signature
        self._subtitle_full_signature = signature
        if previous is not None and (previous[:4] + previous[5:]) != (signature[:4] + signature[5:]):
            # Style or captions changed (V0.4.9.8): the « previous image »
            # fallback must not show the former look while the new one renders.
            with self._subtitle_warm_lock:
                self._subtitle_last_image.clear()
                self._subtitle_ready.clear()
        # Thousands of captions: prepare the next ones (≈ 1–3 minutes) rather
        # than the whole project, which blocked the interface for seconds and
        # overflowed the disk cache (V0.4.8.5).
        # V0.13.9 : calculées par le fil de préparation, plus par l'interface
        # (jusqu'à 1 s par changement de style, et toutes les 45 s en lecture).
        self._subtitle_full_layers = _FarSubtitleWindow(
            self._subtitle_project(), self._position_us, MAX_WARM_SUBTITLE_LAYERS
        )
        self._subtitle_async_signature = ()

    def _queue_subtitle_texture_warmup(self) -> None:
        """Prepare upcoming native caption textures without delaying playback."""

        if self._project is None:
            return
        # 24 (was 10, V0.4.9.7): the images are now reduced to the monitor
        # size, so a whole second of word states fits in memory.
        # V0.13.5 : au moins les 3 prochaines secondes (Typewriter : jusqu'à
        # 32 images par sous-titre), dans la limite de 96 images.
        view = self._subtitle_project()
        layers = nearby_subtitle_titles(view, self._position_us, limit=NEAR_WARM_SUBTITLE_MAX)
        horizon = self._position_us + NEAR_WARM_SUBTITLE_US
        layers = tuple(
            layer for index, layer in enumerate(layers)
            if index < NEAR_WARM_SUBTITLE_LAYERS or layer.timeline_start_us < horizon
        )
        # V0.5.0: plus the first image of the next captions, prepared before
        # the later word states of the current one.
        from cuvio.engines.subtitle_render import upcoming_first_layers

        known = {layer.id for layer in layers}
        extra = tuple(
            layer for layer in upcoming_first_layers(view, self._position_us, cues=4)
            if layer.id not in known
        )
        if extra:
            first = tuple(_first_states_first(layers))
            cue_count = len({subtitle_cue_id(str(l.id)) for l in layers})
            layers = first[:cue_count] + extra + first[cue_count:]
        if not layers and not bool(self._subtitle_full_layers):
            return
        cache = shared_title_texture_cache()
        scale = 1.0   # V0.13.5 : couches déjà à la taille de l'aperçu
        near_keys = tuple(
            self._entry_key(cache.key_for(layer, view.settings), scale)
            for layer in layers
        )
        signature = near_keys + (id(self._subtitle_full_layers), scale)
        if signature == self._subtitle_async_signature:
            return
        self._subtitle_async_signature = signature
        wanted = set(near_keys)
        with self._subtitle_warm_lock:
            # A seek must not leave old images blocking the new window.
            self._subtitle_ready = {
                key: value for key, value in self._subtitle_ready.items() if key in wanted
            }
        payload = (
            layers,
            self._subtitle_full_layers,
            deepcopy(view.settings),
            scale,
            bool(self._playing),
        )
        with self._subtitle_warm_lock:
            # Keep only the most recent playhead window. The current worker
            # finishes its one small batch, then consumes this latest request.
            self._subtitle_warm_pending = payload
            if (
                self._subtitle_warm_thread is not None
                and self._subtitle_warm_thread.is_alive()
            ):
                return
            self._subtitle_warm_thread = threading.Thread(
                target=self._subtitle_texture_warm_loop,
                name="cuvio-subtitle-warm",
                daemon=True,
            )
            self._subtitle_warm_thread.start()

    def _subtitle_texture_warm_loop(self) -> None:
        cache = shared_title_texture_cache()
        while True:
            with self._subtitle_warm_lock:
                pending = self._subtitle_warm_pending
                self._subtitle_warm_pending = None
                if pending is None:
                    self._subtitle_warm_thread = None
                    return
            near, every, settings, scale, playing = pending
            # 0) Render the missing images of the window in parallel, first
            # image of each caption first (V0.4.9.9).
            futures = {}
            pool = _render_pool()
            for layer in _first_states_first(near):
                try:
                    if cache.peek(layer, settings) is None:
                        futures[id(layer)] = pool.submit(_timed_descriptor, cache, layer, settings)
                except (TitleTextureError, OSError, RuntimeError):
                    continue
            # 1) The playhead window: rendered AND decoded, ready to paint.
            for layer in near:
                with self._subtitle_warm_lock:
                    if self._subtitle_warm_pending is not None:
                        break  # the playhead moved: serve the new window first
                try:
                    key = self._entry_key(cache.key_for(layer, settings), scale)
                    with self._subtitle_warm_lock:
                        if key in self._subtitle_ready or key in self._title_images:
                            continue
                    future = futures.get(id(layer))
                    descriptor = (
                        future.result() if future is not None
                        else cache.descriptor(layer, settings)
                    )
                    entry = _decode_texture_entry(descriptor, scale)
                except Exception:  # noqa: BLE001 - never stop the warm-up thread
                    continue
                if entry is None:
                    continue
                with self._subtitle_warm_lock:
                    # Keep the nearest states: later ones are decoded when the
                    # playhead comes closer (evicting the first ones made the
                    # caption jump back to an older image).
                    pixels = sum(
                        value[0].width() * value[0].height()
                        for value in self._subtitle_ready.values()
                    )
                    if (
                        len(self._subtitle_ready) < MAX_READY_SUBTITLE_IMAGES
                        and pixels + entry[0].width() * entry[0].height()
                        <= MAX_READY_SUBTITLE_PIXELS
                    ):
                        self._subtitle_ready[key] = entry
                # Let the interface paint between two caption renders.
                time.sleep(0.002 if playing else 0)
            # 2) Every other cue: rendered to the disk cache only.  A newer
            # playhead window interrupts this pass (it is resumed next time;
            # already rendered cues are skipped instantly).
            # V0.13.9 : jamais pendant la lecture : trois dessins en parallèle
            # privaient le son et l'image du processeur (diagnostic du
            # 2026-11-09 : 13 s d'image figée après un changement de style).
            batch = []
            if playing:
                far = ()
            else:
                try:
                    far = _first_states_first(
                        every.layers() if isinstance(every, _FarSubtitleWindow) else every)
                except Exception:  # noqa: BLE001 - projet modifié pendant le calcul
                    far = ()
            for layer in far:
                with self._subtitle_warm_lock:
                    if self._subtitle_warm_pending is not None:
                        break
                try:
                    if cache.peek(layer, settings) is None:
                        batch.append(pool.submit(_timed_descriptor, cache, layer, settings))
                except (TitleTextureError, OSError, RuntimeError):
                    continue
                if len(batch) >= 3:
                    # Three renders at a time, then check the playhead again.
                    for future in batch:
                        try:
                            future.result()
                        except Exception:  # noqa: BLE001 - a failed caption is logged on paint
                            pass
                    batch = []
                    if playing:
                        time.sleep(0.004)  # yield to the video (V0.4.9.7)
            for future in batch:
                try:
                    future.result()
                except Exception:  # noqa: BLE001
                    pass

    def _title_geometry(self, title) -> dict[str, object] | None:
        frame = self._frame_rect()
        loaded = self._title_image(title)
        if loaded is None:
            loaded = self._wait_title_image(title)
        if frame is None or self._project is None or loaded is None:
            return None
        (
            image,
            bounds,
            raster_scale,
            texture_frame_count,
            atlas_columns,
            cell_width,
            cell_height,
        ) = loaded
        settings = self._settings_for(title)
        values = effective_title_values(
            title,
            self._position_us,
            settings.fps_numerator,
            settings.fps_denominator,
            settings.width,
            settings.height,
        )
        canvas_scale_x = frame.width() / max(1.0, float(settings.width))
        canvas_scale_y = frame.height() / max(1.0, float(settings.height))
        uniform_scale = (
            values["scale_percent"]
            / 100.0
            / raster_scale
        )
        stretch_x = values["scale_x_percent"] / 100.0
        stretch_y = values["scale_y_percent"] / 100.0
        full_w = cell_width * canvas_scale_x * uniform_scale * stretch_x
        full_h = cell_height * canvas_scale_y * uniform_scale * stretch_y
        center = QPointF(
            frame.center().x()
            + values["position_x"] * canvas_scale_x,
            frame.center().y()
            + values["position_y"] * canvas_scale_y,
        )
        crop_left = values["crop_left_percent"]
        crop_right = values["crop_right_percent"]
        crop_left = max(0.0, min(99.0, crop_left))
        crop_right = max(0.0, min(99.0 - crop_left, crop_right))
        source_left = cell_width * crop_left / 100.0
        source_right = cell_width * (1.0 - crop_right / 100.0)
        texture_frame = title_animation_texture_frame(
            title,
            self._position_us,
            settings.fps_numerator,
            settings.fps_denominator,
            texture_frame_count,
        )
        cell_x = (texture_frame % atlas_columns) * cell_width
        cell_y = (texture_frame // atlas_columns) * cell_height
        source_rect = QRectF(
            cell_x + source_left,
            float(cell_y),
            max(1.0, source_right - source_left),
            float(cell_height),
        )
        destination_rect = QRectF(
            -full_w / 2.0 + full_w * crop_left / 100.0,
            -full_h / 2.0,
            max(1.0, full_w * (100.0 - crop_left - crop_right) / 100.0),
            full_h,
        )
        visible_left = max(float(bounds.left()), source_left)
        visible_right = min(float(bounds.right() + 1), source_right)
        left = center.x() - full_w / 2.0 + visible_left / cell_width * full_w
        top = center.y() - full_h / 2.0 + bounds.top() / cell_height * full_h
        right = center.x() - full_w / 2.0 + max(visible_left + 1.0, visible_right) / cell_width * full_w
        bottom = center.y() - full_h / 2.0 + (bounds.bottom() + 1) / cell_height * full_h
        rotation = values["rotation_degrees"]
        corners = [
            self._rotate(QPointF(left, top), center, rotation),
            self._rotate(QPointF(right, top), center, rotation),
            self._rotate(QPointF(right, bottom), center, rotation),
            self._rotate(QPointF(left, bottom), center, rotation),
        ]
        edges = [
            (corners[index] + corners[(index + 1) % 4]) / 2.0
            for index in range(4)
        ]
        top_mid = edges[0]
        vx, vy = top_mid.x() - center.x(), top_mid.y() - center.y()
        length = max(1.0, hypot(vx, vy))
        rotate_handle = QPointF(
            top_mid.x() + vx / length * 28.0,
            top_mid.y() + vy / length * 28.0,
        )
        return {
            "kind": "title", "item": title, "frame": frame,
            "center": center, "corners": corners, "edges": edges,
            "polygon": QPolygonF(corners), "rotate": rotate_handle,
            "canvas_scale_x": canvas_scale_x, "canvas_scale_y": canvas_scale_y,
            "width": max(1.0, right - left), "height": max(1.0, bottom - top),
            "rotation": float(rotation), "image": image,
            "full_width": full_w, "full_height": full_h,
            "source_rect": source_rect, "destination_rect": destination_rect,
            "effective_values": values,
        }

    def _paint_title_layers(self, painter: QPainter) -> None:
        frame = self._frame_rect()
        if frame is None:
            return
        painter.save()
        painter.setClipRect(frame)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        # Subtitles deliberately paint above ordinary graphic titles, matching
        # the export graph's final dedicated subtitle layer.
        titles = list(self._active_titles())
        behind = [title for title in titles if getattr(title, "behind_subject", False)]
        if behind:
            self._paint_behind_titles(painter, frame, behind)
        for title in [*(t for t in titles if t not in behind), *self._active_subtitles()]:
            self._paint_one_title(painter, title)
        painter.restore()

    def _paint_behind_titles(self, painter: QPainter, frame: QRectF, titles) -> None:
        """V0.12.2 : titres dessinés à travers la visibilité (alpha de l'image)."""

        visibility = None
        if self._image is not None and self._image.format() == QImage.Format.Format_RGBX8888:
            visibility = QImage(self._frame_data, self._image.width(),
                                self._image.height(), self._image.bytesPerLine(),
                                QImage.Format.Format_RGBA8888)
        if visibility is None:
            for title in titles:
                self._paint_one_title(painter, title)
            return
        size = frame.size().toSize()
        if size.width() < 1 or size.height() < 1:
            return
        layer = QImage(size, QImage.Format.Format_ARGB32_Premultiplied)
        layer.fill(Qt.GlobalColor.transparent)
        layer_painter = QPainter(layer)
        layer_painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        layer_painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        layer_painter.translate(-frame.left(), -frame.top())
        for title in titles:
            self._paint_one_title(layer_painter, title)
        layer_painter.resetTransform()
        layer_painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
        layer_painter.drawImage(QRectF(0.0, 0.0, float(size.width()), float(size.height())),
                                visibility)
        layer_painter.end()
        painter.drawImage(frame.topLeft(), layer)

    def _paint_one_title(self, painter: QPainter, title) -> None:
        if title is not None:
            geometry = self._title_geometry(title)
            if geometry is None:
                return
            painter.save()
            values = geometry["effective_values"]
            opacity = float(values["opacity_percent"]) / 100.0
            center: QPointF = geometry["center"]
            painter.translate(center)
            painter.rotate(float(geometry["rotation"]))
            destination: QRectF = geometry["destination_rect"]
            source: QRectF = geometry["source_rect"]
            blur = float(values["directional_blur_px"])
            angle = radians(
                float(values["directional_blur_angle_degrees"])
            )
            blur_screen = blur * (
                float(geometry["canvas_scale_x"])
                + float(geometry["canvas_scale_y"])
            ) / 2.0
            sample_count = 1 if blur_screen < 0.25 else min(9, max(3, int(blur_screen / 3) * 2 + 1))
            painter.setOpacity(opacity / sample_count)
            for index in range(sample_count):
                ratio = 0.0 if sample_count == 1 else index / (sample_count - 1) - 0.5
                offset = blur_screen * ratio
                painter.drawImage(
                    destination.translated(cos(angle) * offset, sin(angle) * offset),
                    geometry["image"],
                    source,
                )
            painter.restore()

    def _paint_title_guides(self, painter: QPainter) -> None:
        if not self._guides_enabled or self._project is None:
            return
        if not (
            self._text_tool_active
            or self._selected_title() is not None
            or self._selected_subtitle() is not None
            or self._drag_item_kind == "title"
            or self._drag_item_kind == "subtitle"
        ):
            return
        frame = self._frame_rect()
        if frame is None:
            return
        painter.save()
        painter.setClipRect(frame)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        safe_pen = QPen(QColor(255, 255, 255, 78), 1.0, Qt.PenStyle.DashLine)
        painter.setPen(safe_pen)
        action_safe = frame.adjusted(
            frame.width() * 0.05,
            frame.height() * 0.05,
            -frame.width() * 0.05,
            -frame.height() * 0.05,
        )
        title_safe = frame.adjusted(
            frame.width() * 0.10,
            frame.height() * 0.10,
            -frame.width() * 0.10,
            -frame.height() * 0.10,
        )
        painter.drawRect(action_safe)
        painter.drawRect(title_safe)
        center_pen = QPen(QColor(162, 112, 249, 105), 1.0, Qt.PenStyle.DotLine)
        painter.setPen(center_pen)
        painter.drawLine(
            QPointF(frame.center().x(), frame.top()),
            QPointF(frame.center().x(), frame.bottom()),
        )
        painter.drawLine(
            QPointF(frame.left(), frame.center().y()),
            QPointF(frame.right(), frame.center().y()),
        )
        settings = self._project.settings
        scale_x = frame.width() / max(1.0, float(settings.width))
        scale_y = frame.height() / max(1.0, float(settings.height))
        snap_pen = QPen(QColor("#f2c94c"), 1.8)
        painter.setPen(snap_pen)
        if self._snap_guide_x is not None:
            x = frame.center().x() + self._snap_guide_x * scale_x
            painter.drawLine(QPointF(x, frame.top()), QPointF(x, frame.bottom()))
        if self._snap_guide_y is not None:
            y = frame.center().y() + self._snap_guide_y * scale_y
            painter.drawLine(QPointF(frame.left(), y), QPointF(frame.right(), y))
        painter.restore()

    def _title_at(self, point: QPointF):
        for title in reversed(self._active_titles()):
            geometry = self._title_geometry(title)
            if geometry is not None and geometry["polygon"].containsPoint(
                point, Qt.FillRule.OddEvenFill
            ):
                return title
        return None

    def _subtitle_at(self, point: QPointF):
        if self._project is None:
            return None
        active = {
            subtitle_cue_id(layer.id): layer for layer in self._active_subtitles()
        }
        for cue in reversed(self._project.subtitles):
            layer = active.get(cue.id)
            if layer is None:
                continue
            geometry = self._title_geometry(layer)
            if geometry is not None and geometry["polygon"].containsPoint(
                point, Qt.FillRule.OddEvenFill
            ):
                return cue, layer
        return None

    def _geometry_contains(self, point: QPointF, geometry: dict[str, object]) -> bool:
        return bool(
            self._hit_handle(point, geometry)
            or geometry["polygon"].containsPoint(point, Qt.FillRule.OddEvenFill)
        )

    def _mask_fractions(self, rect: QRectF):
        """Rectangle dessiné (widget) -> zone en fraction de l'image du clip."""

        geometry = self._overlay_geometry()
        if geometry is None or geometry.get("kind") != "clip":
            return None
        center: QPointF = geometry["center"]
        rotation = float(geometry["rotation"])
        width, height = float(geometry["width"]), float(geometry["height"])
        points = [
            self._rotate(corner, center, -rotation)
            for corner in (rect.topLeft(), rect.topRight(), rect.bottomRight(), rect.bottomLeft())
        ]
        xs = [(p.x() - center.x() + width / 2.0) / width for p in points]
        ys = [(p.y() - center.y() + height / 2.0) / height for p in points]
        return (min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))

    def _paint_mask_outlines(self, painter: QPainter, geometry: dict[str, object]) -> None:
        clip = geometry.get("item")
        masks = list(getattr(clip, "masks", []) or [])
        if not masks:
            return
        width, height = float(geometry["width"]), float(geometry["height"])
        painter.save()
        painter.translate(geometry["center"])
        painter.rotate(float(geometry["rotation"]))
        for mask in masks:
            colour = QColor("#ff5d5d" if mask.mode == "subtract" else "#ffb03a")
            painter.setPen(QPen(colour, 1.6, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            mx, my, mw, mh = self._mask_area(mask)
            area = QRectF(
                -width / 2.0 + mx * width, -height / 2.0 + my * height,
                mw * width, mh * height,
            )
            if mask.shape == "ellipse":
                painter.drawEllipse(area)
            elif mask.shape == "rounded":
                radius = min(area.width(), area.height()) * 0.25
                painter.drawRoundedRect(area, radius, radius)
            else:
                painter.drawRect(area)
            if self._mask_edit:
                # Poignées : on attrape le masque, pas le clip.
                painter.setPen(QPen(QColor("#100d19"), 1.0))
                painter.setBrush(colour)
                for corner in (area.topLeft(), area.topRight(),
                               area.bottomRight(), area.bottomLeft()):
                    painter.drawEllipse(corner, 4.5, 4.5)
                painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.restore()

    def _paint_transform_overlay(self, painter: QPainter) -> None:
        geometry = self._overlay_geometry()
        if geometry is None:
            return
        if geometry.get("kind") == "clip":
            self._paint_mask_outlines(painter, geometry)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        color = QColor(
            "#f2c94c" if self._crop_mode and geometry.get("kind") == "clip"
            else "#9156f8"
        )
        painter.setPen(QPen(color, 2.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPolygon(geometry["polygon"])
        if geometry.get("kind") == "subtitle":
            painter.setBrush(color)
            painter.setPen(QPen(QColor("#100d19"), 1.0))
            for handle in geometry["corners"]:
                painter.drawRect(QRectF(handle.x() - 4, handle.y() - 4, 8, 8))
            self._paint_subtitle_word(painter, geometry)
            return
        handles = list(geometry["corners"])
        if self._crop_mode and geometry.get("kind") == "clip":
            handles.extend(geometry["edges"])
        else:
            top_mid = geometry["edges"][0]
            painter.drawLine(top_mid, geometry["rotate"])
            handles.append(geometry["rotate"])
        painter.setBrush(color)
        painter.setPen(QPen(QColor("#100d19"), 1.0))
        for handle in handles:
            painter.drawRect(QRectF(handle.x() - 4, handle.y() - 4, 8, 8))

    # -- V0.13.9 : retours à la ligne choisis dans le lecteur -----------------

    def _cue(self, cue_id: str):
        if self._project is None:
            return None
        return next((cue for cue in self._project.subtitles if cue.id == str(cue_id)), None)

    def _subtitle_word_targets(self, cue_id: str):
        """Contour (dans le lecteur) de chaque mot du sous-titre, dans l'ordre du
        texte, mesuré sur sa dernière image (tous les mots visibles), ou ``None``."""

        from cuvio.engines.subtitle_render import subtitle_cue_layers
        from cuvio.services.subtitle_word_render import subtitle_word_boxes

        cue = self._cue(cue_id)
        view = self._subtitle_project()
        if cue is None or view is None:
            return None
        layers = subtitle_cue_layers(view, cue)
        if not layers:
            return None
        layer = layers[-1]
        loaded = self._title_image(layer)
        geometry = self._title_geometry(layer)
        if loaded is None or geometry is None:
            return None
        center: QPointF = geometry["center"]
        key = (cue.id, cue.text, layer.id, round(center.x(), 1), round(center.y(), 1),
               round(float(geometry["width"]), 1), round(float(geometry["height"]), 1))
        memo = self._word_targets_memo
        if memo is not None and memo[0] == key:
            return memo[1]
        targets = None
        lines = None
        try:
            found = subtitle_word_boxes(shared_title_texture_cache().renderer, layer, view.settings)
        except Exception:  # noqa: BLE001 - le choix d'un mot n'empêche jamais l'édition
            found = None
        if found is not None and len(found[2]) == len(cue.text.split()):
            texture_w, texture_h, boxes = found
            from cuvio.core.subtitle_lines import lines_from_boxes

            lines = lines_from_boxes(boxes)
            cell_w, cell_h = float(loaded[5]), float(loaded[6])
            source: QRectF = geometry["source_rect"]
            destination: QRectF = geometry["destination_rect"]
            rotation = float(geometry["rotation"])
            sx = cell_w / max(1.0, float(texture_w))
            sy = cell_h / max(1.0, float(texture_h))

            def mapped(x: float, y: float) -> QPointF:
                # Pixel de la texture -> pixel de la cellule -> lecteur (les
                # sous-titres ne sont jamais rognés : la source part du bord
                # gauche de la cellule).
                local = QPointF(
                    destination.left() + x * sx * destination.width() / max(1.0, source.width()),
                    destination.top() + y * sy * destination.height() / max(1.0, source.height()),
                )
                return self._rotate(center + local, center, rotation)

            targets = []
            for x0, y0, x1, y1 in boxes:
                pad = 3.0
                targets.append(QPolygonF([
                    mapped(x0 - pad, y0 - pad), mapped(x1 + pad, y0 - pad),
                    mapped(x1 + pad, y1 + pad), mapped(x0 - pad, y1 + pad),
                ]))
        self._word_targets_memo = (key, targets, lines)
        return targets

    def _pick_subtitle_word(self, cue_id: str, point: QPointF) -> None:
        targets = self._subtitle_word_targets(cue_id)
        if not targets:
            self._subtitle_word = None
            self.update()
            return
        best, distance = None, None
        for index, polygon in enumerate(targets):
            if polygon.containsPoint(point, Qt.FillRule.OddEvenFill):
                best, distance = index, 0.0
                break
            box = polygon.boundingRect()
            dx = max(box.left() - point.x(), 0.0, point.x() - box.right())
            dy = max(box.top() - point.y(), 0.0, point.y() - box.bottom())
            value = hypot(dx, dy)
            if distance is None or value < distance:
                best, distance = index, value
        self._subtitle_word = (str(cue_id), int(best)) if best is not None else None
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        self.update()

    def _paint_subtitle_word(self, painter: QPainter, geometry: dict) -> None:
        cue_id = str(geometry.get("cue_id") or "")
        if self._playing or not cue_id:
            return
        frame = geometry.get("frame")
        polygon: QPolygonF = geometry["polygon"]
        box = polygon.boundingRect()
        hint = "Clique un mot : Entrée = ligne du dessous · Suppr = ligne du dessus"
        chosen = self._subtitle_word
        if chosen is not None and chosen[0] == cue_id:
            targets = self._subtitle_word_targets(cue_id)
            if targets:
                box = box.united(targets[0].boundingRect())
                for target in targets[1:]:
                    box = box.united(target.boundingRect())
            if targets and 0 <= chosen[1] < len(targets):
                painter.save()
                painter.setPen(QPen(QColor("#f2c94c"), 2.0))
                painter.setBrush(QColor(242, 201, 76, 40))
                painter.drawPolygon(targets[chosen[1]])
                painter.restore()
                hint = "Entrée : à la ligne du dessous · Suppr : à la ligne du dessus · ← → : mot voisin"
        painter.save()
        font = painter.font()
        font.setPointSizeF(max(7.0, font.pointSizeF() * 0.85))
        painter.setFont(font)
        metrics = painter.fontMetrics()
        width = metrics.horizontalAdvance(hint) + 12
        limit = frame if isinstance(frame, QRectF) else QRectF(self.rect())
        left = max(limit.left(), min(box.center().x() - width / 2, limit.right() - width))
        top = box.bottom() + 6
        if top + metrics.height() + 4 > limit.bottom():
            top = box.top() - metrics.height() - 10
        area = QRectF(left, top, width, metrics.height() + 4)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(16, 13, 25, 200))
        painter.drawRoundedRect(area, 4, 4)
        painter.setPen(QColor("#dfe6f2"))
        painter.drawText(area, Qt.AlignmentFlag.AlignCenter, hint)
        painter.restore()

    def _word_key_action(self, key) -> str:
        if self._subtitle_word is None or self._playing:
            return ""
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            return "down"
        if key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            return "up"
        if key == Qt.Key.Key_Left:
            return "previous"
        if key == Qt.Key.Key_Right:
            return "next"
        if key == Qt.Key.Key_Escape:
            return "clear"
        return ""

    def event(self, event) -> bool:  # noqa: D401 - Qt
        if event.type() == QEvent.Type.ShortcutOverride and self._word_key_action(event.key()):
            # Entrée / Suppr vont au mot choisi, pas aux raccourcis de la fenêtre
            # (Suppr supprimait le clip sélectionné).
            event.accept()
            return True
        return super().event(event)

    def keyPressEvent(self, event) -> None:
        action = self._word_key_action(event.key())
        if not action:
            super().keyPressEvent(event)
            return
        event.accept()
        cue_id, index = self._subtitle_word
        cue = self._cue(cue_id)
        if cue is None:
            self._subtitle_word = None
            self.update()
            return
        count = len(cue.text.split())
        if action == "clear":
            self._subtitle_word = None
        elif action in ("previous", "next"):
            step = -1 if action == "previous" else 1
            self._subtitle_word = (cue_id, max(0, min(count - 1, index + step)))
        else:
            from cuvio.core.subtitle_lines import move_break, move_word, text_from_lines

            direction = 1 if action == "down" else -1
            # V0.13.10 : le mot suit les lignes réellement affichées (aussi celles
            # coupées automatiquement), pas seulement les retours à la ligne écrits.
            self._subtitle_word_targets(cue_id)
            memo = self._word_targets_memo
            lines = memo[2] if memo is not None and len(memo) > 2 else None
            moved = move_word(lines, index, direction) if lines else None
            if moved is not None:
                text = text_from_lines(cue.text, moved)
            else:
                text = move_break(cue.text, index, direction) if not lines else cue.text
            if text != cue.text:
                self.subtitleTextEditRequested.emit(
                    cue_id, text,
                    "Mot à la ligne du dessous" if action == "down"
                    else "Mot à la ligne du dessus",
                )
        self.update()

    def _hit_handle(self, point: QPointF, geometry: dict[str, object]) -> str:
        names = ["top_left", "top_right", "bottom_right", "bottom_left"]
        candidates = list(zip(names, geometry["corners"], strict=True))
        if geometry.get("kind") == "subtitle":
            # V0.13.7 : les coins changent la taille de tous les sous-titres.
            for name, handle in candidates:
                if hypot(point.x() - handle.x(), point.y() - handle.y()) <= 11.0:
                    return name
            return ""
        if self._crop_mode and geometry.get("kind") == "clip":
            candidates.extend(
                zip(["top", "right", "bottom", "left"], geometry["edges"], strict=True)
            )
        else:
            candidates.append(("rotate", geometry["rotate"]))
        for name, handle in candidates:
            if hypot(point.x() - handle.x(), point.y() - handle.y()) <= 11.0:
                return name
        return ""

    def _drag_update(
        self, point: QPointF, geometry: dict[str, object]
    ) -> dict[str, object]:
        center: QPointF = geometry["center"]
        canvas_scale_x = max(0.0001, float(geometry["canvas_scale_x"]))
        canvas_scale_y = max(0.0001, float(geometry["canvas_scale_y"]))
        if self._drag_kind == "move":
            if geometry.get("kind") == "subtitle":
                if self._project is None:
                    return {}
                delta_percent = (
                    point.y() - self._drag_origin.y()
                ) / max(1.0, float(geometry["frame"].height())) * 100.0
                return {
                    "position_y_percent": max(
                        5.0,
                        min(
                            95.0,
                            self._drag_values["position_y_percent"] + delta_percent,
                        ),
                    )
                }
            position_x = self._drag_values["position_x"] + (
                point.x() - self._drag_origin.x()
            ) / canvas_scale_x
            position_y = self._drag_values["position_y"] + (
                point.y() - self._drag_origin.y()
            ) / canvas_scale_y
            if (
                geometry.get("kind") == "title"
                and self._guides_enabled
                and self._project is not None
            ):
                result = snap_title_position(
                    position_x,
                    position_y,
                    item_width=float(geometry["width"]) / canvas_scale_x,
                    item_height=float(geometry["height"]) / canvas_scale_y,
                    sequence_width=self._project.settings.width,
                    sequence_height=self._project.settings.height,
                    threshold_x=8.0 / canvas_scale_x,
                    threshold_y=8.0 / canvas_scale_y,
                )
                self._snap_guide_x = result.guide_x
                self._snap_guide_y = result.guide_y
                return {
                    "position_x": result.position_x,
                    "position_y": result.position_y,
                }
            self._snap_guide_x = None
            self._snap_guide_y = None
            return {"position_x": position_x, "position_y": position_y}
        if self._drag_kind == "scale":
            pivot = geometry.get("pivot", center)
            if geometry.get("kind") != "clip":
                pivot = center
            start = hypot(
                self._drag_origin.x() - pivot.x(),
                self._drag_origin.y() - pivot.y(),
            )
            current = hypot(point.x() - pivot.x(), point.y() - pivot.y())
            pivot_x = self._drag_values.get("pivot_x", 0.0)
            pivot_y = self._drag_values.get("pivot_y", 0.0)
            if geometry.get("kind") == "clip" and (pivot_x or pivot_y):
                scale = max(1.0, min(400.0, self._drag_values["scale_percent"]
                                     * current / max(1.0, start)))
                ratio = scale / max(1.0, self._drag_values["scale_percent"])
                return {
                    "scale_percent": scale,
                    "position_x": self._drag_values["position_x"] + (1.0 - ratio) * pivot_x,
                    "position_y": self._drag_values["position_y"] + (1.0 - ratio) * pivot_y,
                }
            if geometry.get("kind") == "subtitle":
                return {"font_size_px": self._subtitle_size_after_drag(
                    self._drag_values.get("font_size_px", 64.0) * current / max(1.0, start)
                )}
            return {
                "scale_percent": max(
                    1.0,
                    min(
                        TITLE_SCALE_MAX_PERCENT
                        if geometry.get("kind") == "title"
                        else 400.0,
                        self._drag_values["scale_percent"]
                        * current
                        / max(1.0, start),
                    ),
                )
            }
        if self._drag_kind == "rotate":
            start_angle = degrees(
                atan2(
                    self._drag_origin.y() - center.y(),
                    self._drag_origin.x() - center.x(),
                )
            )
            current_angle = degrees(atan2(point.y() - center.y(), point.x() - center.x()))
            angle = self._drag_values["rotation_degrees"] + current_angle - start_angle
            return {"rotation_degrees": ((angle + 180.0) % 360.0) - 180.0}
        if self._drag_kind != "crop":
            return {}
        dx = point.x() - self._drag_origin.x()
        dy = point.y() - self._drag_origin.y()
        angle = radians(-float(geometry["rotation"]))
        local_dx = dx * cos(angle) - dy * sin(angle)
        local_dy = dx * sin(angle) + dy * cos(angle)
        width = max(1.0, float(geometry["width"]))
        height = max(1.0, float(geometry["height"]))
        left = self._drag_values["crop_left_percent"]
        right = self._drag_values["crop_right_percent"]
        top = self._drag_values["crop_top_percent"]
        bottom = self._drag_values["crop_bottom_percent"]
        horizontal_remaining = max(1.0, 100.0 - left - right)
        vertical_remaining = max(1.0, 100.0 - top - bottom)
        handle = self._drag_handle
        if "left" in handle:
            left += local_dx / width * horizontal_remaining
        if "right" in handle:
            right -= local_dx / width * horizontal_remaining
        if "top" in handle:
            top += local_dy / height * vertical_remaining
        if "bottom" in handle:
            bottom -= local_dy / height * vertical_remaining
        left = max(0.0, min(98.0 - right, left))
        right = max(0.0, min(98.0 - left, right))
        top = max(0.0, min(98.0 - bottom, top))
        bottom = max(0.0, min(98.0 - top, bottom))
        return {
            "crop_left_percent": left,
            "crop_right_percent": right,
            "crop_top_percent": top,
            "crop_bottom_percent": bottom,
            "crop_ratio": "free",
        }

    def _subtitle_size_after_drag(self, size: float) -> float:
        """Taille voulue, bornée comme le réglage « Taille du texte » (40 à 250 %)."""

        from cuvio.core.subtitle_styles import subtitle_style_definition

        reference = 60.0
        if self._project is not None:
            definition = subtitle_style_definition(self._project.subtitle_track.style_id)
            reference = float(definition.style.get("font_size_px", 60))
        return round(max(reference * 0.4, min(reference * 2.5, size)), 2)

    @staticmethod
    def _rotate(point: QPointF, center: QPointF, angle_degrees: float) -> QPointF:
        angle = radians(float(angle_degrees))
        dx = point.x() - center.x()
        dy = point.y() - center.y()
        return QPointF(
            center.x() + dx * cos(angle) - dy * sin(angle),
            center.y() + dx * sin(angle) + dy * cos(angle),
        )


class VideoMonitor(QWidget):
    playPauseRequested = Signal()
    seekRequested = Signal(object)
    playbackResolutionRequested = Signal(object)
    sequenceFormatRequested = Signal(str)
    framePainted = Signal(object)
    directEditStarted = Signal(str)
    transformPreviewRequested = Signal(str, object)
    transformCommitted = Signal(str, object)
    cropPreviewRequested = Signal(str, object)
    cropCommitted = Signal(str, object)
    textPlacementRequested = Signal(object)
    textToolChanged = Signal(bool)
    titleSelected = Signal(object)
    titleTextEdited = Signal(str, object)  # V0.21.2 : texte modifié dans l'écran
    titleDirectEditStarted = Signal(str)
    titleTransformPreviewRequested = Signal(str, object)
    titleTransformCommitted = Signal(str, object)
    subtitleSelected = Signal(object)
    subtitleDirectEditStarted = Signal(str)
    subtitlePositionPreviewRequested = Signal(str, object)
    subtitlePositionCommitted = Signal(str, object)
    subtitleEditRequested = Signal(str)
    # V0.13.9 : (sous-titre, nouveau texte, libellé d'annulation).
    subtitleTextEditRequested = Signal(str, str, str)
    subjectRectDrawn = Signal(object)
    maskRectDrawn = Signal(object)  # V0.10.8 : (forme, (x, y, l, h) en fraction du clip)
    maskEdited = Signal(object)  # V0.10.9 : (clip_id, mask_id, (x, y, l, h))
    colorPicked = Signal(object)  # V0.10.9 : (clip_id, fx, fy) pipette du fond vert
    subjectDrawModeChanged = Signal(bool)

    SLIDER_MAX = 1_000_000

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        # V0.14.1 : menu clic droit lu depuis le registre de commandes.
        self.command_center = None
        self._duration_us = 0
        self._position_us = 0
        self._slider_dragged = False

        self.monitor_title = QLabel("LECTEUR")
        self.monitor_title.setObjectName("monitorTitle")
        self.sequence_badge = QLabel("16:9  •  1920 × 1080")
        self.sequence_badge.setObjectName("monitorBadge")
        title_row = QHBoxLayout()
        title_row.setContentsMargins(6, 2, 6, 0)
        title_row.addWidget(self.monitor_title)
        title_row.addStretch(1)
        self.sequence_badge.hide()

        self.video_canvas = FrameCanvas()
        self.video_canvas.setObjectName("videoCanvas")
        self.video_canvas.framePainted.connect(self.framePainted.emit)
        self.video_canvas.directEditStarted.connect(self.directEditStarted.emit)
        self.video_canvas.transformPreviewRequested.connect(
            self.transformPreviewRequested.emit
        )
        self.video_canvas.transformCommitted.connect(self.transformCommitted.emit)
        self.video_canvas.cropPreviewRequested.connect(self.cropPreviewRequested.emit)
        self.video_canvas.cropCommitted.connect(self.cropCommitted.emit)
        self.video_canvas.textPlacementRequested.connect(self.textPlacementRequested.emit)
        self.video_canvas.textToolChanged.connect(self.textToolChanged.emit)
        self.video_canvas.subjectRectDrawn.connect(self.subjectRectDrawn.emit)
        self.video_canvas.maskRectDrawn.connect(self.maskRectDrawn.emit)
        self.video_canvas.maskEdited.connect(self.maskEdited.emit)
        self.video_canvas.colorPicked.connect(self.colorPicked.emit)
        self.video_canvas.subjectDrawModeChanged.connect(self.subjectDrawModeChanged.emit)
        self.video_canvas.titleSelected.connect(self.titleSelected.emit)
        self.video_canvas.titleTextEdited.connect(self.titleTextEdited.emit)
        self.video_canvas.titleDirectEditStarted.connect(
            self.titleDirectEditStarted.emit
        )
        self.video_canvas.titleTransformPreviewRequested.connect(
            self.titleTransformPreviewRequested.emit
        )
        self.video_canvas.titleTransformCommitted.connect(
            self.titleTransformCommitted.emit
        )
        self.video_canvas.subtitleSelected.connect(self.subtitleSelected.emit)
        self.video_canvas.subtitleDirectEditStarted.connect(
            self.subtitleDirectEditStarted.emit
        )
        self.video_canvas.subtitlePositionPreviewRequested.connect(
            self.subtitlePositionPreviewRequested.emit
        )
        self.video_canvas.subtitlePositionCommitted.connect(
            self.subtitlePositionCommitted.emit
        )
        self.video_canvas.subtitleTextEditRequested.connect(
            self.subtitleTextEditRequested.emit
        )
        self.video_canvas.subtitleEditRequested.connect(
            self.subtitleEditRequested.emit
        )

        viewport = QFrame()
        viewport.setObjectName("monitorViewport")
        viewport_layout = QVBoxLayout(viewport)
        viewport_layout.setContentsMargins(2, 2, 2, 2)
        viewport_layout.addWidget(self.video_canvas)

        self.preview_status = QLabel("●")
        self.preview_status.setToolTip("Lecture directe prête.")
        self.preview_status.setObjectName("previewStatus")
        self.preview_status.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.guides_button = QToolButton()
        self.guides_button.setText("Repères")
        self.guides_button.setCheckable(True)
        self.guides_button.setChecked(True)
        self.guides_button.setToolTip(
            "Afficher les zones de sécurité et activer le magnétisme des titres"
        )
        self.guides_button.toggled.connect(self.video_canvas.set_guides_enabled)

        self.play_button = QPushButton("▶")
        self.play_button.setObjectName("transportPlay")
        self.play_button.setFixedSize(28, 26)
        self.play_button.setToolTip("Lire / pause · Espace")
        self.play_button.setAccessibleName("Lire")
        self.play_button.clicked.connect(self.playPauseRequested)

        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, self.SLIDER_MAX)
        self.slider.sliderPressed.connect(self._on_slider_pressed)
        self.slider.sliderReleased.connect(self._on_slider_released)
        self.slider.valueChanged.connect(self._on_slider_value_changed)

        self.time_label = QLabel("00:00:00:00 / 00:00:00:00")
        self.time_label.setMinimumWidth(0)
        self.time_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

        self.quality_label = QLabel("Qualité")
        self.quality_combo = QComboBox()
        self.quality_combo.setMinimumWidth(72)
        self.quality_combo.addItem("Auto", None)
        self.quality_combo.addItem("100 %", 1)
        self.quality_combo.addItem("1/2", 2)
        self.quality_combo.addItem("1/4", 4)
        self.quality_combo.addItem("1/8", 8)
        self.quality_combo.addItem("1/16", 16)
        self.quality_combo.setToolTip(
            "Résolution du moniteur. Auto privilégie la fluidité ; "
            "les proxys restent utilisés lorsqu’ils sont assez définis."
        )
        self.quality_combo.currentIndexChanged.connect(
            self._on_quality_changed
        )

        self.format_label = QLabel("Format")
        self.format_combo = QComboBox()
        self.format_combo.addItem("16:9", "16:9")
        self.format_combo.addItem("9:16", "9:16")
        self.format_combo.addItem("1:1", "1:1")
        self.format_combo.addItem("4:5", "4:5")
        self.format_combo.setMinimumWidth(64)
        self.format_combo.setFixedHeight(24)
        self.quality_combo.setFixedHeight(24)
        self.format_label.hide()
        self.quality_label.hide()
        self.format_combo.setToolTip(
            "Format du lecteur, de la séquence et de la vidéo exportée"
        )
        self.format_combo.currentIndexChanged.connect(self._on_format_changed)

        playback_controls = QHBoxLayout()
        playback_controls.setContentsMargins(6, 0, 6, 3)
        playback_controls.setSpacing(6)
        playback_controls.addWidget(self.play_button)
        playback_controls.addWidget(self.slider, 3)
        playback_controls.addWidget(self.time_label, 2)
        # V0.9.3.2 : avancement de la préparation de la lecture fluide (proxy).
        self.proxy_progress = QProgressBar()
        self.proxy_progress.setObjectName("proxyProgress")
        self.proxy_progress.setRange(0, 100)
        self.proxy_progress.setFixedWidth(210)
        self.proxy_progress.setFixedHeight(18)
        self.proxy_progress.setFormat("Préparation lecture fluide %p %")
        self.proxy_progress.setToolTip(
            "Cuvio prépare une copie légère de la vidéo pour une lecture fluide.\n"
            "En attendant, la lecture utilise le fichier original : elle peut\n"
            "démarrer plus lentement et saccader sur une vidéo 4K."
        )
        self.proxy_progress.setStyleSheet(
            "QProgressBar{background:#201a31;border:1px solid #3b3255;border-radius:4px;"
            "color:#dfe7f3;font-size:10px;text-align:center;}"
            "QProgressBar::chunk{background:#2f7d5b;border-radius:3px;}"
        )
        self.proxy_progress.hide()
        title_row.addWidget(self.proxy_progress)
        title_row.addWidget(self.preview_status)
        title_row.addWidget(self.guides_button)
        title_row.addWidget(self.format_combo)
        title_row.addWidget(self.quality_combo)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)
        layout.addLayout(title_row)
        # V0.13.5 : vumètre à droite de l'image.
        from cuvio.ui.level_meter import LevelMeter

        self.level_meter = LevelMeter()
        picture_row = QHBoxLayout()
        picture_row.setContentsMargins(0, 0, 0, 0)
        picture_row.setSpacing(4)
        picture_row.addWidget(viewport, 1)
        picture_row.addWidget(self.level_meter)
        layout.addLayout(picture_row, 1)
        layout.addLayout(playback_controls)
        self.setMinimumWidth(240)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        # V0.9.3.2 : « Chargement de la lecture… » tant que la première image
        # n'est pas arrivée (après une grosse découpe ou sur une 4K sans proxy,
        # la lecture peut mettre quelques secondes à démarrer).
        self._loading = QFrame(self.video_canvas)
        self._loading.setObjectName("playbackLoading")
        self._loading.setStyleSheet(
            "#playbackLoading{background:rgba(12,16,24,215);border:1px solid #453a64;"
            "border-radius:8px;}"
            "QLabel{color:#e8eef7;font-size:12px;background:transparent;}"
            "QProgressBar{background:#201a31;border:none;border-radius:3px;max-height:6px;}"
            "QProgressBar::chunk{background:#9053f8;border-radius:3px;}"
        )
        loading_layout = QVBoxLayout(self._loading)
        loading_layout.setContentsMargins(16, 10, 16, 12)
        loading_layout.setSpacing(8)
        self._loading_label = QLabel("Chargement de la lecture…")
        self._loading_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        loading_bar = QProgressBar()
        loading_bar.setRange(0, 0)
        loading_bar.setTextVisible(False)
        loading_bar.setFixedSize(200, 6)
        loading_layout.addWidget(self._loading_label)
        loading_layout.addWidget(loading_bar, 0, Qt.AlignmentFlag.AlignCenter)
        self._loading.hide()
        self._waiting_first_frame = False
        self._proxy_percent = -1.0
        self._loading_timer = QTimer(self)
        self._loading_timer.setSingleShot(True)
        self._loading_timer.timeout.connect(self._show_loading)
        self.video_canvas.installEventFilter(self)

    def set_command_center(self, center) -> None:
        self.command_center = center

    # V0.14.6 : la fenêtre ajoute « Style de texte » quand un titre est choisi.
    context_menu_extender = None

    def contextMenuEvent(self, event) -> None:  # noqa: D401 - Qt
        center = self.command_center
        menu = center.context_menu("monitor", self) if center is not None else None
        if menu is None:
            super().contextMenuEvent(event)
            return
        if self.context_menu_extender is not None:
            self.context_menu_extender(menu)
        center.show_menu(menu, event.globalPos())

    def set_frame(
        self, data: bytes, width: int, height: int, frame_token: object = None
    ) -> None:
        # Preserve the playback generation/serial all the way to FrameCanvas.
        # V32.4 relies on paintEvent acknowledging this exact token before the
        # presenter may dequeue the next frame. Dropping it here silently turns
        # every paint acknowledgement into ``None`` and defeats the entire
        # anti-coalescing contract.
        if frame_token is not None and self._waiting_first_frame:
            self._hide_loading()
        self.video_canvas.set_frame(data, width, height, frame_token)

    def set_loading(self, loading: bool) -> None:
        """Lecture demandée mais pas encore démarrée (V0.9.3.2)."""

        if not loading:
            self._hide_loading()
            return
        self._waiting_first_frame = True
        # Rien n'est affiché pour un démarrage rapide (évite un clignotement).
        self._loading_timer.start(800)

    def set_proxy_progress(self, percent: float) -> None:
        """Avancement de la préparation de lecture fluide (-1 : rien en cours)."""

        self._proxy_percent = float(percent)
        if percent < 0:
            self.proxy_progress.hide()
        else:
            self.proxy_progress.setValue(int(percent))
            self.proxy_progress.show()
        self._update_loading_text()

    def _update_loading_text(self) -> None:
        # V0.11.4 : plus d'avertissement « peut saccader » à chaque lecture
        # (Clément : « chiant ») ; l'avancement reste dans la barre du haut.
        self._loading_label.setText("Chargement de la lecture…")
        if self._loading.isVisible():
            self._place_loading()

    def _show_loading(self) -> None:
        if not self._waiting_first_frame:
            return
        self._update_loading_text()
        self._place_loading()
        self._loading.show()
        self._loading.raise_()

    def _hide_loading(self) -> None:
        self._waiting_first_frame = False
        self._loading_timer.stop()
        self._loading.hide()

    def _place_loading(self) -> None:
        self._loading.adjustSize()
        canvas = self.video_canvas
        self._loading.move(
            max(0, (canvas.width() - self._loading.width()) // 2),
            max(0, (canvas.height() - self._loading.height()) // 2),
        )

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt API
        if watched is self.video_canvas and event.type() == QEvent.Type.Resize:
            if self._loading.isVisible():
                self._place_loading()
        return super().eventFilter(watched, event)

    def set_duration(self, duration_us: int) -> None:
        self._duration_us = max(0, int(duration_us))
        self._update_time_label()
        self._update_slider()

    def set_position(self, position_us: int) -> None:
        self._position_us = max(0, min(int(position_us), self._duration_us))
        self._update_time_label()
        if not self._slider_dragged:
            self._update_slider()
        self.video_canvas.set_position(self._position_us)
        if getattr(self, "_meter_playing", False):
            self.level_meter.show_at(self._position_us)

    def set_context(
        self,
        project: Project,
        clip_id: str | None,
        title_id: str | None = None,
        subtitle_id: str | None = None,
    ) -> None:
        self.video_canvas.set_context(
            project,
            clip_id,
            self._position_us,
            title_id=title_id,
            subtitle_id=subtitle_id,
        )
        ratio = project.settings.width / max(1, project.settings.height)
        choices = {
            "16:9": 16 / 9,
            "9:16": 9 / 16,
            "1:1": 1.0,
            "4:5": 4 / 5,
        }
        key = min(choices, key=lambda item: abs(choices[item] - ratio))
        self.sequence_badge.setText(
            f"{key}  •  {project.settings.width} × {project.settings.height}"
        )
        self.monitor_title.setToolTip(self.sequence_badge.text())
        index = self.format_combo.findData(key)
        if index >= 0 and index != self.format_combo.currentIndex():
            blocked = self.format_combo.blockSignals(True)
            self.format_combo.setCurrentIndex(index)
            self.format_combo.blockSignals(blocked)

    def set_crop_mode(self, clip_id: str, enabled: bool) -> None:
        self.video_canvas.set_crop_mode(clip_id, enabled)

    def set_text_tool_active(self, active: bool) -> None:
        self.video_canvas.set_text_tool_active(active)

    def set_subject_draw_mode(self, active: bool) -> None:
        self.video_canvas.set_subject_draw_mode(active)

    def set_mask_draw_mode(self, shape: str | None) -> None:
        self.video_canvas.set_mask_draw_mode(shape)

    def set_mask_edit_mode(self, active: bool) -> None:
        self.video_canvas.set_mask_edit_mode(active)

    def set_color_pick_mode(self, active: bool) -> None:
        self.video_canvas.set_color_pick_mode(active)

    def set_subject_track(self, clip_id: str | None, track, draft: bool = False) -> None:
        self.video_canvas.set_subject_track(clip_id, track, draft)

    def set_subject_rect_visible(self, visible: bool) -> None:
        self.video_canvas.set_subject_rect_visible(visible)

    def set_title_selection(self, title_id: str | None) -> None:
        self.video_canvas.set_title_selection(title_id)

    def set_subtitle_selection(self, cue_id: str | None) -> None:
        self.video_canvas.set_subtitle_selection(cue_id)

    def set_playing(self, playing: bool) -> None:
        self.video_canvas.set_playing(playing)
        self._meter_playing = bool(playing)
        if not playing:
            self.level_meter.silence()
        # La lecture a démarré, ou s'est arrêtée (pause, erreur, fin).
        self._hide_loading()
        self.play_button.setText("Ⅱ" if playing else "▶")
        self.play_button.setAccessibleName("Pause" if playing else "Lire")

    def set_preview_status(self, message: str) -> None:
        self.preview_status.setToolTip(str(message))
        self.preview_status.setAccessibleName(str(message))

    def _on_quality_changed(self, _index: int) -> None:
        self.playbackResolutionRequested.emit(self.quality_combo.currentData())

    def _on_format_changed(self, _index: int) -> None:
        value = self.format_combo.currentData()
        if value:
            self.sequenceFormatRequested.emit(str(value))

    def _on_slider_pressed(self) -> None:
        self._slider_dragged = True

    def _on_slider_released(self) -> None:
        self._slider_dragged = False
        self.seekRequested.emit(self._slider_position_us())

    def _on_slider_value_changed(self, _value: int) -> None:
        if self._slider_dragged:
            self._position_us = self._slider_position_us()
            self._update_time_label()

    def _slider_position_us(self) -> int:
        if self._duration_us <= 0:
            return 0
        return round(self.slider.value() / self.SLIDER_MAX * self._duration_us)

    def _update_slider(self) -> None:
        value = (
            round(self._position_us / self._duration_us * self.SLIDER_MAX)
            if self._duration_us > 0
            else 0
        )
        blocked = self.slider.blockSignals(True)
        self.slider.setValue(value)
        self.slider.blockSignals(blocked)

    def _update_time_label(self) -> None:
        full_time = (
            f"{format_time(self._position_us, show_milliseconds=True)} / "
            f"{format_time(self._duration_us, show_milliseconds=True)}"
        )
        self.time_label.setToolTip(full_time)
        self.time_label.setText(
            full_time if self.width() >= 600
            else format_time(self._position_us, show_milliseconds=True)
        )

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._update_time_label()
