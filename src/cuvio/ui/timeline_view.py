from __future__ import annotations

from collections.abc import Callable
from copy import copy
from array import array
from bisect import bisect_left

import numpy as np

from PySide6.QtCore import (
    QLineF,
    QObject,
    QPointF,
    QRectF,
    QRunnable,
    QSize,
    Qt,
    QThreadPool,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QColor,
    QContextMenuEvent,
    QDragEnterEvent,
    QDragMoveEvent,
    QDropEvent,
    QFont,
    QFontMetrics,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPen,
    QPixmap,
    QPolygonF,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsItem,
    QGraphicsPolygonItem,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsView,
    QGridLayout,
    QHBoxLayout,
    QToolButton,
    QLabel,
    QMenu,
    QPushButton,
    QScrollArea,
    QSlider,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from cuvio.ui.timeline_navigator import TimelineNavigator
from cuvio.core.audio import gain_from_db
from cuvio.core.models import (
    MediaAsset,
    Project,
    SubtitleCue,
    TimelineClip,
    TimelineTransition,
    TitleClip,
)
from cuvio.core.models.transition import TRANSITION_LABELS, transition_label
from cuvio.core.transitions import TRANSITION_MIME_TYPE, transition_cut_us, transition_window_us
from cuvio.core.models.timeline import MAX_VIDEO_TRACKS, video_track_id
from cuvio.core.timeline_follow import (
    centered_zoom_scroll_value,
    followed_scroll_value,
)
from cuvio.core.timeline_layout import (
    DEFAULT_TRACK_STEP,
    MAX_TRACK_ZOOM_PERCENT,
    MIN_TRACK_ZOOM_PERCENT,
    track_step_from_zoom,
    track_zoom_for_height,
)
from cuvio.core.timecode import format_time, ruler_step_seconds
from cuvio.services.thumbnail_service import ThumbnailService
from cuvio.services.waveform_service import WaveformService
from cuvio.services.sound_library import SOUND_MIME_TYPE
from cuvio.ui.media_library_widget import MEDIA_MIME_TYPE, media_ids_from_mime
from cuvio.ui.thumbnail_loader import ThumbnailTask


TRACK_LANE_TOP = 34.0
TRACK_STEP = DEFAULT_TRACK_STEP
SUBTITLE_TRACK_ID = -1000


def _clip_height(track_step: float) -> float:
    return max(14.0, float(track_step) - 6.0)


def _track_order(audio_track_count: int, video_track_count: int = 2) -> tuple[int, ...]:
    video_ids = tuple(
        video_track_id(number)
        for number in range(1, max(1, int(video_track_count)) + 1)
    )
    return (
        SUBTITLE_TRACK_ID,
        *reversed(video_ids),
        *range(2, 2 + max(1, int(audio_track_count))),
    )


def _media_track(track: int, video_track_count: int) -> int:
    """Never let media or transitions fall onto the subtitle-only lane."""

    if int(track) != SUBTITLE_TRACK_ID:
        return int(track)
    return video_track_id(max(1, int(video_track_count)))


def _track_y(
    track: int,
    audio_track_count: int,
    video_track_count: int = 2,
    track_step: float = TRACK_STEP,
) -> float:
    order = _track_order(audio_track_count, video_track_count)
    try:
        index = order.index(int(track))
    except ValueError:
        index = max(0, len(tuple(reversed(tuple(video_track_id(n) for n in range(1, max(1, int(video_track_count)) + 1))))) - 1)
    return TRACK_LANE_TOP + 2.0 + index * float(track_step)


def _track_from_y(
    y: float,
    audio_track_count: int,
    video_track_count: int = 2,
    track_step: float = TRACK_STEP,
) -> int:
    order = _track_order(audio_track_count, video_track_count)
    index = round((float(y) - (TRACK_LANE_TOP + float(track_step) / 2.0)) / max(1.0, float(track_step)))
    return order[max(0, min(len(order) - 1, index))]



MIN_PIXELS_PER_SECOND = 2.0
MAX_PIXELS_PER_SECOND = 320.0
ZOOM_SLIDER_STEPS = 1000

class WaveformTaskSignals(QObject):
    finished = Signal(str, str, object)


class WaveformTask(QRunnable):
    def __init__(
        self,
        service: WaveformService,
        project_id: str,
        media: MediaAsset,
    ) -> None:
        super().__init__()
        # Le dictionnaire de tâches conserve l'objet jusqu'à la réception
        # du résultat, y compris si tryTake est appelé entre-temps.
        self.setAutoDelete(False)
        self.service = service
        self.project_id = project_id
        self.media = copy(media)
        self.signals = WaveformTaskSignals()

    def run(self) -> None:
        try:
            waveform = self.service.load_or_generate(self.media)
        except Exception:
            waveform = []
        try:
            self.signals.finished.emit(
                self.project_id,
                self.media.id,
                waveform,
            )
        except RuntimeError:
            # V0.11.5 : la frise a été reconstruite entre-temps (signal détruit).
            pass


class KeyframeGraphicsItem(QGraphicsPolygonItem):
    """Small draggable diamond representing a transform keyframe."""

    def __init__(
        self,
        clip: TimelineClip,
        keyframe_time_us: int,
        pixels_per_second: float,
        audio_track_count: int,
        video_track_count: int,
        track_step: float,
        move_callback: Callable[[str, int, int], None],
        select_callback: Callable[[str, int], None],
    ) -> None:
        super().__init__(
            QPolygonF(
                [
                    QPointF(0, -6),
                    QPointF(6, 0),
                    QPointF(0, 6),
                    QPointF(-6, 0),
                ]
            )
        )
        self.clip = clip
        self.keyframe_time_us = int(keyframe_time_us)
        self.pixels_per_second = float(pixels_per_second)
        self.move_callback = move_callback
        self.select_callback = select_callback
        clip_height = _clip_height(track_step)
        self._fixed_y = (
            _track_y(clip.track, audio_track_count, video_track_count, track_step)
            + max(8.0, clip_height - 10.0)
        )
        self.setPos(
            (clip.timeline_start_us + self.keyframe_time_us)
            / 1_000_000
            * self.pixels_per_second,
            self._fixed_y,
        )
        self.setPen(QPen(QColor("#fff4ae"), 1))
        self.setBrush(QColor("#ffd34e"))
        self.setFlags(
            QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
            | QGraphicsItem.GraphicsItemFlag.ItemIsMovable
            | QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges
        )
        self.setCursor(Qt.CursorShape.SizeHorCursor)
        self.setZValue(35)
        self.setToolTip(
            "Keyframe de transformation • glissez horizontalement pour la déplacer"
        )

    def itemChange(self, change, value):
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionChange:
            minimum = self.clip.timeline_start_us / 1_000_000 * self.pixels_per_second
            maximum = self.clip.timeline_end_us / 1_000_000 * self.pixels_per_second
            return QPointF(max(minimum, min(float(value.x()), maximum)), self._fixed_y)
        return super().itemChange(change, value)

    def mousePressEvent(self, event) -> None:
        scene = self.scene()
        if scene is not None:
            scene.clearSelection()
            for item in scene.items():
                if isinstance(item, ClipGraphicsItem) and item.clip.id == self.clip.id:
                    item.setSelected(True)
                    break
        self.setSelected(True)
        super().mousePressEvent(event)
        self.select_callback(self.clip.id, self.keyframe_time_us)

    def mouseReleaseEvent(self, event) -> None:
        super().mouseReleaseEvent(event)
        timeline_time_us = round(self.x() / self.pixels_per_second * 1_000_000)
        relative_time_us = timeline_time_us - self.clip.timeline_start_us
        self.move_callback(
            self.clip.id,
            self.keyframe_time_us,
            relative_time_us,
        )


class ClipGraphicsItem(QGraphicsRectItem):
    # La zone de saisie reste confortable, mais son repère visuel est fin afin
    # que deux clips adjacents forment un raccord immédiatement lisible.
    HANDLE_HIT_WIDTH = 8.0
    HANDLE_VISUAL_WIDTH = 2.0

    def __init__(
        self,
        clip: TimelineClip,
        media: MediaAsset,
        pixels_per_second: float,
        move_callback: Callable[[str, int, int], None],
        trim_start_callback: Callable[[str, int], None],
        trim_end_callback: Callable[[str, int], None],
        audio_track_count: int,
        video_track_count: int,
        track_step: float = TRACK_STEP,
        waveform: list[float] | None = None,
        thumbnail: QPixmap | None = None,
    ) -> None:
        width = max(4.0, clip.duration_us / 1_000_000 * pixels_per_second)
        clip_height = _clip_height(track_step)
        super().__init__(QRectF(0, 0, width, clip_height))
        self.clip = clip
        self.media = media
        self.pixels_per_second = pixels_per_second
        self.move_callback = move_callback
        self.trim_start_callback = trim_start_callback
        self.trim_end_callback = trim_end_callback
        self.audio_track_count = audio_track_count
        self.video_track_count = video_track_count
        self.track_step = float(track_step)
        self.waveform = waveform
        self.thumbnail = thumbnail
        self.preview_volume_db: float | None = None
        self._mode = "move"
        self._press_scene_x = 0.0
        self._press_scene_y = 0.0
        self._original_x = 0.0
        self._original_y = 0.0
        self._original_width = width
        self._original_source_in = clip.source_in_us
        self._original_source_out = clip.source_out_us

        self.setPos(
            clip.timeline_start_us / 1_000_000 * pixels_per_second,
            _track_y(
                clip.track,
                self.audio_track_count,
                self.video_track_count,
                self.track_step,
            ),
        )
        self.setFlags(
            QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
            | QGraphicsItem.GraphicsItemFlag.ItemIsFocusable
        )
        self.setAcceptHoverEvents(True)
        # Sans ce drapeau Qt renvoie le rectangle entier dans exposedRect.
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemUsesExtendedStyleOption, True)
        self.setZValue(5)
        if self.clip.voice_enhancement_enabled:
            self.setToolTip("Amélioration audio active : voix nettoyée + ducking")

    def paint(self, painter: QPainter, option, widget=None) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        base_colors = {
            0: "#3975d5",
            1: "#7656d8",
            2: "#238b72",
            3: "#287f91",
            4: "#5b339f",
        }
        selected_colors = {
            0: "#5d92fa",
            1: "#9579ef",
            2: "#36ae8e",
            3: "#3ca3b8",
            4: "#7a4cc9",
        }
        color = QColor(
            (selected_colors if self.isSelected() else base_colors).get(
                self.clip.track, "#3975d5"
            )
        )
        if self.media.is_image:
            color = QColor("#ad792b" if self.isSelected() else "#80591f")
        effect_count = sum(1 for item in getattr(self.clip, "effects", []) if item.enabled)
        painter.setBrush(color)
        painter.setPen(
            QPen(QColor("#8fb3ff") if self.isSelected() else QColor("#2b5aad"), 1.0)
        )
        painter.drawRoundedRect(self.rect(), 7, 7)

        # Waveforms remain readable across the clip, while the visual thumbnail
        # is painted over their first few pixels just like Premiere's head frame.
        self._paint_waveform(painter, getattr(option, "exposedRect", None))
        thumbnail_rect = self._thumbnail_rect()
        if thumbnail_rect is not None:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            painter.drawPixmap(thumbnail_rect.toRect(), self.thumbnail)
            painter.setPen(QPen(QColor(255, 255, 255, 95), 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(thumbnail_rect, 3, 3)

        painter.fillRect(
            QRectF(0, 0, self.HANDLE_VISUAL_WIDTH, self.rect().height()),
            QColor("#b7ccff"),
        )
        painter.fillRect(
            QRectF(
                self.rect().width() - self.HANDLE_VISUAL_WIDTH,
                0,
                self.HANDLE_VISUAL_WIDTH,
                self.rect().height(),
            ),
            QColor("#b7ccff"),
        )

        # Keep the state visible without covering the filename or waveform.
        if self.clip.voice_enhancement_enabled:
            accent = QColor("#55e39d")
            painter.setPen(QPen(accent, 1.5))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 7, 7)

        text_left = 13.0
        if thumbnail_rect is not None:
            candidate = thumbnail_rect.right() + 7.0
            # Hide text on a very short clip rather than drawing it over the
            # thumbnail. The picture alone still makes the cut identifiable.
            if self.rect().right() - candidate >= 42:
                text_left = candidate
            else:
                text_left = self.rect().right() + 1
        compact = self.rect().height() < 52
        text_rect = QRectF(
            text_left,
            4 if compact else 7,
            max(0.0, self.rect().right() - 10.0 - text_left),
            self.rect().height() - (8 if compact else 14),
        )
        if text_rect.width() > 8:
            painter.setPen(QColor("white"))
            painter.setFont(
                QFont("Segoe UI", 8 if compact else 9, QFont.Weight.DemiBold)
            )
            painter.drawText(
                text_rect,
                (Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                if compact
                else (Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop),
                self.media.filename
                + ("  •  IMAGE" if self.media.is_image else "")
                + ("  •  ARRÊT" if self.clip.is_freeze_frame else "")
                + ("  •  SON DÉTACHÉ" if getattr(self, "audio_detached", False)
                   else "  •  MUET" if self.clip.muted and not self.clip.is_freeze_frame
                   else "")
                + ("  •  ⏪ INVERSÉ" if self.media.reverse_of else ""),
            )

            if not compact:
                painter.setFont(QFont("Segoe UI", 8))
                painter.setPen(QColor("#d8e4ff"))
                details = format_time(self.clip.duration_us, show_milliseconds=True)
                if self.clip.is_freeze_frame:
                    details += "  •  image figée"
                elif self.media.is_image:
                    details += "  •  image fixe"
                elif getattr(self, "audio_detached", False):
                    details += "  •  son détaché"
                elif self.clip.muted:
                    details += "  •  MUET"
                elif self.clip.volume_db != 0:
                    details += f"  •  {self.clip.volume_db:+g} dB"
                painter.drawText(
                    text_rect,
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom,
                    details,
                )

        if effect_count:
            self._paint_effect_badge(painter, effect_count)
        used = self._badge_width(effect_count)
        used += self._paint_zoom_badge(painter, offset=used)
        self._paint_blend_badge(painter, offset=used)

        # Fades are deliberately painted last so their handles stay visible on
        # top of both the waveform and the new thumbnail.
        self._paint_fades(painter)

    def _paint_effect_badge(self, painter: QPainter, count: int) -> None:
        """Pastille « fx » (et le nombre d'effets) en haut à droite du clip."""

        rect = self.rect()
        # V0.10.1 : clip avec effets = contour et bandeau corail, repérables
        # d'un coup d'œil quelle que soit la couleur de la piste.
        accent = QColor("#ff6b4a")
        painter.setPen(QPen(accent, 2.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(rect.adjusted(1, 1, -1, -1), 7, 7)
        painter.fillRect(
            QRectF(self.HANDLE_VISUAL_WIDTH, 1,
                   max(0.0, rect.width() - 2 * self.HANDLE_VISUAL_WIDTH), 3),
            accent,
        )
        text = "fx" if count == 1 else f"fx {count}"
        painter.setFont(QFont("Segoe UI", 7, QFont.Weight.Bold))
        width = painter.fontMetrics().horizontalAdvance(text) + 10.0
        if rect.width() < width + 2 * self.HANDLE_VISUAL_WIDTH + 6:
            return  # clip trop court : contour et bandeau suffisent
        badge = QRectF(
            rect.right() - self.HANDLE_VISUAL_WIDTH - width - 3, 3, width, 14
        )
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(accent)
        painter.drawRoundedRect(badge, 4, 4)
        painter.setPen(QColor("white"))
        painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, text)

    def _badge_width(self, effect_count: int) -> float:
        if not effect_count:
            return 0.0
        text = "fx" if effect_count == 1 else f"fx {effect_count}"
        metrics = QFontMetrics(QFont("Segoe UI", 7, QFont.Weight.Bold))
        return metrics.horizontalAdvance(text) + 14.0

    def _paint_blend_badge(self, painter: QPainter, *, offset: float) -> None:
        """V0.10.7 : pastille violette du mode de fusion (« ⧉ Produit »)."""

        if self.clip.blend_mode == "normal":
            return
        from cuvio.core.layers import blend_mode

        rect = self.rect()
        text = f"⧉ {blend_mode(self.clip.blend_mode).label}"
        painter.setFont(QFont("Segoe UI", 7, QFont.Weight.Bold))
        width = painter.fontMetrics().horizontalAdvance(text) + 10.0
        if rect.width() < width + offset + 2 * self.HANDLE_VISUAL_WIDTH + 6:
            return
        badge = QRectF(
            rect.right() - self.HANDLE_VISUAL_WIDTH - offset - width - 3, 3, width, 14
        )
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#8b5cf6"))
        painter.drawRoundedRect(badge, 4, 4)
        painter.setPen(QColor("white"))
        painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, text)

    def _paint_zoom_badge(self, painter: QPainter, *, offset: float) -> float:
        """V0.10.3 : pastille claire « ⤢ 115 % » quand l'image du clip est
        agrandie ou réduite (zoom alterné, réglage d'échelle). Les zooms
        animés se voient déjà par leurs losanges d'images-clés."""

        if self.clip.has_property_animation("scale_percent"):
            return 0.0
        scale = float(self.clip.scale_percent)
        if abs(scale - 100.0) < 0.5 or not self.media.has_video:
            return 0.0
        rect = self.rect()
        text = f"⤢ {scale:.0f} %"
        painter.setFont(QFont("Segoe UI", 7, QFont.Weight.Bold))
        width = painter.fontMetrics().horizontalAdvance(text) + 10.0
        if rect.width() < width + offset + 2 * self.HANDLE_VISUAL_WIDTH + 6:
            return 0.0
        badge = QRectF(
            rect.right() - self.HANDLE_VISUAL_WIDTH - offset - width - 3, 3, width, 14
        )
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#f2f5fb"))
        painter.drawRoundedRect(badge, 4, 4)
        painter.setPen(QColor("#411d80"))
        painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, text)
        return width + 4.0

    def _thumbnail_rect(self) -> QRectF | None:
        if (
            self.thumbnail is None
            or self.thumbnail.isNull()
            or self.clip.track >= 2
            or not self.media.has_video
            or self.rect().width() < 42
        ):
            return None
        margin = 4.0 if self.rect().height() < 52 else 6.0
        available = max(0.0, self.rect().width() - margin * 2)
        min_width = 24.0 if self.rect().height() < 52 else 32.0
        thumb_width = min(76.0, max(min_width, min(available, self.rect().width() * 0.36)))
        thumb_height = max(18.0, min(42.0, self.rect().height() - margin * 2))
        return QRectF(margin, margin, thumb_width, thumb_height)

    def _paint_waveform(self, painter: QPainter, exposed=None) -> None:
        if not self.media.has_audio:
            return
        if self.rect().height() < 52:
            top = self.rect().height() * 0.58
            bounds = QRectF(
                8.0,
                top,
                max(0.0, self.rect().width() - 16.0),
                max(3.0, self.rect().height() - top - 4.0),
            )
        else:
            bounds = self.rect().adjusted(12, 27, -12, -15)
        if bounds.width() < 3 or bounds.height() < 3:
            return
        if self.waveform is None:
            painter.setPen(QColor("#c2aaeb"))
            painter.setFont(QFont("Segoe UI", 7))
            painter.drawText(
                bounds,
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                "Analyse audio…",
            )
            return
        if not self.waveform:
            return

        total = len(self.waveform)
        media_duration = max(1, self.media.duration_us)
        first = min(total - 1, int(self.clip.source_in_us / media_duration * total))
        last = max(first + 1, int(self.clip.source_out_us / media_duration * total))
        visible_count = min(total, last) - first
        if visible_count <= 0:
            return

        line_count = max(1, min(visible_count, int(bounds.width())))
        # V0.19.5 : crêtes par pixel calculées une fois (numpy) puis gardées : en
        # lecture, la tête de lecture fait redessiner le son d'un long plan à
        # chaque image (0,65 s de gel avec le mixage d'un concert)
        key = (id(self.waveform), total, first, visible_count, line_count)
        cached = getattr(self, "_peaks_cache", None)
        if cached is None or cached[0] != key:
            data = np.asarray(self.waveform[first:first + visible_count], np.float32)
            edges = (np.arange(line_count, dtype=np.int64) * visible_count) // line_count
            cached = (key, np.maximum.reduceat(data, edges).tolist())
            self._peaks_cache = cached
        peaks = cached[1]
        center_y = bounds.center().y()
        half_height = bounds.height() / 2
        color = QColor("#a7afbd") if self.clip.muted else QColor("#d8e8ff")
        painter.setPen(QPen(color, 1))
        if self.clip.muted:
            painter.drawLine(
                QPointF(bounds.left(), center_y),
                QPointF(bounds.right(), center_y),
            )
            return
        volume_db = (
            self.preview_volume_db
            if self.preview_volume_db is not None
            else self.clip.volume_db
        )
        gain = gain_from_db(volume_db)
        # V0.13.5 : volume animé (musique sous la voix…) : la forme d'onde suit
        # la courbe, tracée en orange par-dessus.
        animated = (self.preview_volume_db is None
                    and self.clip.property_changes_over_time("volume_db"))
        curve: list[QPointF] = []
        # V0.19.3 : seulement la partie à l'écran (un plan zoomé fait des milliers
        # de pixels : 0,5 s de gel à chaque rafraîchissement) ; traits groupés
        first_index, last_index = 0, line_count
        if exposed is not None and not exposed.isEmpty() and bounds.width() > 0:
            first_index = max(0, int((exposed.left() - bounds.left()) / bounds.width()
                                     * line_count) - 1)
            last_index = min(line_count, int((exposed.right() - bounds.left())
                                             / bounds.width() * line_count) + 2)
        lines: list[QLineF] = []
        for index in range(first_index, last_index):
            peak = peaks[index]
            x = bounds.left() + (index + 0.5) / line_count * bounds.width()
            if animated:
                moment = self.clip.timeline_start_us + round(
                    (index + 0.5) / line_count * self.clip.duration_us)
                level = self.clip.property_value_at("volume_db", moment)
                gain = gain_from_db(level)
                curve.append(QPointF(
                    x, bounds.bottom() - max(0.0, min(1.0, (level + 40.0) / 46.0))
                    * bounds.height()))
            height = max(0.6, min(1.0, peak * gain) * half_height)
            lines.append(QLineF(x, center_y - height, x, center_y + height))
        if lines:
            painter.drawLines(lines)
        if len(curve) >= 2:
            painter.setPen(QPen(QColor("#ffb347"), 1.6))
            painter.drawPolyline(curve)

    def _paint_fades(self, painter: QPainter) -> None:
        width = self.rect().width()
        height = self.rect().height()
        video_low = max(5.0, min(25.0, height - 5.0))
        video_high = 3.0
        if self.media.has_video and self.clip.track < 2:
            fade_in = min(
                width,
                self.clip.video_fade_in_us / 1_000_000 * self.pixels_per_second,
            )
            fade_out = min(
                width,
                self.clip.video_fade_out_us / 1_000_000 * self.pixels_per_second,
            )
            painter.setPen(QPen(QColor("#ffd166"), 1.8))
            if fade_in > 0:
                painter.drawLine(QPointF(1, video_low), QPointF(fade_in, video_high))
            if fade_out > 0:
                painter.drawLine(
                    QPointF(width - fade_out, video_high),
                    QPointF(width - 1, video_low),
                )
        if self.media.has_audio:
            fade_bottom = max(8.0, height - 5.0)
            fade_top = max(4.0, min(fade_bottom - 4.0, height * 0.60))
            fade_in = min(
                width,
                self.clip.audio_fade_in_us / 1_000_000 * self.pixels_per_second,
            )
            fade_out = min(
                width,
                self.clip.audio_fade_out_us / 1_000_000 * self.pixels_per_second,
            )
            painter.setPen(QPen(QColor("#7dd3fc"), 1.8))
            if fade_in > 0:
                painter.drawLine(QPointF(1, fade_bottom), QPointF(fade_in, fade_top))
            if fade_out > 0:
                painter.drawLine(
                    QPointF(width - fade_out, fade_top),
                    QPointF(width - 1, fade_bottom),
                )

    def hoverMoveEvent(self, event) -> None:
        local_x = event.pos().x()
        if (
            local_x <= self.HANDLE_HIT_WIDTH
            or local_x >= self.rect().width() - self.HANDLE_HIT_WIDTH
        ):
            self.setCursor(Qt.CursorShape.SizeHorCursor)
        else:
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        super().hoverMoveEvent(event)

    def mousePressEvent(self, event) -> None:
        super().mousePressEvent(event)
        local_x = event.pos().x()
        if local_x <= self.HANDLE_HIT_WIDTH:
            self._mode = "trim_start"
        elif local_x >= self.rect().width() - self.HANDLE_HIT_WIDTH:
            self._mode = "trim_end"
        else:
            self._mode = "move"
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        self._press_scene_x = event.scenePos().x()
        self._press_scene_y = event.scenePos().y()
        self._original_x = self.x()
        self._original_y = self.y()
        self._original_width = self.rect().width()
        self._original_source_in = self.clip.source_in_us
        self._original_source_out = self.clip.source_out_us

    def mouseMoveEvent(self, event) -> None:
        delta = event.scenePos().x() - self._press_scene_x
        min_width = max(4.0, 0.04 * self.pixels_per_second)
        if self._mode == "move":
            self.setX(max(0.0, self._original_x + delta))
            target_y = self._original_y + event.scenePos().y() - self._press_scene_y
            target_track = _media_track(
                _track_from_y(
                    target_y + self.rect().height() / 2,
                    self.audio_track_count,
                    self.video_track_count,
                    self.track_step,
                ),
                self.video_track_count,
            )
            self.setY(
                _track_y(
                    target_track,
                    self.audio_track_count,
                    self.video_track_count,
                    self.track_step,
                )
            )
        elif self._mode == "trim_start":
            max_left_extension = (
                self._original_source_in / 1_000_000 * self.pixels_per_second
            )
            constrained = max(
                -max_left_extension, min(delta, self._original_width - min_width)
            )
            self.setX(self._original_x + constrained)
            self.setRect(0, 0, self._original_width - constrained, self.rect().height())
        else:
            source_remaining = (
                (self.media.duration_us - self._original_source_out)
                / 1_000_000
                * self.pixels_per_second
            )
            constrained = max(
                -(self._original_width - min_width), min(delta, source_remaining)
            )
            self.setRect(0, 0, self._original_width + constrained, self.rect().height())
        self.scene().update()

    def mouseReleaseEvent(self, event) -> None:
        super().mouseReleaseEvent(event)
        self.unsetCursor()
        if self._mode == "move":
            start_us = round(self.x() / self.pixels_per_second * 1_000_000)
            self.move_callback(
                self.clip.id,
                start_us,
                _media_track(
                    _track_from_y(
                        self.y() + self.rect().height() / 2,
                        self.audio_track_count,
                        self.video_track_count,
                        self.track_step,
                    ),
                    self.video_track_count,
                ),
            )
        elif self._mode == "trim_start":
            delta_px = self.x() - self._original_x
            delta_us = round(delta_px / self.pixels_per_second * 1_000_000)
            self.trim_start_callback(self.clip.id, self._original_source_in + delta_us)
        else:
            delta_px = self.rect().width() - self._original_width
            delta_us = round(delta_px / self.pixels_per_second * 1_000_000)
            self.trim_end_callback(self.clip.id, self._original_source_out + delta_us)


class TitleGraphicsItem(QGraphicsRectItem):
    """Selectable native title clip on a dedicated graphic video lane."""

    HANDLE_WIDTH = 9.0

    def __init__(
        self,
        title: TitleClip,
        pixels_per_second: float,
        audio_track_count: int,
        video_track_count: int,
        track_step: float = TRACK_STEP,
        move_callback: Callable[[str, int, int], None] | None = None,
        duration_callback: Callable[[str, int], None] | None = None,
    ) -> None:
        width = max(4.0, title.duration_us / 1_000_000 * pixels_per_second)
        super().__init__(QRectF(0, 0, width, _clip_height(track_step)))
        self.title = title
        self.pixels_per_second = max(0.0001, float(pixels_per_second))
        self.audio_track_count = audio_track_count
        self.video_track_count = video_track_count
        self.track_step = track_step
        self.move_callback = move_callback
        self.duration_callback = duration_callback
        self._resize_duration = False
        self._moving = False
        self._press_scene_x = 0.0
        self._original_x = self.x()
        self._fixed_y = self.y()
        self._original_width = width
        self._hovered_right = False
        self.setPos(
            title.timeline_start_us / 1_000_000 * pixels_per_second,
            _track_y(title.track, audio_track_count, video_track_count, track_step),
        )
        self.setFlags(
            QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
            | QGraphicsItem.GraphicsItemFlag.ItemIsFocusable
        )
        self.setZValue(14)
        self.setAcceptHoverEvents(True)
        self.setToolTip(
            "Titre natif • glissez pour le déplacer (aussi vers une autre piste) • tirez le bord droit pour sa durée"
        )

    def paint(self, painter: QPainter, option, widget=None) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor("#c15df4" if self.isSelected() else "#873fb0"))
        painter.setPen(QPen(QColor("#f0c3ff" if self.isSelected() else "#bc7dd9"), 1.2))
        painter.drawRoundedRect(self.rect(), 7, 7)
        painter.setPen(QColor("white"))
        painter.setFont(QFont("Segoe UI", 9, QFont.Weight.DemiBold))
        label = "T  " + (self.title.text.replace("\n", " ").strip() or "Titre")
        painter.drawText(
            self.rect().adjusted(10, 4, -10, -4),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            label,
        )
        if self.isSelected() or self._hovered_right:
            painter.fillRect(
                QRectF(
                    self.rect().right() - 3.0,
                    5.0,
                    2.0,
                    max(2.0, self.rect().height() - 10.0),
                ),
                QColor("#ffffff"),
            )

    def hoverMoveEvent(self, event) -> None:
        self._hovered_right = (
            event.pos().x() >= self.rect().width() - self.HANDLE_WIDTH
        )
        self.setCursor(
            Qt.CursorShape.SizeHorCursor
            if self._hovered_right
            else Qt.CursorShape.OpenHandCursor
        )
        self.update()
        super().hoverMoveEvent(event)

    def hoverLeaveEvent(self, event) -> None:
        self._hovered_right = False
        self.unsetCursor()
        self.update()
        super().hoverLeaveEvent(event)

    def mousePressEvent(self, event) -> None:
        super().mousePressEvent(event)
        self._resize_duration = (
            event.button() == Qt.MouseButton.LeftButton
            and event.pos().x() >= self.rect().width() - self.HANDLE_WIDTH
        )
        self._moving = (
            event.button() == Qt.MouseButton.LeftButton
            and not self._resize_duration
        )
        self._press_scene_x = event.scenePos().x()
        self._press_scene_y = event.scenePos().y()
        self._original_x = self.x()
        self._fixed_y = self.y()
        self._original_width = self.rect().width()
        if self._moving:
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def _video_track_at(self, y: float) -> int:
        """Piste vidéo sous la hauteur ``y`` (V0.12.5 : un texte change de piste)."""

        track = _track_from_y(
            y + self.rect().height() / 2,
            self.audio_track_count, self.video_track_count, self.track_step,
        )
        if track in {video_track_id(n) for n in range(1, max(1, int(self.video_track_count)) + 1)}:
            return int(track)
        return int(self.title.track)

    def mouseMoveEvent(self, event) -> None:
        if self._moving:
            delta = event.scenePos().x() - self._press_scene_x
            target_y = self._fixed_y + event.scenePos().y() - self._press_scene_y
            target_track = self._video_track_at(target_y)
            self.setPos(
                max(0.0, self._original_x + delta),
                _track_y(target_track, self.audio_track_count,
                         self.video_track_count, self.track_step),
            )
            if self.scene() is not None:
                self.scene().update()
            event.accept()
            return
        if not self._resize_duration:
            return super().mouseMoveEvent(event)
        delta = event.scenePos().x() - self._press_scene_x
        minimum_width = max(
            4.0, 40_000 / 1_000_000 * self.pixels_per_second
        )
        self.setRect(
            0.0,
            0.0,
            max(minimum_width, self._original_width + delta),
            self.rect().height(),
        )
        if self.scene() is not None:
            self.scene().update()
        event.accept()

    def mouseReleaseEvent(self, event) -> None:
        resizing = self._resize_duration
        moving = self._moving
        moved = abs(self.x() - self._original_x) >= 0.5
        title_id = str(self.title.id)
        track = self._video_track_at(self.y()) if moving else int(self.title.track)
        moved = moved or track != int(self.title.track)
        timeline_start_us = max(
            0,
            round(self.x() / self.pixels_per_second * 1_000_000),
        )
        duration_us = max(
            40_000,
            round(self.rect().width() / self.pixels_per_second * 1_000_000),
        )
        self._resize_duration = False
        self._moving = False
        self.unsetCursor()
        super().mouseReleaseEvent(event)
        # The callback rebuilds the scene and destroys this C++ item. Never
        # access self after invoking it (same lifetime rule as transitions).
        if resizing and self.duration_callback is not None:
            self.duration_callback(title_id, duration_us)
        elif moving and moved and self.move_callback is not None:
            self.move_callback(title_id, timeline_start_us, track)


class SubtitleGraphicsItem(QGraphicsRectItem):
    """One cue on Cuvio's dedicated, non-destructive subtitle lane."""

    HANDLE_WIDTH = 9.0

    def __init__(
        self,
        cue: SubtitleCue,
        pixels_per_second: float,
        audio_track_count: int,
        video_track_count: int,
        track_step: float = TRACK_STEP,
        *,
        locked: bool = False,
        visible: bool = True,
        timing_callback: Callable[[str, int, int], None] | None = None,
    ) -> None:
        width = max(4.0, (cue.end_us - cue.start_us) / 1_000_000 * pixels_per_second)
        super().__init__(QRectF(0, 0, width, _clip_height(track_step)))
        self.cue = cue
        self.pixels_per_second = max(0.0001, float(pixels_per_second))
        self.locked = bool(locked)
        self.track_visible = bool(visible)
        self.timing_callback = timing_callback
        self._resizing = False
        self._moving = False
        self._press_scene_x = 0.0
        self._original_x = 0.0
        self._original_width = width
        self._hovered_right = False
        self.setPos(
            cue.start_us / 1_000_000 * pixels_per_second,
            _track_y(
                SUBTITLE_TRACK_ID,
                audio_track_count,
                video_track_count,
                track_step,
            ),
        )
        self.setFlags(
            QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
            | QGraphicsItem.GraphicsItemFlag.ItemIsFocusable
        )
        self.setZValue(18)
        self.setAcceptHoverEvents(True)
        self.setToolTip(
            "Sous-titre verrouillé" if self.locked else
            "Sous-titre • glissez pour le déplacer • tirez le bord droit pour sa durée"
        )

    def paint(self, painter: QPainter, option, widget=None) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.track_visible:
            fill = QColor("#274a52" if self.isSelected() else "#24343a")
            border = QColor("#6a929b")
        else:
            fill = QColor("#27a8bd" if self.isSelected() else "#176b7c")
            border = QColor("#8ee8f2" if self.isSelected() else "#4eb6c5")
        painter.setBrush(fill)
        painter.setPen(QPen(border, 1.2))
        painter.drawRoundedRect(self.rect(), 7, 7)
        painter.setPen(QColor("#f5fdff" if self.track_visible else "#9aadb2"))
        painter.setFont(QFont("Segoe UI", 9, QFont.Weight.DemiBold))
        prefix = "ST 🔒  " if self.locked else "ST  "
        label = prefix + (self.cue.text.replace("\n", " ").strip() or "Sous-titre")
        painter.drawText(
            self.rect().adjusted(10, 4, -10, -4),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            label,
        )
        if not self.locked and (self.isSelected() or self._hovered_right):
            painter.fillRect(
                QRectF(
                    self.rect().right() - 3.0,
                    5.0,
                    2.0,
                    max(2.0, self.rect().height() - 10.0),
                ),
                QColor("#ffffff"),
            )

    def hoverMoveEvent(self, event) -> None:
        if self.locked:
            self.setCursor(Qt.CursorShape.ArrowCursor)
        else:
            self._hovered_right = (
                event.pos().x() >= self.rect().width() - self.HANDLE_WIDTH
            )
            self.setCursor(
                Qt.CursorShape.SizeHorCursor
                if self._hovered_right else Qt.CursorShape.OpenHandCursor
            )
        self.update()
        super().hoverMoveEvent(event)

    def hoverLeaveEvent(self, event) -> None:
        self._hovered_right = False
        self.unsetCursor()
        self.update()
        super().hoverLeaveEvent(event)

    def mousePressEvent(self, event) -> None:
        super().mousePressEvent(event)
        if self.locked or event.button() != Qt.MouseButton.LeftButton:
            return
        self._resizing = event.pos().x() >= self.rect().width() - self.HANDLE_WIDTH
        self._moving = not self._resizing
        self._press_scene_x = event.scenePos().x()
        self._original_x = self.x()
        self._original_width = self.rect().width()
        if self._moving:
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, event) -> None:
        if self.locked:
            return super().mouseMoveEvent(event)
        delta = event.scenePos().x() - self._press_scene_x
        if self._moving:
            self.setX(max(0.0, self._original_x + delta))
            event.accept()
            return
        if self._resizing:
            minimum = max(4.0, 40_000 / 1_000_000 * self.pixels_per_second)
            self.setRect(
                0.0, 0.0, max(minimum, self._original_width + delta), self.rect().height()
            )
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        moving = self._moving
        resizing = self._resizing
        moved = abs(self.x() - self._original_x) >= 0.5
        resized = abs(self.rect().width() - self._original_width) >= 0.5
        cue_id = str(self.cue.id)
        start_us = max(0, round(self.x() / self.pixels_per_second * 1_000_000))
        duration_us = max(
            40_000,
            round(self.rect().width() / self.pixels_per_second * 1_000_000),
        )
        if moving:
            end_us = start_us + (self.cue.end_us - self.cue.start_us)
        else:
            start_us = self.cue.start_us
            end_us = start_us + duration_us
        self._moving = False
        self._resizing = False
        self.unsetCursor()
        super().mouseReleaseEvent(event)
        if self.timing_callback is not None and (
            (moving and moved) or (resizing and resized)
        ):
            self.timing_callback(cue_id, start_us, end_us)


class CutGraphicsItem(QGraphicsRectItem):
    """Wide, easy-to-hit target for an edit point between adjacent clips."""

    HIT_WIDTH = 12.0

    def __init__(
        self,
        cut_us: int,
        track: int,
        outgoing_clip_id: str,
        incoming_clip_id: str,
        pixels_per_second: float,
        audio_track_count: int,
        video_track_count: int,
        track_step: float,
        callback: Callable[[int, int, str, str], None],
    ) -> None:
        height = _clip_height(track_step)
        super().__init__(QRectF(0, 0, self.HIT_WIDTH, height))
        self.cut_us = int(cut_us)
        self.track = int(track)
        self.outgoing_clip_id = str(outgoing_clip_id)
        self.incoming_clip_id = str(incoming_clip_id)
        self.callback = callback
        self.active = False
        self.hovered = False
        x = self.cut_us / 1_000_000 * float(pixels_per_second)
        self.setPos(
            x - self.HIT_WIDTH / 2,
            _track_y(track, audio_track_count, video_track_count, track_step),
        )
        self.setAcceptHoverEvents(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setZValue(30)
        self.setToolTip("Coupe entre deux clips — cliquez pour y appliquer une transition")

    @property
    def key(self) -> tuple[int, int, str, str]:
        return self.cut_us, self.track, self.outgoing_clip_id, self.incoming_clip_id

    def set_active(self, active: bool) -> None:
        if self.active != bool(active):
            self.active = bool(active)
            self.update()

    def paint(self, painter: QPainter, option, widget=None) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        center = self.rect().center().x()
        if self.active or self.hovered:
            painter.fillRect(
                self.rect(),
                QColor(70, 143, 255, 58 if self.active else 34),
            )
        color = QColor("#ab7dfa" if self.active else "#52627a")
        painter.setPen(QPen(color, 2.0 if self.active else 1.0))
        painter.drawLine(QPointF(center, 1), QPointF(center, self.rect().height() - 1))
        if self.active or self.hovered:
            diamond = QPolygonF([
                QPointF(center, 1),
                QPointF(center + 4, 5),
                QPointF(center, 9),
                QPointF(center - 4, 5),
            ])
            painter.setBrush(QColor("#9156f8"))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawPolygon(diamond)

    def hoverEnterEvent(self, event) -> None:
        self.hovered = True
        self.update()
        super().hoverEnterEvent(event)

    def hoverLeaveEvent(self, event) -> None:
        self.hovered = False
        self.update()
        super().hoverLeaveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.callback(*self.key)
            event.accept()
            return
        super().mousePressEvent(event)


class TransitionGraphicsItem(QGraphicsRectItem):
    HANDLE_WIDTH = 7.0

    def __init__(
        self,
        transition: TimelineTransition,
        project: Project,
        pixels_per_second: float,
        audio_track_count: int,
        video_track_count: int,
        track_step: float,
        duration_callback: Callable[[str, int], None],
    ) -> None:
        self.transition = transition
        self.project = project
        self.pixels_per_second = float(pixels_per_second)
        self.duration_callback = duration_callback
        window = transition_window_us(project, transition) or (0, transition.duration_us)
        start_us, end_us = window
        width = max(12.0, (end_us - start_us) / 1_000_000 * self.pixels_per_second)
        left_index = project.timeline.clip_index(transition.outgoing_clip_id)
        track = project.timeline.clips[left_index].track if left_index >= 0 else 0
        height = max(16.0, min(24.0, _clip_height(track_step) * 0.38))
        super().__init__(QRectF(0, 0, width, height))
        self.setPos(
            start_us / 1_000_000 * self.pixels_per_second,
            _track_y(track, audio_track_count, video_track_count, track_step) + 3.0,
        )
        self.setFlags(
            QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
            | QGraphicsItem.GraphicsItemFlag.ItemIsFocusable
        )
        self.setAcceptHoverEvents(True)
        self.setZValue(35)
        self._mode = "none"
        self._press_x = 0.0
        self._original_width = width
        self._original_duration = int(transition.duration_us)
        self.setToolTip(
            f"{transition_label(transition.kind)} • "
            f"{transition.duration_us / 1_000_000:.2f} s • "
            "double-cliquez pour modifier"
        )

    def paint(self, painter: QPainter, option, widget=None) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        fill = QColor("#9c63e8" if self.isSelected() else "#6e47a7")
        painter.setBrush(fill)
        painter.setPen(QPen(QColor("#d9c4ff"), 1.1))
        painter.drawRoundedRect(self.rect(), 4, 4)
        painter.fillRect(QRectF(0, 0, 2, self.rect().height()), QColor("#e9ddff"))
        painter.fillRect(QRectF(self.rect().width()-2, 0, 2, self.rect().height()), QColor("#e9ddff"))
        if self.rect().width() > 36:
            painter.setPen(QColor("white"))
            painter.setFont(QFont("Segoe UI", 7, QFont.Weight.DemiBold))
            label = transition_label(self.transition.kind)
            painter.drawText(
                self.rect().adjusted(5, 1, -5, -1),
                Qt.AlignmentFlag.AlignCenter,
                label,
            )

    def hoverMoveEvent(self, event) -> None:
        x = event.pos().x()
        if x <= self.HANDLE_WIDTH or x >= self.rect().width() - self.HANDLE_WIDTH:
            self.setCursor(Qt.CursorShape.SizeHorCursor)
        else:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        super().hoverMoveEvent(event)

    def mousePressEvent(self, event) -> None:
        super().mousePressEvent(event)
        x = event.pos().x()
        if x <= self.HANDLE_WIDTH:
            self._mode = "left"
        elif x >= self.rect().width() - self.HANDLE_WIDTH:
            self._mode = "right"
        else:
            self._mode = "none"
        self._press_x = event.scenePos().x()
        self._original_width = self.rect().width()
        self._original_duration = int(self.transition.duration_us)

    def mouseMoveEvent(self, event) -> None:
        if self._mode == "none":
            return super().mouseMoveEvent(event)
        delta = event.scenePos().x() - self._press_x
        # Both edge handles resize duration. For end-aligned dissolves the left
        # edge moves; centred colour fades keep their visual centre on rebuild.
        if self._mode == "left":
            proposed_width = max(8.0, self._original_width - delta)
        else:
            proposed_width = max(8.0, self._original_width + delta)
        self.setRect(0, 0, proposed_width, self.rect().height())
        self.scene().update()

    def mouseReleaseEvent(self, event) -> None:
        super().mouseReleaseEvent(event)
        mode = self._mode
        transition_id = str(self.transition.id)
        duration = None
        if mode != "none":
            ratio = self.rect().width() / max(1.0, self._original_width)
            duration = max(80_000, round(self._original_duration * ratio))
        # The callback rebuilds the scene and therefore destroys this C++
        # QGraphicsItem.  Finish every operation on self *before* invoking it.
        # V32.7 called unsetCursor afterwards and crashed through a deleted
        # TransitionGraphicsItem wrapper on Windows.
        self._mode = "none"
        self.unsetCursor()
        if duration is not None:
            self.duration_callback(transition_id, duration)



class TimelineView(QGraphicsView):
    seekRequested = Signal(object)
    # V0.11.1 : l'image suit la tête de lecture pendant qu'on la fait glisser.
    scrubRequested = Signal(object)
    # V0.9.0.1 : espace vide sélectionné puis Suppr -> (piste, début, fin).
    gapCloseRequested = Signal(int, object, object)
    selectionChanged = Signal(object)
    moveRequested = Signal(object, str, object, int)
    trimStartRequested = Signal(str, object)
    trimEndRequested = Signal(str, object)
    deleteRequested = Signal(object)
    rippleDeleteRequested = Signal(object)
    insertMediaRequested = Signal(str, object, int)
    insertMediaListRequested = Signal(list, object, int)
    soundDropRequested = Signal(list, object, int)    # V0.17.0 : sons de la bibliothèque
    freezeFrameRequested = Signal()
    keyframeMoveRequested = Signal(str, object, object)
    keyframeDeleteRequested = Signal(str, object)
    keyframeSelected = Signal(str, object)
    followSuspendedChanged = Signal(bool)
    zoomChanged = Signal(float)
    trackZoomChanged = Signal(float)
    maximizeRequested = Signal()
    transitionDurationRequested = Signal(str, object)
    transitionRemoveRequested = Signal(str)
    transitionDropRequested = Signal(str, object, int, object)
    transitionSelected = Signal(object)
    transitionEditRequested = Signal(str)
    editPointSelected = Signal(object)
    titleSelected = Signal(object)
    titleDeleteRequested = Signal(str)
    titleBehindSubjectRequested = Signal(str, bool)  # V0.12.4 : clic droit
    markerEditRequested = Signal(str)                 # V0.14.4 : double-clic sur un marqueur
    titleDurationRequested = Signal(str, object)
    titleMoveRequested = Signal(str, object, int)
    subtitleSelected = Signal(object)
    subtitleDeleteRequested = Signal(str)
    # V0.4.9.3 : several captions at once (Ctrl+clic or rubber band).
    subtitlesDeleteRequested = Signal(object)
    subtitleTimingRequested = Signal(str, object, object)
    subtitleEditRequested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setScene(QGraphicsScene(self))
        self.setMinimumHeight(90)
        self.setFrameShape(QGraphicsView.Shape.NoFrame)
        self.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setDragMode(QGraphicsView.DragMode.RubberBandDrag)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setBackgroundBrush(QColor("#181522"))
        self.setAcceptDrops(True)

        self.project: Project | None = None
        # V0.14.1 : le registre de commandes fournit les menus clic droit.
        self.command_center = None
        self.title_menu_extender = None   # V0.14.6 : (menu, title_id)
        self._scene_layout_key = None
        self.pixels_per_second = 90.0
        self.track_zoom_percent = 100.0
        self.track_step = TRACK_STEP
        self.position_us = 0
        self.snap_enabled = True
        self.waveforms: dict[str, list[float]] = {}
        self.clip_thumbnails: dict[str, QPixmap] = {}
        self._playhead = None
        self._scrubbing = False
        self._scrub_position_us = 0
        self._scrub_targets = None
        self._scrub_emit_timer = QTimer(self)
        self._scrub_emit_timer.setSingleShot(True)
        self._scrub_emit_timer.setInterval(30)
        self._scrub_emit_timer.timeout.connect(
            lambda: self.scrubRequested.emit(self._scrub_position_us)
        )
        self._selected_clip_ids: list[str] = []
        self._selected_keyframe: tuple[str, int] | None = None
        self._selected_transition_id: str | None = None
        self._selected_title_id: str | None = None
        self._selected_gap: tuple[int, int, int] | None = None
        self._gap_item = None
        self._selected_subtitle_id: str | None = None
        self._selected_cut: tuple[int, int, str, str] | None = None
        self._scene_rebuilding = False
        self._preview_ranges: list[tuple[str, int, int]] = []
        self._scene_preview_points: list[tuple[str, int]] = []
        self._scene_height = 258.0
        self.follow_playhead_enabled = True
        self._playing = False
        self._follow_suspended = False
        self._follow_scroll_update = False
        self._zoom_recenter_token = 0
        self._pan_origin = None
        self._wheel_zoom = QTimer(self)
        self._wheel_zoom.setSingleShot(True)
        self._wheel_zoom.setInterval(24)
        self._wheel_zoom.timeout.connect(self._apply_wheel_zoom)
        self._wheel_steps = 0.0
        self._pointer_x = 0.0
        self.scene().selectionChanged.connect(self._on_selection_changed)
        self.horizontalScrollBar().sliderPressed.connect(self._suspend_follow)
        self.horizontalScrollBar().actionTriggered.connect(
            lambda _action: self._suspend_follow()
        )

    @property
    def selected_clip_ids(self) -> list[str]:
        return list(self._selected_clip_ids)

    @property
    def selected_keyframe(self) -> tuple[str, int] | None:
        return self._selected_keyframe

    @property
    def selected_transition_id(self) -> str | None:
        return self._selected_transition_id

    @property
    def selected_title_id(self) -> str | None:
        return self._selected_title_id

    @property
    def selected_subtitle_id(self) -> str | None:
        return self._selected_subtitle_id

    @property
    def selected_subtitle_ids(self) -> list[str]:
        """Every selected caption, in time order."""

        items = [
            item for item in self.scene().selectedItems()
            if isinstance(item, SubtitleGraphicsItem)
        ]
        items.sort(key=lambda item: item.cue.start_us)
        return [str(item.cue.id) for item in items]

    @property
    def selected_cut(self) -> tuple[int, int, str, str] | None:
        return self._selected_cut

    def select_cut(
        self,
        cut_us: int | None,
        track: int | None = None,
        outgoing_clip_id: str | None = None,
        incoming_clip_id: str | None = None,
        *,
        seek: bool = True,
    ) -> None:
        target = None
        if (
            cut_us is not None
            and track is not None
            and outgoing_clip_id
            and incoming_clip_id
        ):
            target = (
                int(cut_us), int(track),
                str(outgoing_clip_id), str(incoming_clip_id),
            )
        found = False
        for item in self.scene().items():
            if isinstance(item, CutGraphicsItem):
                active = target is not None and item.key == target
                item.set_active(active)
                found = found or active
        self._selected_cut = target if found else None
        if self._selected_cut is not None:
            self.scene().clearSelection()
            self._selected_clip_ids = []
            self._selected_keyframe = None
            self._selected_transition_id = None
            self._selected_title_id = None
            self._selected_subtitle_id = None
            self.selectionChanged.emit([])
            self.transitionSelected.emit(None)
            self.titleSelected.emit(None)
            self.subtitleSelected.emit(None)
            self.editPointSelected.emit(self._selected_cut)
            if seek:
                self.set_position(self._selected_cut[0])
                self.seekRequested.emit(self._selected_cut[0])

    def select_transition(self, transition_id: str | None) -> None:
        if transition_id:
            self.select_cut(None, seek=False)
        target = str(transition_id) if transition_id else None
        found = False
        scene = self.scene()
        was_blocked = scene.blockSignals(True)
        try:
            # Selection changes are a single transaction.  Without this
            # guard, setSelected() synchronously emitted selectionChanged;
            # MainWindow then re-entered this view while an earlier item list
            # still contained wrappers deleted by a timeline rebuild.
            for item in tuple(scene.items()):
                if isinstance(item, TransitionGraphicsItem):
                    selected = item.transition.id == target
                    item.setSelected(selected)
                    found = found or selected
                elif target is not None and isinstance(item, ClipGraphicsItem):
                    item.setSelected(False)
                elif target is not None and isinstance(item, TitleGraphicsItem):
                    item.setSelected(False)
                elif target is not None and isinstance(item, SubtitleGraphicsItem):
                    item.setSelected(False)
        finally:
            scene.blockSignals(was_blocked)
        if target is not None and found:
            had_clips = bool(self._selected_clip_ids)
            self._selected_clip_ids = []
            self._selected_keyframe = None
            self._selected_title_id = None
            self._selected_subtitle_id = None
            if had_clips:
                self.selectionChanged.emit([])
            self.titleSelected.emit(None)
            self.subtitleSelected.emit(None)
        self._selected_transition_id = target if found else None
        self.transitionSelected.emit(self._selected_transition_id)

    def sizeHint(self) -> QSize:
        return QSize(900, 180)

    @staticmethod
    def _layout_key(project: Project) -> tuple:
        return (
            project.id,
            project.timeline.video_track_count,
            project.timeline.audio_track_count,
            project.settings.fps_numerator, project.settings.fps_denominator,
            tuple(
                (
                    clip.id,
                    clip.media_id,
                    clip.track,
                    clip.timeline_start_us,
                    clip.source_in_us,
                    clip.source_out_us,
                    clip.duration_us, clip.linked_video_id,
                    tuple(
                        (name, tuple(point.time_us for point in points))
                        for name, points in sorted(clip.property_keyframes.items())
                    ),
                )
                for clip in project.timeline.clips
            ),
            tuple(
                (transition.id, transition.kind, transition.outgoing_clip_id,
                 transition.incoming_clip_id, transition.duration_us, transition.alignment)
                for transition in project.timeline.transitions
            ),
            tuple(
                (title.id, title.track, title.timeline_start_us, title.duration_us)
                for title in project.timeline.title_clips
            ),
            tuple(
                (cue.id, cue.start_us, cue.end_us)
                for cue in project.subtitles
            ),
            (
                project.subtitle_track.visible,
                project.subtitle_track.locked,
                project.subtitle_track.burn_in,
            ),
        )

    def set_project(self, project: Project) -> None:
        layout_key = self._layout_key(project)
        if layout_key == self._scene_layout_key:
            self.project = project
            clips = {clip.id: clip for clip in project.timeline.clips}
            media = project.media
            titles = {t.id: t for t in project.timeline.title_clips}
            transitions = {t.id: t for t in project.timeline.transitions}
            cues = {c.id: c for c in project.subtitles}
            for item in self.scene().items():
                if isinstance(item, ClipGraphicsItem) and item.clip.id in clips:
                    item.clip = clips[item.clip.id]
                    item.media = media.get(item.clip.media_id, item.media)
                    item.update()
                elif (
                    isinstance(item, KeyframeGraphicsItem)
                    and item.clip.id in clips
                ):
                    item.clip = clips[item.clip.id]
                    item.update()
                elif isinstance(item, TransitionGraphicsItem):
                    if item.transition.id in transitions:
                        item.transition = transitions[item.transition.id]
                        item.project = project
                        item.update()
                elif isinstance(item, TitleGraphicsItem):
                    if item.title.id in titles:
                        item.title = titles[item.title.id]
                        item.update()
                elif isinstance(item, SubtitleGraphicsItem):
                    cue = cues.get(item.cue.id)
                    if cue is not None:
                        item.cue = cue
                        item.locked = bool(project.subtitle_track.locked)
                        item.track_visible = bool(project.subtitle_track.visible)
                        item.update()
            return
        self.project = project
        self._scene_layout_key = layout_key
        self.rebuild()

    def set_waveform(self, media_id: str, waveform: list[float]) -> None:
        self.waveforms[media_id] = waveform
        for item in getattr(self, "_clip_items", {}).values():
            if item.clip.media_id == media_id:
                item.waveform = waveform
                item._peaks_cache = None
                item.update()

    def _clip_item(self, clip_id: str):
        """V0.19.3 : l'élément d'un plan sans parcourir toute la scène (une séquence
        multicam de 150 plans : 150 × 150 éléments à chaque vignette, 0,5 s de gel)."""

        if hasattr(self, "_clip_items"):
            return self._clip_items.get(str(clip_id))
        for candidate in self.scene().items():
            if isinstance(candidate, ClipGraphicsItem) and candidate.clip.id == str(clip_id):
                return candidate
        return None

    def set_clip_thumbnail(self, clip_id: str, pixmap: QPixmap | None) -> None:
        if pixmap is None or pixmap.isNull():
            self.clip_thumbnails.pop(str(clip_id), None)
        else:
            self.clip_thumbnails[str(clip_id)] = pixmap
        item = self._clip_item(clip_id)
        if item is not None:
            item.thumbnail = self.clip_thumbnails.get(str(clip_id))
            item.update()

    def preview_clip_volume(self, clip_id: str, volume_db: float) -> None:
        item = self._clip_item(clip_id)
        if item is not None:
            item.preview_volume_db = float(volume_db)
            item.update()

    def set_silence_preview_ranges(
        self,
        ranges: list[tuple[str, int, int]],
    ) -> None:
        normalized = [
            (str(clip_id), max(0, int(start)), max(0, int(end)))
            for clip_id, start, end in ranges
            if int(end) > int(start)
        ]
        if normalized == self._preview_ranges:
            return
        self._preview_ranges = normalized
        self.rebuild()

    def set_scene_preview_points(self, points: list[tuple[str, int]]) -> None:
        normalized = [
            (str(clip_id), max(0, int(time_us)))
            for clip_id, time_us in points
        ]
        if normalized == self._scene_preview_points:
            return
        self._scene_preview_points = normalized
        self.rebuild()

    def set_pixels_per_second(
        self,
        value: float,
        *,
        anchor_playhead: bool = True,
        pointer_x: float | None = None,
    ) -> None:
        self._wheel_zoom.stop()
        self._wheel_steps = 0.0
        self._zoom_recenter_token += 1
        old_value = self.pixels_per_second
        new_value = max(self.minimum_pixels_per_second(), min(float(value), MAX_PIXELS_PER_SECOND))
        if abs(new_value - old_value) < 0.000001:
            if not anchor_playhead:
                self._follow_scroll_update = True
                try:
                    self.horizontalScrollBar().setValue(0)
                finally:
                    self._follow_scroll_update = False
            return
        bar = self.horizontalScrollBar()
        viewport_width = self.viewport().width()
        pointer_time = ((bar.value() + pointer_x) / old_value if pointer_x is not None else None)
        self.pixels_per_second = new_value
        self.rebuild()
        if pointer_time is not None:
            target = round(pointer_time * new_value - pointer_x)
        elif anchor_playhead:
            target = centered_zoom_scroll_value(
                playhead_us=self.position_us,
                new_pixels_per_second=new_value,
                viewport_width=viewport_width,
                maximum_scroll=bar.maximum(),
            )
        else:
            target = 0
        self._follow_scroll_update = True
        try:
            bar.setValue(target)
        finally:
            self._follow_scroll_update = False
        recenter_token = self._zoom_recenter_token
        if anchor_playhead and pointer_x is None:
            # QGraphicsView refreshes the scrollbar range after the scene has
            # been rebuilt. Reapply the centring on the next event-loop turn;
            # otherwise a zoom near the end can be clamped to the old range
            # and leave the playhead completely outside the visible page.
            QTimer.singleShot(
                0,
                lambda: self._finish_zoom_recenter(recenter_token),
            )
        self.zoomChanged.emit(self.pixels_per_second)

    def _apply_wheel_zoom(self) -> None:
        if self._wheel_steps:
            self._suspend_follow()
            factor = 1.20 ** max(-50, min(50, self._wheel_steps))
            self.set_pixels_per_second(self.pixels_per_second * factor, pointer_x=self._pointer_x)

    def pan_to_time(self, position_us: int, *, manual: bool = True) -> None:
        self._zoom_recenter_token += 1
        if manual:
            self._suspend_follow()
        else:
            self._set_follow_suspended(False)
        x = position_us * self.pixels_per_second / 1e6
        self.horizontalScrollBar().setValue(round(x - self.viewport().width() / 2))

    def _finish_zoom_recenter(self, token: int) -> None:
        if token != self._zoom_recenter_token:
            return
        bar = self.horizontalScrollBar()
        target = centered_zoom_scroll_value(
            playhead_us=self.position_us,
            new_pixels_per_second=self.pixels_per_second,
            viewport_width=self.viewport().width(),
            maximum_scroll=bar.maximum(),
        )
        self._follow_scroll_update = True
        try:
            bar.setValue(target)
        finally:
            self._follow_scroll_update = False

    def minimum_pixels_per_second(self) -> float:
        """V0.9.3 : le zoom arrière va jusqu'à montrer tout le montage.

        L'ancien minimum fixe (2 px/s) ne laissait voir que ~11 min d'un
        montage de 26 min.
        """

        if self.project is None or self.project.timeline.duration_us <= 0:
            return MIN_PIXELS_PER_SECOND
        seconds = self.project.timeline.duration_us / 1_000_000
        fit = (max(180, self.viewport().width()) - 48) / seconds
        return max(0.005, min(MIN_PIXELS_PER_SECOND, fit))

    def fit_timeline(self) -> float:
        if self.project is None or self.project.timeline.duration_us <= 0:
            value = 90.0
        else:
            seconds = self.project.timeline.duration_us / 1_000_000
            value = (max(180, self.viewport().width()) - 48) / seconds
        self.set_pixels_per_second(value, anchor_playhead=False)
        return self.pixels_per_second

    def set_track_zoom_percent(self, value: float) -> None:
        percent = max(
            MIN_TRACK_ZOOM_PERCENT,
            min(MAX_TRACK_ZOOM_PERCENT, float(value)),
        )
        if abs(percent - self.track_zoom_percent) < 0.000001:
            return
        self.track_zoom_percent = percent
        self.track_step = track_step_from_zoom(percent)
        self.rebuild()
        self.trackZoomChanged.emit(self.track_zoom_percent)

    def fit_tracks(self) -> float:
        if self.project is None:
            value = 100.0
        else:
            count = len(
                _track_order(
                    self.project.timeline.audio_track_count,
                    self.project.timeline.video_track_count,
                )
            )
            value = track_zoom_for_height(self.viewport().height(), count)
        self.set_track_zoom_percent(value)
        self.verticalScrollBar().setValue(0)
        return self.track_zoom_percent

    def set_snap_enabled(self, enabled: bool) -> None:
        self.snap_enabled = bool(enabled)

    def set_follow_enabled(self, enabled: bool) -> None:
        self.follow_playhead_enabled = bool(enabled)
        self._set_follow_suspended(False)
        if self.follow_playhead_enabled:
            self._follow_playhead(force_visible=True)

    def set_playing(self, playing: bool) -> None:
        was_playing = self._playing
        self._playing = bool(playing)
        if self._playing and not was_playing:
            self._set_follow_suspended(False)
            self._follow_playhead(force_visible=True)

    def set_position(self, position_us: int) -> None:
        self.position_us = max(0, int(position_us))
        if self._playhead is not None:
            x = self.position_us / 1_000_000 * self.pixels_per_second
            # QGraphicsLineItem invalidates its own old/new bounds.  Repainting
            # the *entire* timeline viewport on every playback UI tick competed
            # directly with the monitor paint on Windows.
            self._playhead.setLine(x, 18, x, self._scene_height - 10)
            self._follow_playhead()
        if not self._playing:
            self.viewport().update()

    def _follow_playhead(self, *, force_visible: bool = False) -> None:
        if not self.follow_playhead_enabled or self._follow_suspended:
            return
        # En pause, un clic près du bord ne doit jamais déplacer la règle.
        force_visible = force_visible or not self._playing
        if self._scrubbing:
            # V0.4.9.3: scrolling under the mouse while clicking the ruler
            # moved the time under the cursor (click at 15 s → seek to 26 s
            # with « Suivi » on).  The view follows again on release.
            return
        bar = self.horizontalScrollBar()
        target = followed_scroll_value(
            playhead_x=self.position_us / 1_000_000 * self.pixels_per_second,
            current_scroll=bar.value(),
            viewport_width=self.viewport().width(),
            maximum_scroll=bar.maximum(),
            force_visible=force_visible,
        )
        if target == bar.value():
            return
        self._follow_scroll_update = True
        try:
            bar.setValue(target)
        finally:
            self._follow_scroll_update = False

    def _suspend_follow(self) -> None:
        if self._playing and self.follow_playhead_enabled and not self._follow_scroll_update:
            self._set_follow_suspended(True)

    def _set_follow_suspended(self, suspended: bool) -> None:
        suspended = bool(suspended)
        if self._follow_suspended == suspended:
            return
        self._follow_suspended = suspended
        self.followSuspendedChanged.emit(suspended)

    def select_all_clips(self) -> None:
        for item in self.scene().items():
            if isinstance(item, ClipGraphicsItem):
                item.setSelected(True)

    def select_clip_ids(self, clip_ids: list[str]) -> None:
        ids = set(clip_ids)
        scene = self.scene()
        was_blocked = scene.blockSignals(True)
        try:
            for item in tuple(scene.items()):
                if isinstance(item, ClipGraphicsItem):
                    item.setSelected(item.clip.id in ids)
                elif ids and isinstance(
                    item,
                    (TitleGraphicsItem, SubtitleGraphicsItem, TransitionGraphicsItem),
                ):
                    item.setSelected(False)
        finally:
            scene.blockSignals(was_blocked)
        self._on_selection_changed()

    def select_title(self, title_id: str | None) -> None:
        target = str(title_id) if title_id else None
        scene = self.scene()
        found = False
        was_blocked = scene.blockSignals(True)
        try:
            for item in tuple(scene.items()):
                if isinstance(item, TitleGraphicsItem):
                    active = target is not None and item.title.id == target
                    item.setSelected(active)
                    found = found or active
                elif target is not None and isinstance(
                    item,
                    (ClipGraphicsItem, SubtitleGraphicsItem, TransitionGraphicsItem),
                ):
                    item.setSelected(False)
        finally:
            scene.blockSignals(was_blocked)
        self._selected_title_id = target if found else None
        if self._selected_title_id:
            self._selected_clip_ids = []
            self._selected_transition_id = None
            self._selected_subtitle_id = None
            self.selectionChanged.emit([])
            self.transitionSelected.emit(None)
            self.subtitleSelected.emit(None)
        self.titleSelected.emit(self._selected_title_id)

    def select_subtitle(self, cue_id: str | None) -> None:
        if cue_id:
            self.select_cut(None, seek=False)
        target = str(cue_id) if cue_id else None
        scene = self.scene()
        found = False
        was_blocked = scene.blockSignals(True)
        try:
            for item in tuple(scene.items()):
                if isinstance(item, SubtitleGraphicsItem):
                    active = target is not None and item.cue.id == target
                    item.setSelected(active)
                    found = found or active
                elif target is not None and isinstance(
                    item,
                    (ClipGraphicsItem, TitleGraphicsItem, TransitionGraphicsItem),
                ):
                    item.setSelected(False)
        finally:
            scene.blockSignals(was_blocked)
        self._selected_subtitle_id = target if found else None
        if self._selected_subtitle_id:
            self._selected_clip_ids = []
            self._selected_transition_id = None
            self._selected_title_id = None
            self.selectionChanged.emit([])
            self.transitionSelected.emit(None)
            self.titleSelected.emit(None)
        self.subtitleSelected.emit(self._selected_subtitle_id)

    def rebuild(self) -> None:
        previous_ids = list(self._selected_clip_ids)
        previous_transition_id = self._selected_transition_id
        previous_cut = self._selected_cut
        previous_title_id = self._selected_title_id
        previous_subtitle_id = self._selected_subtitle_id
        scene = self.scene()
        was_blocked = scene.blockSignals(True)
        self._scene_rebuilding = True
        try:
            self._rebuild_scene(
                set(previous_ids),
                previous_transition_id,
                previous_cut,
                previous_title_id,
                previous_subtitle_id,
            )
        finally:
            self._scene_rebuilding = False
            scene.blockSignals(was_blocked)
        # V0.9.3 : la scène correspond maintenant à ce projet. Le
        # « projectChanged » qui suit chaque modification (après
        # « timelineChanged ») ne reconstruit plus tout une seconde fois.
        self._scene_layout_key = (
            self._layout_key(self.project) if self.project is not None else None
        )
        self._gap_item = None
        if self._selected_gap is not None:
            # L'espace peut avoir disparu (refermé, clip déplacé).
            track, start, end = self._selected_gap
            found = self.gap_at(track, (start + end) // 2)
            self._selected_gap = found if found == self._selected_gap else None
            self._draw_selected_gap()

        selected_items = sorted(
            (
                item
                for item in scene.selectedItems()
                if isinstance(item, ClipGraphicsItem)
            ),
            key=lambda item: item.clip.timeline_start_us,
        )
        current_ids = [item.clip.id for item in selected_items]
        self._selected_clip_ids = current_ids
        if current_ids != previous_ids:
            self.selectionChanged.emit(self.selected_clip_ids)
        title_items = [
            item for item in scene.selectedItems()
            if isinstance(item, TitleGraphicsItem)
        ]
        current_title_id = title_items[0].title.id if title_items else None
        if current_title_id != previous_title_id:
            self._selected_title_id = current_title_id
            self.titleSelected.emit(current_title_id)
        subtitle_items = [
            item for item in scene.selectedItems()
            if isinstance(item, SubtitleGraphicsItem)
        ]
        current_subtitle_id = subtitle_items[0].cue.id if subtitle_items else None
        if current_subtitle_id != previous_subtitle_id:
            self._selected_subtitle_id = current_subtitle_id
            self.subtitleSelected.emit(current_subtitle_id)

    def _rebuild_scene(
        self,
        previous_selection: set[str],
        previous_transition_id: str | None = None,
        previous_cut: tuple[int, int, str, str] | None = None,
        previous_title_id: str | None = None,
        previous_subtitle_id: str | None = None,
    ) -> None:
        self.scene().clear()
        self._clip_items = {}
        self._playhead = None
        if self.project is None:
            return

        duration_width = (
            self.project.timeline.duration_us / 1_000_000 * self.pixels_per_second
        )
        scene_width = max(float(self.viewport().width()), duration_width + 32.0)
        track_order = _track_order(self.project.timeline.audio_track_count, self.project.timeline.video_track_count)
        self._scene_height = TRACK_LANE_TOP + len(track_order) * self.track_step + 8
        self.scene().setSceneRect(0, 0, scene_width, self._scene_height)
        # V0.7.0: refresh the scroll range now. Otherwise, after a vertical
        # dezoom, the view kept its old scroll position for a moment and the
        # clips were drawn next to the wrong track headers.
        self.updateSceneRect(self.scene().sceneRect())
        for index, _track_id in enumerate(track_order):
            y = TRACK_LANE_TOP + index * self.track_step
            lane = self.scene().addRect(
                0,
                y,
                scene_width,
                max(12.0, self.track_step - 2.0),
                QPen(QColor("#2d283b")),
                QColor("#13101b"),
            )
            lane.setZValue(0)

        for gap_start, gap_end in self.project.timeline.gaps():
            x = gap_start / 1_000_000 * self.pixels_per_second
            width = (gap_end - gap_start) / 1_000_000 * self.pixels_per_second
            gap_y = _track_y(
                0,
                self.project.timeline.audio_track_count,
                self.project.timeline.video_track_count,
                self.track_step,
            )
            gap = self.scene().addRect(
                x,
                gap_y,
                width,
                _clip_height(self.track_step),
                QPen(QColor("#3f394e"), 1),
                QColor("#242031"),
            )
            gap.setToolTip(
                "Espace conservé — "
                + format_time(gap_end - gap_start, show_milliseconds=True)
            )
            gap.setZValue(1)
            if width >= 105:
                label = self.scene().addText(
                    "ESPACE  •  "
                    + format_time(gap_end - gap_start, show_milliseconds=True),
                    QFont("Segoe UI", 8),
                )
                label.setDefaultTextColor(QColor("#7f899b"))
                label.setPos(x + 10, gap_y + 19)
                label.setZValue(2)

        detached = {c.linked_video_id for c in self.project.timeline.clips if c.linked_video_id}
        self._clip_items = {}
        for clip in self.project.timeline.sorted_clips():
            media = self.project.media.get(clip.media_id)
            if media is None:
                continue
            item = ClipGraphicsItem(
                clip=clip,
                media=media,
                pixels_per_second=self.pixels_per_second,
                move_callback=self._request_move,
                trim_start_callback=self._request_trim_start,
                trim_end_callback=self._request_trim_end,
                audio_track_count=self.project.timeline.audio_track_count,
                video_track_count=self.project.timeline.video_track_count,
                track_step=self.track_step,
                waveform=self.waveforms.get(media.id),
                thumbnail=self.clip_thumbnails.get(clip.id),
            )
            # V0.10.10 : son détaché (coupes J / L) plutôt que « MUET ».
            item.audio_detached = clip.id in detached
            self.scene().addItem(item)
            self._clip_items[clip.id] = item
            if clip.id in previous_selection:
                item.setSelected(True)
            if clip.keyframe_times:
                for time_us in clip.keyframe_times:
                    marker = KeyframeGraphicsItem(
                        clip,
                        time_us,
                        self.pixels_per_second,
                        self.project.timeline.audio_track_count,
                        self.project.timeline.video_track_count,
                        self.track_step,
                        self._request_keyframe_move,
                        self._select_keyframe,
                    )
                    animated_names = [
                        name
                        for name, values in clip.property_keyframes.items()
                        if any(item.time_us == time_us for item in values)
                    ]
                    marker.setToolTip(
                        "Keyframe • "
                        + format_time(time_us, show_milliseconds=True)
                        + " • "
                        + ", ".join(animated_names)
                    )
                    self.scene().addItem(marker)
                    if self._selected_keyframe == (clip.id, time_us):
                        marker.setSelected(True)

        for title in self.project.timeline.sorted_title_clips():
            title_item = TitleGraphicsItem(
                title,
                self.pixels_per_second,
                self.project.timeline.audio_track_count,
                self.project.timeline.video_track_count,
                self.track_step,
                self._request_title_move,
                self._request_title_duration,
            )
            self.scene().addItem(title_item)
            if title.id == previous_title_id:
                title_item.setSelected(True)

        for cue in self.project.subtitles:
            subtitle_item = SubtitleGraphicsItem(
                cue,
                self.pixels_per_second,
                self.project.timeline.audio_track_count,
                self.project.timeline.video_track_count,
                self.track_step,
                locked=self.project.subtitle_track.locked,
                visible=self.project.subtitle_track.visible,
                timing_callback=self._request_subtitle_timing,
            )
            self.scene().addItem(subtitle_item)
            if cue.id == previous_subtitle_id:
                subtitle_item.setSelected(True)

        restored_cut = None
        fps_n = max(1, int(self.project.settings.fps_numerator))
        fps_d = max(1, int(self.project.settings.fps_denominator))
        cut_tolerance_us = max(1, round(500_000 * fps_d / fps_n))
        for cut_us, outgoing, incoming in self.project.timeline.adjacent_video_cuts(
            tolerance_us=cut_tolerance_us
        ):
            cut_item = CutGraphicsItem(
                cut_us=cut_us,
                track=outgoing.track,
                outgoing_clip_id=outgoing.id,
                incoming_clip_id=incoming.id,
                pixels_per_second=self.pixels_per_second,
                audio_track_count=self.project.timeline.audio_track_count,
                video_track_count=self.project.timeline.video_track_count,
                track_step=self.track_step,
                callback=self.select_cut,
            )
            if previous_cut and previous_cut[2:] == (outgoing.id, incoming.id):
                cut_item.set_active(True)
                restored_cut = cut_item.key
            self.scene().addItem(cut_item)
        self._selected_cut = restored_cut

        for transition in self.project.timeline.transitions:
            transition_item = TransitionGraphicsItem(
                transition=transition,
                project=self.project,
                pixels_per_second=self.pixels_per_second,
                audio_track_count=self.project.timeline.audio_track_count,
                video_track_count=self.project.timeline.video_track_count,
                track_step=self.track_step,
                duration_callback=lambda transition_id, duration: self.transitionDurationRequested.emit(transition_id, duration),
            )
            self.scene().addItem(transition_item)
            if transition.id == previous_transition_id:
                transition_item.setSelected(True)

        for clip_id, start_us, end_us in self._preview_ranges:
            index = self.project.timeline.clip_index(clip_id)
            if index < 0:
                continue
            clip = self.project.timeline.clips[index]
            start = max(clip.timeline_start_us, start_us)
            end = min(clip.timeline_end_us, end_us)
            if end <= start:
                continue
            x = start / 1_000_000 * self.pixels_per_second
            width = max(2.0, (end - start) / 1_000_000 * self.pixels_per_second)
            marker = self.scene().addRect(
                x,
                _track_y(
                    clip.track,
                    self.project.timeline.audio_track_count,
                    self.project.timeline.video_track_count,
                    self.track_step,
                ),
                width,
                _clip_height(self.track_step),
                QPen(QColor("#ff6478"), 1.5),
                QColor(255, 68, 91, 92),
            )
            marker.setZValue(25)
            marker.setToolTip(
                "Silence proposé • "
                + format_time(end - start, show_milliseconds=True)
            )

        for clip_id, time_us in self._scene_preview_points:
            index = self.project.timeline.clip_index(clip_id)
            if index < 0:
                continue
            clip = self.project.timeline.clips[index]
            if not (clip.timeline_start_us < time_us < clip.timeline_end_us):
                continue
            x = time_us / 1_000_000 * self.pixels_per_second
            y = _track_y(
                clip.track,
                self.project.timeline.audio_track_count,
                self.project.timeline.video_track_count,
                self.track_step,
            )
            marker = self.scene().addLine(
                x,
                y,
                x,
                y + _clip_height(self.track_step),
                QPen(QColor("#35d8f2"), 2.5),
            )
            marker.setZValue(30)
            marker.setToolTip(
                "Changement de scène proposé • "
                + format_time(time_us, show_milliseconds=True)
            )

        self._playhead = self.scene().addLine(
            0, 18, 0, self._scene_height - 10, QPen(QColor("#ff566b"), 2)
        )
        self._playhead.setZValue(100)
        self.set_position(self.position_us)

    RULER_HEIGHT = 30

    def _ruler_top(self) -> float:
        """Haut de la règle en coordonnées de scène (elle suit le défilement)."""

        return float(self.mapToScene(0, 0).y())

    def drawBackground(self, painter: QPainter, rect: QRectF) -> None:
        super().drawBackground(painter, rect)
        area = self.project.timeline.work_area if self.project is not None else None
        if area is not None:
            # V0.6.2: light tint of the work area on the tracks.
            x0 = area[0] / 1_000_000 * self.pixels_per_second
            x1 = area[1] / 1_000_000 * self.pixels_per_second
            painter.fillRect(
                QRectF(x0, 30, x1 - x0, max(0.0, self._scene_height - 30)),
                QColor(139, 86, 230, 22),
            )
        for start, end, level in self.attention_zones:
            x0, x1 = start / 1e6 * self.pixels_per_second, end / 1e6 * self.pixels_per_second
            if x1 >= rect.left() and x0 <= rect.right():
                painter.fillRect(QRectF(x0, 30, max(2.0, x1 - x0), max(0.0, self._scene_height - 30)),
                                 QColor(235, 64, 52, 26) if level == "rouge"
                                 else QColor(245, 158, 11, 18))
        grid = self.project.timeline.beat_grid_us if self.project is not None else []
        if grid and getattr(self, "show_beats", True):
            # V0.15.2 : temps de la musique ; trait plus marqué sur le 1er temps.
            strong = set(self.project.timeline.beat_strong_us)
            pps = self.pixels_per_second
            if pps >= 6:
                left, right = rect.left() / pps * 1e6, rect.right() / pps * 1e6
                for t in grid:
                    if t < left - 1000 or t > right + 1000:
                        continue
                    x = t / 1_000_000 * pps
                    if t in strong:
                        painter.setPen(QPen(QColor(255, 255, 255, 46), 1))
                    else:
                        if pps < 14:
                            continue
                        painter.setPen(QPen(QColor(255, 255, 255, 18), 1))
                    painter.drawLine(QPointF(x, 30), QPointF(x, self._scene_height))

    # V1.12.0 : carte d'ennui — [(début, fin, "orange"|"rouge"), …]
    attention_zones: list = []

    def set_attention_zones(self, zones: list) -> None:
        self.attention_zones = list(zones or [])
        self.viewport().update()

    def _draw_attention(self, painter: QPainter, rect: QRectF, top: float, height: float) -> None:
        if not self.attention_zones:
            return
        pps = self.pixels_per_second
        for start, end, level in self.attention_zones:
            x0, x1 = start / 1e6 * pps, max(start / 1e6 * pps + 2, end / 1e6 * pps)
            if x1 < rect.left() or x0 > rect.right():
                continue
            colour = QColor(235, 64, 52, 210) if level == "rouge" else QColor(245, 158, 11, 200)
            painter.fillRect(QRectF(x0, top + height - 5, x1 - x0, 5), colour)

    def drawForeground(self, painter: QPainter, rect: QRectF) -> None:
        """V0.10.3 : règle des temps FIXE en haut de la vue.

        Elle était dessinée dans la scène (y = 0 à 30) et disparaissait dès
        qu'on faisait défiler les pistes vers le bas.
        """

        super().drawForeground(painter, rect)
        top = self._ruler_top()
        height = float(self.RULER_HEIGHT)
        if rect.top() > top + height:
            return
        painter.save()
        painter.fillRect(QRectF(rect.left(), top, rect.width(), height), QColor("#1d1a28"))
        area = self.project.timeline.work_area if self.project is not None else None
        if area is not None:
            x0 = area[0] / 1_000_000 * self.pixels_per_second
            x1 = area[1] / 1_000_000 * self.pixels_per_second
            painter.fillRect(QRectF(x0, top, x1 - x0, height), QColor(139, 86, 230, 120))
            painter.setPen(QPen(QColor("#f5c542"), 2))
            for x in (x0, x1):
                painter.drawLine(QPointF(x, top), QPointF(x, top + height))
        painter.setFont(QFont("Segoe UI", 8))
        start_second = max(0, int(rect.left() / self.pixels_per_second))
        end_second = int(rect.right() / self.pixels_per_second) + 1
        step = ruler_step_seconds(self.pixels_per_second)
        for second in range(start_second - start_second % step, end_second + 1, step):
            x = second * self.pixels_per_second
            painter.setPen(QPen(QColor("#4d4565"), 1))
            painter.drawLine(QPointF(x, top + 20), QPointF(x, top + height))
            painter.setPen(QColor("#9aa5b7"))
            painter.drawText(QPointF(x + 4, top + 15), format_time(second * 1_000_000))
        painter.setPen(QPen(QColor("#302943"), 1))
        painter.drawLine(QPointF(rect.left(), top + height), QPointF(rect.right(), top + height))
        self._draw_attention(painter, rect, top, height)
        # V0.14.4 : marqueurs (chapitres) dans la règle, avec leur nom.
        if self.project is not None and getattr(self.project, "markers", None):
            painter.setFont(QFont("Segoe UI", 8, QFont.Weight.DemiBold))
            for marker in self.project.markers:
                mx = int(marker.time_us) / 1_000_000 * self.pixels_per_second
                if mx < rect.left() - 120 or mx > rect.right() + 20:
                    continue
                color = QColor(marker.color or "#f5c76b")
                painter.setPen(QPen(color, 2))
                painter.setBrush(color)
                flag = [QPointF(mx, top + 2), QPointF(mx + 7, top + 6), QPointF(mx, top + 10)]
                painter.drawPolygon(flag)
                painter.drawLine(QPointF(mx, top + 2), QPointF(mx, top + height))
                if marker.name:
                    painter.setPen(color)
                    painter.drawText(QPointF(mx + 10, top + 10), marker.name[:40])
            painter.setBrush(Qt.BrushStyle.NoBrush)
        # Tête de lecture visible dans la règle même quand les pistes défilent.
        x = self.position_us / 1_000_000 * self.pixels_per_second
        painter.setPen(QPen(QColor("#ff566b"), 2))
        painter.drawLine(QPointF(x, top + 18), QPointF(x, top + height))
        painter.restore()

    def marker_at_x(self, scene_x: float):
        """Le marqueur sous ``scene_x`` (à 6 px près), ou None."""

        if self.project is None:
            return None
        best, best_distance = None, 7.0
        for marker in getattr(self.project, "markers", []):
            mx = int(marker.time_us) / 1_000_000 * self.pixels_per_second
            distance = abs(mx - scene_x)
            if distance < best_distance:
                best, best_distance = marker, distance
        return best

    def scrollContentsBy(self, dx: int, dy: int) -> None:
        super().scrollContentsBy(dx, dy)
        if dy:
            # La règle fixe doit être redessinée : un simple décalage de
            # l'image l'aurait fait glisser avec les pistes.
            self.viewport().update()

    def _in_ruler(self, event: QMouseEvent) -> bool:
        return event.position().y() <= self.RULER_HEIGHT + 1

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.MiddleButton and not self._scrubbing:
            self._pan_origin = (event.position(), self.horizontalScrollBar().value(),
                                self.verticalScrollBar().value())
            self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
            self._suspend_follow()
            self._zoom_recenter_token += 1
            event.accept()
            return
        scene_pos = self.mapToScene(event.position().toPoint())
        if event.button() == Qt.MouseButton.LeftButton and not self._in_ruler(event):
            self._select_gap_at(scene_pos, self.itemAt(event.position().toPoint()))
        if event.button() == Qt.MouseButton.LeftButton and self._in_ruler(event):
            self._scrubbing = True
            self._scrub_targets = sorted(set(self._snap_candidates(set(), False)))
            self._preview_scrub(scene_pos.x())
            event.accept()
            return
        if (
            event.button() == Qt.MouseButton.LeftButton
            and not isinstance(self.itemAt(event.pos()), CutGraphicsItem)
            and self._selected_cut is not None
        ):
            self.select_cut(None, seek=False)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._pan_origin is not None:
            origin, x, y = self._pan_origin
            delta = event.position() - origin
            self.horizontalScrollBar().setValue(x - round(delta.x()))
            self.verticalScrollBar().setValue(y - round(delta.y()))
            event.accept()
            return
        if self._scrubbing:
            self._preview_scrub(self.mapToScene(event.position().toPoint()).x())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._pan_origin is not None and event.button() == Qt.MouseButton.MiddleButton:
            self._pan_origin = None
            self.viewport().unsetCursor()
            event.accept()
            return
        if self._scrubbing:
            self._preview_scrub(self.mapToScene(event.position().toPoint()).x())
            self._scrubbing = False
            self._scrub_targets = None
            self._scrub_emit_timer.stop()
            self.seekRequested.emit(self._scrub_position_us)
            self._follow_playhead()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._in_ruler(event):
            marker = self.marker_at_x(self.mapToScene(event.position().toPoint()).x())
            if marker is not None:
                self.markerEditRequested.emit(marker.id)
                event.accept()
                return
        if event.button() == Qt.MouseButton.LeftButton:
            item = self.itemAt(event.position().toPoint())
            if isinstance(item, SubtitleGraphicsItem):
                self.select_subtitle(item.cue.id)
                self.subtitleEditRequested.emit(item.cue.id)
                event.accept()
                return
            if isinstance(item, TransitionGraphicsItem):
                self.select_transition(item.transition.id)
                self.transitionEditRequested.emit(item.transition.id)
                event.accept()
                return
            self.maximizeRequested.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if (
            event.key() in {Qt.Key.Key_Delete, Qt.Key.Key_Backspace}
            and self._selected_gap is not None
            and not self._selected_clip_ids
        ):
            self.gapCloseRequested.emit(*self._selected_gap)
            event.accept()
            return
        selected_keyframes = [
            item
            for item in self.scene().selectedItems()
            if isinstance(item, KeyframeGraphicsItem)
        ]
        if (
            event.key() in {Qt.Key.Key_Delete, Qt.Key.Key_Backspace}
            and selected_keyframes
        ):
            marker = selected_keyframes[0]
            self.keyframeDeleteRequested.emit(
                marker.clip.id,
                marker.keyframe_time_us,
            )
            event.accept()
            return
        if (
            event.key() in {Qt.Key.Key_Delete, Qt.Key.Key_Backspace}
            and self._selected_subtitle_id
        ):
            ids = self.selected_subtitle_ids
            if len(ids) > 1:
                self.subtitlesDeleteRequested.emit(ids)
            else:
                self.subtitleDeleteRequested.emit(self._selected_subtitle_id)
            event.accept()
            return
        if (
            event.key() in {Qt.Key.Key_Delete, Qt.Key.Key_Backspace}
            and self._selected_title_id
        ):
            self.titleDeleteRequested.emit(self._selected_title_id)
            event.accept()
            return
        if (
            event.key() in {Qt.Key.Key_Delete, Qt.Key.Key_Backspace}
            and self._selected_transition_id
        ):
            self.transitionRemoveRequested.emit(self._selected_transition_id)
            event.accept()
            return
        if (
            event.key() in {Qt.Key.Key_Delete, Qt.Key.Key_Backspace}
            and self._selected_clip_ids
        ):
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                self.rippleDeleteRequested.emit(self.selected_clip_ids)
            else:
                self.deleteRequested.emit(self.selected_clip_ids)
            event.accept()
            return
        super().keyPressEvent(event)

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        item = self.itemAt(event.pos())
        if isinstance(item, SubtitleGraphicsItem):
            if not item.isSelected():
                self.select_subtitle(item.cue.id)
            menu = QMenu(self)
            edit = menu.addAction("Modifier le sous-titre…")
            edit.triggered.connect(
                lambda _checked=False, cue_id=item.cue.id: self.subtitleEditRequested.emit(cue_id)
            )
            ids = self.selected_subtitle_ids
            if len(ids) > 1 and str(item.cue.id) in ids:
                remove = menu.addAction(f"Supprimer les {len(ids)} sous-titres")
                remove.triggered.connect(
                    lambda _checked=False, cue_ids=list(ids): self.subtitlesDeleteRequested.emit(cue_ids)
                )
            else:
                remove = menu.addAction("Supprimer le sous-titre")
                remove.triggered.connect(
                    lambda _checked=False, cue_id=item.cue.id: self.subtitleDeleteRequested.emit(cue_id)
                )
            remove.setEnabled(not item.locked)
            menu.exec(event.globalPos())
            return
        if isinstance(item, TitleGraphicsItem):
            if not item.isSelected():
                self.select_title(item.title.id)
            menu = QMenu(self)
            # V0.12.4 : texte derrière la personne / l'objet détouré.
            behind = menu.addAction("Passer derrière le sujet détouré")
            behind.setCheckable(True)
            behind.setChecked(bool(getattr(item.title, "behind_subject", False)))
            behind.setToolTip("Le clip en dessous doit être détouré (onglet IA › Détourage).")
            behind.triggered.connect(
                lambda checked=False, title_id=item.title.id:
                    self.titleBehindSubjectRequested.emit(title_id, bool(checked))
            )
            # V0.12.5 : changer la piste d'un texte (V2 → V3…) sans le glisser.
            if self.project is not None:
                move_menu = menu.addMenu("Déplacer vers la piste")
                for number in range(1, self.project.timeline.video_track_count + 1):
                    target = video_track_id(number)
                    action = move_menu.addAction(f"V{number}")
                    action.setCheckable(True)
                    action.setChecked(target == item.title.track)
                    action.setEnabled(target != item.title.track)
                    action.triggered.connect(
                        lambda _checked=False, title=item.title, track=target:
                            self._request_title_move(title.id, title.timeline_start_us, track)
                    )
            menu.addSeparator()
            remove = menu.addAction("Supprimer le titre")
            remove.triggered.connect(
                lambda _checked=False, title_id=item.title.id: self.titleDeleteRequested.emit(title_id)
            )
            # V0.14.6 : « Style de texte » en tête du menu (fenêtre principale).
            if self.title_menu_extender is not None:
                self.title_menu_extender(menu, item.title.id)
            if self.command_center is not None:
                self.command_center.show_menu(menu, event.globalPos())
            else:
                menu.exec(event.globalPos())
            return
        if isinstance(item, TransitionGraphicsItem):
            if not item.isSelected():
                self.scene().clearSelection()
                item.setSelected(True)
            menu = QMenu(self)
            edit = menu.addAction("Modifier les propriétés…")
            edit.triggered.connect(
                lambda _checked=False, transition_id=item.transition.id: self.transitionEditRequested.emit(transition_id)
            )
            menu.addSeparator()
            remove = menu.addAction("Supprimer la transition")
            remove.triggered.connect(
                lambda _checked=False, transition_id=item.transition.id: self.transitionRemoveRequested.emit(transition_id)
            )
            menu.exec(event.globalPos())
            return
        center = self.command_center
        if isinstance(item, ClipGraphicsItem):
            if not item.isSelected():
                self.scene().clearSelection()
                item.setSelected(True)
            clip = item.clip
            context_position_us = max(
                clip.timeline_start_us,
                min(
                    clip.timeline_end_us - 1,
                    round(event.pos().x() / self.pixels_per_second * 1_000_000),
                ),
            )

            def request_freeze_from_context() -> None:
                # Le point exact du clic droit, même si la tête était ailleurs.
                self.seekRequested.emit(context_position_us)
                self.freezeFrameRequested.emit()

            menu = center.context_menu(
                "clip", self, {"clip.freeze": request_freeze_from_context}
            ) if center is not None else None
        elif item is None or not isinstance(
            item, (KeyframeGraphicsItem, CutGraphicsItem)
        ):
            # V0.14.1 : clic droit dans le vide de la timeline.
            menu = center.context_menu("timeline", self) if center is not None else None
        else:
            super().contextMenuEvent(event)
            return
        if menu is None:
            super().contextMenuEvent(event)
            return
        center.show_menu(menu, event.globalPos())

    def _gap_before(self, clip: TimelineClip) -> int:
        if not self.project:
            return 0
        previous_end = max(
            (
                other.timeline_end_us
                for other in self.project.timeline.clips
                if other.track == clip.track
                and other.id != clip.id
                and other.timeline_end_us <= clip.timeline_start_us
            ),
            default=0,
        )
        return max(0, clip.timeline_start_us - previous_end)

    def wheelEvent(self, event: QWheelEvent) -> None:
        if event.modifiers() & Qt.KeyboardModifier.AltModifier:
            raw = event.angleDelta().y()
            if raw == 0:
                raw = event.pixelDelta().y()
            if raw != 0:
                direction = 1.0 if raw > 0 else -1.0
                if event.inverted():
                    direction *= -1.0
                self.set_track_zoom_percent(self.track_zoom_percent + 5.0 * direction)
                event.accept()
                return
            return super().wheelEvent(event)
        pixel = event.pixelDelta()
        angle = event.angleDelta()
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            if self.scene().mouseGrabberItem() is None and not self._scrubbing:
                self._pointer_x = event.position().x()
                self._wheel_steps += (pixel.y() / 80 if pixel.y() else angle.y() / 120)
                if not self._wheel_zoom.isActive():
                    self._wheel_zoom.start()
            event.accept()
            return
        if (event.modifiers() & Qt.KeyboardModifier.ShiftModifier
                or abs(pixel.x()) > abs(pixel.y()) or abs(angle.x()) > abs(angle.y())
                or self.verticalScrollBar().maximum() == 0):
            delta = pixel.x() or pixel.y() or (angle.x() or angle.y()) * 0.8
            if delta:
                self._zoom_recenter_token += 1
                self._suspend_follow()
                bar = self.horizontalScrollBar()
                bar.setValue(bar.value() - round(delta))
            event.accept()
            return
        super().wheelEvent(event)

    @staticmethod
    def _accepted_drop(mime) -> bool:
        return any(mime.hasFormat(kind) for kind in (MEDIA_MIME_TYPE, TRANSITION_MIME_TYPE,
                                                       SOUND_MIME_TYPE))

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if self._accepted_drop(event.mimeData()):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:
        if self._accepted_drop(event.mimeData()):
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        scene_point = self.mapToScene(event.position().toPoint())
        audio_count = self.project.timeline.audio_track_count if self.project else 1
        video_count = self.project.timeline.video_track_count if self.project else 2
        track = _media_track(
            _track_from_y(scene_point.y(), audio_count, video_count, self.track_step),
            video_count,
        )
        if event.mimeData().hasFormat(TRANSITION_MIME_TYPE):
            try:
                payload = bytes(event.mimeData().data(TRANSITION_MIME_TYPE)).decode("utf-8")
                kind, duration_text = payload.split("|", 1)
                duration_us = int(duration_text)
            except (ValueError, UnicodeDecodeError):
                event.ignore()
                return
            position = self._time_from_x(scene_point.x())
            self.transitionDropRequested.emit(kind, position, track, duration_us)
            event.acceptProposedAction()
            return
        if event.mimeData().hasFormat(SOUND_MIME_TYPE):
            raw = bytes(event.mimeData().data(SOUND_MIME_TYPE)).decode("utf-8", "replace")
            ids = [line for line in raw.splitlines() if line.strip()]
            if not ids:
                event.ignore()
                return
            position = self._snap_edge(self._time_from_x(scene_point.x()))
            self.soundDropRequested.emit(ids, position, track)
            event.acceptProposedAction()
            return
        if not event.mimeData().hasFormat(MEDIA_MIME_TYPE):
            super().dropEvent(event)
            return
        media_ids = media_ids_from_mime(event.mimeData().data(MEDIA_MIME_TYPE))
        if not media_ids:
            event.ignore()
            return
        position = self._snap_edge(self._time_from_x(scene_point.x()))
        if len(media_ids) > 1:
            # V0.13.2 : plusieurs médias glissés : posés à la suite.
            self.insertMediaListRequested.emit(media_ids, position, track)
        else:
            self.insertMediaRequested.emit(media_ids[0], position, track)
        event.acceptProposedAction()

    def _preview_scrub(self, scene_x: float) -> None:
        if not self.project:
            return
        position = self._snap_edge(self._time_from_x(scene_x), include_playhead=False)
        self._scrub_position_us = min(position, self.project.timeline.duration_us)
        self.set_position(self._scrub_position_us)
        if self._scrubbing and not self._scrub_emit_timer.isActive():
            self._scrub_emit_timer.start()

    def _request_move(self, clip_id: str, raw_start_us: int, track: int) -> None:
        if not self.project:
            return
        clip = self._clip(clip_id)
        if clip is None:
            return
        start = self._snap_move(raw_start_us, clip.duration_us, track)
        selected = self.selected_clip_ids
        if clip_id not in selected:
            selected = [clip_id]
        self.moveRequested.emit(selected, clip_id, start, track)

    def _request_trim_start(self, clip_id: str, raw_source_in_us: int) -> None:
        clip = self._clip(clip_id)
        if clip is None:
            return
        raw_edge = clip.timeline_start_us + raw_source_in_us - clip.source_in_us
        snapped_edge = self._snap_edge(raw_edge, {clip_id})
        new_source_in = clip.source_in_us + snapped_edge - clip.timeline_start_us
        self.trimStartRequested.emit(clip_id, new_source_in)

    def _request_trim_end(self, clip_id: str, raw_source_out_us: int) -> None:
        clip = self._clip(clip_id)
        if clip is None:
            return
        raw_edge = clip.timeline_end_us + raw_source_out_us - clip.source_out_us
        snapped_edge = self._snap_edge(raw_edge, {clip_id})
        new_source_out = clip.source_out_us + snapped_edge - clip.timeline_end_us
        self.trimEndRequested.emit(clip_id, new_source_out)

    def _request_title_duration(self, title_id: str, raw_duration_us: int) -> None:
        if self.project is None:
            return
        index = self.project.timeline.title_clip_index(str(title_id))
        if index < 0:
            return
        title = self.project.timeline.title_clips[index]
        raw_end = title.timeline_start_us + max(40_000, int(raw_duration_us))
        snapped_end = self._snap_edge(raw_end, {str(title_id)})
        duration = max(40_000, snapped_end - title.timeline_start_us)
        self.titleDurationRequested.emit(str(title_id), duration)
        # The controller signal is direct on the UI thread. If it rejected the
        # edit (collision/locked track), restore the authoritative geometry.
        index = self.project.timeline.title_clip_index(str(title_id))
        if (
            index >= 0
            and self.project.timeline.title_clips[index].duration_us != duration
        ):
            self.rebuild()

    def _request_title_move(
        self, title_id: str, raw_start_us: int, track: int
    ) -> None:
        if self.project is None:
            return
        index = self.project.timeline.title_clip_index(str(title_id))
        if index < 0:
            return
        title = self.project.timeline.title_clips[index]
        start_us = max(0, int(raw_start_us))
        if self.snap_enabled:
            candidates = self._snap_candidates({str(title_id)}, True, int(track))
            snapped = self._closest_move_snap(
                start_us,
                title.duration_us,
                candidates,
                10,
            )
            if snapped is not None:
                start_us = max(0, snapped)
        self.titleMoveRequested.emit(str(title_id), start_us, int(track))
        index = self.project.timeline.title_clip_index(str(title_id))
        if index >= 0:
            current = self.project.timeline.title_clips[index]
            if current.timeline_start_us != start_us or current.track != int(track):
                self.rebuild()

    def _request_subtitle_timing(
        self, cue_id: str, raw_start_us: int, raw_end_us: int
    ) -> None:
        if self.project is None or self.project.subtitle_track.locked:
            self.rebuild()
            return
        cue = next(
            (cue for cue in self.project.subtitles if cue.id == str(cue_id)),
            None,
        )
        if cue is None:
            return
        start_us = max(0, int(raw_start_us))
        end_us = max(start_us + 40_000, int(raw_end_us))
        if self.snap_enabled:
            duration_us = end_us - start_us
            candidates = self._snap_candidates({str(cue_id)}, True)
            if duration_us == cue.end_us - cue.start_us:
                snapped = self._closest_move_snap(
                    start_us, duration_us, candidates, 10
                )
                if snapped is not None:
                    start_us = max(0, snapped)
                    end_us = start_us + duration_us
            else:
                end_us = max(start_us + 40_000, self._snap_edge(end_us, {str(cue_id)}))
        self.subtitleTimingRequested.emit(str(cue_id), start_us, end_us)

    def _request_keyframe_move(
        self, clip_id: str, old_time_us: int, raw_time_us: int
    ) -> None:
        clip = self._clip(clip_id)
        if clip is None:
            return
        raw_timeline = clip.timeline_start_us + int(raw_time_us)
        snapped_timeline = self._snap_edge(raw_timeline, {clip_id})
        relative = max(
            0,
            min(snapped_timeline - clip.timeline_start_us, clip.duration_us),
        )
        self._selected_keyframe = (str(clip_id), int(relative))
        self.keyframeMoveRequested.emit(clip_id, int(old_time_us), relative)

    def _select_keyframe(self, clip_id: str, time_us: int) -> None:
        self._selected_keyframe = (str(clip_id), int(time_us))
        self.keyframeSelected.emit(str(clip_id), int(time_us))

    def _snap_move(
        self,
        raw_start_us: int,
        duration_us: int,
        target_track: int,
    ) -> int:
        if not self.snap_enabled:
            return max(0, raw_start_us)
        ignored = set(self._selected_clip_ids)
        same_track = self._snap_candidates(
            ignored,
            include_playhead=False,
            track=target_track,
        )
        snapped = self._closest_move_snap(
            raw_start_us,
            duration_us,
            same_track,
            threshold_pixels=16,
        )
        if snapped is not None:
            return max(0, snapped)
        all_tracks = self._snap_candidates(ignored)
        snapped = self._closest_move_snap(
            raw_start_us,
            duration_us,
            all_tracks,
            threshold_pixels=10,
        )
        if snapped is None:
            beat_start = self._beat_snap(raw_start_us)
            beat_end = self._beat_snap(raw_start_us + duration_us)
            options = [b for b in (
                beat_start, None if beat_end is None else beat_end - duration_us) if b is not None]
            if options:
                snapped = min(options, key=lambda value: abs(value - raw_start_us))
        return max(0, raw_start_us if snapped is None else snapped)

    def _closest_move_snap(
        self,
        raw_start_us: int,
        duration_us: int,
        candidates: list[int],
        threshold_pixels: int,
    ) -> int | None:
        threshold_us = round(
            threshold_pixels / self.pixels_per_second * 1_000_000
        )
        options: list[tuple[int, int]] = []
        for candidate in candidates:
            options.append((abs(candidate - raw_start_us), candidate))
            end_delta = candidate - (raw_start_us + duration_us)
            options.append((abs(end_delta), raw_start_us + end_delta))
        distance, snapped = min(options, default=(threshold_us + 1, raw_start_us))
        return snapped if distance <= threshold_us else None

    def _snap_edge(
        self,
        raw_us: int,
        ignored_ids: set[str] | None = None,
        include_playhead: bool = True,
    ) -> int:
        raw_us = max(0, int(raw_us))
        if not self.snap_enabled:
            return raw_us
        threshold_us = round(10 / self.pixels_per_second * 1_000_000)
        if not ignored_ids and not include_playhead and self._scrub_targets is not None:
            i = bisect_left(self._scrub_targets, raw_us)
            candidates = self._scrub_targets[max(0, i - 1):i + 1]
            # En vue globale l’aimant ne doit pas attirer la tête à 15 s du clic.
            threshold_us = min(threshold_us, 250_000)
        else:
            candidates = self._snap_candidates(ignored_ids or set(), include_playhead)
        closest = min(candidates, key=lambda value: abs(value - raw_us), default=raw_us)
        if abs(closest - raw_us) <= threshold_us:
            return closest
        beat = self._beat_snap(raw_us)
        return raw_us if beat is None else beat

    # V0.15.3 : aimant des temps de la musique, plus faible que celui des clips
    # (un temps toutes les 0,5 s : un seuil de 10 px collait partout).
    BEAT_SNAP_PIXELS = 5

    def _beat_snap(self, raw_us: int) -> int | None:
        if not self.project or not getattr(self, "show_beats", True):
            return None
        grid = self.project.timeline.beat_grid_us
        if not grid:
            return None
        import bisect

        threshold_us = round(self.BEAT_SNAP_PIXELS / self.pixels_per_second * 1_000_000)
        index = bisect.bisect_left(grid, raw_us)
        near = [grid[i] for i in (index - 1, index) if 0 <= i < len(grid)]
        best = min(near, key=lambda value: abs(value - raw_us), default=None)
        return best if best is not None and abs(best - raw_us) <= threshold_us else None

    def _snap_candidates(
        self,
        ignored_ids: set[str],
        include_playhead: bool = True,
        track: int | None = None,
    ) -> list[int]:
        candidates = [0]
        if include_playhead:
            candidates.append(self.position_us)
        if self.project:
            for clip in self.project.timeline.clips:
                if clip.id not in ignored_ids and (
                    track is None or clip.track == int(track)
                ):
                    candidates.extend([clip.timeline_start_us, clip.timeline_end_us])
            for title in self.project.timeline.title_clips:
                if title.id not in ignored_ids and (
                    track is None or title.track == int(track)
                ):
                    candidates.extend(
                        [title.timeline_start_us, title.timeline_end_us]
                    )
            if track is None or int(track) == SUBTITLE_TRACK_ID:
                for cue in self.project.subtitles:
                    if cue.id not in ignored_ids:
                        candidates.extend([cue.start_us, cue.end_us])
        return candidates

    # -- V0.9.0.1 : espace vide sélectionnable ---------------------------------

    @property
    def selected_gap(self) -> tuple[int, int, int] | None:
        return self._selected_gap

    def gap_at(self, track: int, time_us: int) -> tuple[int, int, int] | None:
        """Espace vide de ``track`` qui contient ``time_us`` et qu'un clip suit."""

        if not self.project:
            return None
        clips = [clip for clip in self.project.timeline.clips if clip.track == track]
        previous_end = max(
            (c.timeline_end_us for c in clips if c.timeline_end_us <= time_us), default=0
        )
        next_start = min(
            (c.timeline_start_us for c in clips if c.timeline_start_us >= time_us),
            default=None,
        )
        if next_start is None or next_start <= previous_end:
            return None
        if any(c.timeline_start_us < time_us < c.timeline_end_us for c in clips):
            return None
        return int(track), int(previous_end), int(next_start)

    def _select_gap_at(self, scene_pos, item) -> None:
        empty = item is None or not isinstance(item, (
            ClipGraphicsItem, TitleGraphicsItem, SubtitleGraphicsItem, CutGraphicsItem,
            TransitionGraphicsItem, KeyframeGraphicsItem,
        ))
        gap = None
        if empty and self.project:
            track = _track_from_y(
                scene_pos.y(), self.project.timeline.audio_track_count,
                self.project.timeline.video_track_count, self.track_step,
            )
            gap = self.gap_at(track, self._time_from_x(scene_pos.x()))
        if gap != self._selected_gap:
            self._selected_gap = gap
            self._draw_selected_gap()
        if gap is not None:
            self.setFocus(Qt.FocusReason.MouseFocusReason)

    def _draw_selected_gap(self) -> None:
        scene = self.scene()
        if self._gap_item is not None:
            try:
                scene.removeItem(self._gap_item)
            except RuntimeError:
                pass
            self._gap_item = None
        if self._selected_gap is None or not self.project:
            return
        track, start, end = self._selected_gap
        y = _track_y(track, self.project.timeline.audio_track_count,
                     self.project.timeline.video_track_count, self.track_step)
        item = scene.addRect(
            start / 1_000_000 * self.pixels_per_second, y,
            (end - start) / 1_000_000 * self.pixels_per_second, _clip_height(self.track_step),
            QPen(QColor("#9054f8"), 2, Qt.PenStyle.DashLine), QColor(144, 84, 248, 45),
        )
        item.setZValue(3)
        item.setToolTip("Espace sélectionné — Suppr pour ramener le clip suivant")
        self._gap_item = item

    def clear_gap_selection(self) -> None:
        if self._selected_gap is not None:
            self._selected_gap = None
            self._draw_selected_gap()

    def _time_from_x(self, scene_x: float) -> int:
        return round(max(0.0, scene_x) / self.pixels_per_second * 1_000_000)

    def _clip(self, clip_id: str) -> TimelineClip | None:
        if not self.project:
            return None
        index = self.project.timeline.clip_index(clip_id)
        return self.project.timeline.clips[index] if index >= 0 else None

    def _on_selection_changed(self) -> None:
        if self._scene_rebuilding:
            return
        selected_subtitles = [
            item for item in self.scene().selectedItems()
            if isinstance(item, SubtitleGraphicsItem)
        ]
        subtitle_id = selected_subtitles[0].cue.id if selected_subtitles else None
        if subtitle_id != self._selected_subtitle_id:
            self._selected_subtitle_id = subtitle_id
            self.subtitleSelected.emit(subtitle_id)
        if selected_subtitles:
            scene = self.scene()
            blocked = scene.blockSignals(True)
            try:
                # Several captions may stay selected together (V0.4.9.3);
                # other kinds of items are still deselected.
                for item in tuple(scene.selectedItems()):
                    if isinstance(
                        item,
                        (
                            ClipGraphicsItem,
                            TransitionGraphicsItem,
                            TitleGraphicsItem,
                        ),
                    ):
                        item.setSelected(False)
            finally:
                scene.blockSignals(blocked)
            self._selected_clip_ids = []
            self._selected_transition_id = None
            self._selected_title_id = None
            self._selected_keyframe = None
            self.selectionChanged.emit([])
            self.transitionSelected.emit(None)
            self.titleSelected.emit(None)
            return
        selected_titles = [
            item for item in self.scene().selectedItems()
            if isinstance(item, TitleGraphicsItem)
        ]
        title_id = selected_titles[0].title.id if selected_titles else None
        if title_id != self._selected_title_id:
            self._selected_title_id = title_id
            self.titleSelected.emit(title_id)
        if selected_titles:
            scene = self.scene()
            blocked = scene.blockSignals(True)
            try:
                for item in tuple(scene.selectedItems()):
                    if item is not selected_titles[0] and isinstance(
                        item,
                        (
                            ClipGraphicsItem,
                            TransitionGraphicsItem,
                            TitleGraphicsItem,
                            SubtitleGraphicsItem,
                        ),
                    ):
                        item.setSelected(False)
            finally:
                scene.blockSignals(blocked)
            self._selected_clip_ids = []
            self._selected_transition_id = None
            self._selected_keyframe = None
            self.selectionChanged.emit([])
            self.transitionSelected.emit(None)
            return
        selected_transitions = [
            item for item in self.scene().selectedItems()
            if isinstance(item, TransitionGraphicsItem)
        ]
        transition_id = selected_transitions[0].transition.id if selected_transitions else None
        if transition_id != self._selected_transition_id:
            self._selected_transition_id = transition_id
            self.transitionSelected.emit(transition_id)
        selected = sorted(
            (
                item
                for item in self.scene().selectedItems()
                if isinstance(item, ClipGraphicsItem)
            ),
            key=lambda item: item.clip.timeline_start_us,
        )
        if (selected_transitions or selected) and self._selected_cut is not None:
            self.select_cut(None, seek=False)
        self._selected_clip_ids = [item.clip.id for item in selected]
        selected_markers = [
            item
            for item in self.scene().selectedItems()
            if isinstance(item, KeyframeGraphicsItem)
        ]
        if selected_markers:
            marker = selected_markers[0]
            self._selected_keyframe = (
                marker.clip.id,
                marker.keyframe_time_us,
            )
        elif selected:
            self._selected_keyframe = None
        for marker in selected_markers:
            if marker.clip.id not in self._selected_clip_ids:
                self._selected_clip_ids.append(marker.clip.id)
        self.selectionChanged.emit(self.selected_clip_ids)


class TrackControlsWidget(QWidget):
    stateChanged = Signal(int, str, bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedWidth(124)
        self._buttons: dict[tuple[int, str], QPushButton] = {}
        self._labels: dict[int, QLabel] = {}
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(2)
        self._audio_track_count = 0
        self._video_track_count = 0
        self._track_zoom_percent = 100.0

    def _rebuild(self, video_track_count: int, audio_track_count: int) -> None:
        while self._layout.count():
            item = self._layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        self._buttons.clear()
        self._labels.clear()
        self._layout.addSpacing(30)
        video_ids = tuple(
            video_track_id(number)
            for number in range(1, max(1, int(video_track_count)) + 1)
        )
        tracks = [(SUBTITLE_TRACK_ID, "ST Sous-titres")]
        tracks.extend((track, f"V{number} Vidéo") for number, track in reversed(tuple(enumerate(video_ids, start=1))))
        tracks.extend(
            (track, f"A{track - 1} Audio")
            for track in range(2, 2 + audio_track_count)
        )
        row_height = max(18, round(track_step_from_zoom(self._track_zoom_percent)) - 2)
        compact = row_height < 52
        inline = row_height < 34  # V0.6.2: very small rows, name and buttons on one line
        for track, name in tracks:
            row = QWidget()
            row.setFixedHeight(row_height)
            row.setStyleSheet(
                "background:#13101b; border:1px solid #2d283b; border-radius:6px;"
            )
            row_layout = QHBoxLayout(row) if inline else QVBoxLayout(row)
            if inline:
                row_layout.setContentsMargins(3, 0, 3, 0)
                row_layout.setSpacing(3)
            elif compact:
                row_layout.setContentsMargins(3, 2, 3, 2)
                row_layout.setSpacing(0)
            else:
                row_layout.setContentsMargins(3, 5, 3, 5)
                row_layout.setSpacing(2)
            label = QLabel(name.split()[0])
            label.setToolTip(name)
            label.setStyleSheet(
                "border:0; color:#c8d0dd; font-weight:600;"
                + ("font-size:8pt;" if compact else "")
            )
            if inline:
                label.setFixedWidth(22)
            elif compact:
                label.setFixedHeight(12)
            self._labels[track] = label
            row_layout.addWidget(label)
            buttons = QGridLayout()
            buttons.setHorizontalSpacing(3)
            buttons.setVerticalSpacing(2)
            definitions = [("locked", "L", "Verrouiller la piste")]
            if track == SUBTITLE_TRACK_ID:
                definitions.extend(
                    [("visible", "V", "Afficher ou masquer les sous-titres")]
                )
            elif track < 2:
                definitions.extend(
                    [
                        ("visible", "V", "Afficher ou masquer la vidéo"),
                        ("muted", "M", "Couper le son intégré de cette piste"),
                        ("solo", "S", "Écouter seulement cette piste"),
                        ("graphic", "G", "Identifier cette piste comme piste graphique"),
                    ]
                )
            else:
                definitions.extend(
                    [
                        ("muted", "M", "Couper le son de la piste"),
                        ("solo", "S", "Écouter seulement cette piste"),
                    ]
                )
            for index, (field, text, tooltip) in enumerate(definitions):
                button = QPushButton(text)
                button.setCheckable(True)
                button.setFixedSize(*((14, 14) if inline else (18, 18) if compact else (20, 21)))
                button.setAccessibleName(tooltip)
                button.setToolTip(tooltip)
                checked_bg = "#7656d8" if field == "graphic" else "#7848cb"
                checked_border = "#a58af3" if field == "graphic" else "#9f72ed"
                button.setStyleSheet(
                    "QPushButton{border:1px solid #3f3854;border-radius:4px;"
                    "background:#1f1b2b;font-size:8pt;padding:0;}"
                    f"QPushButton:checked{{background:{checked_bg};border-color:{checked_border};color:white;}}"
                )
                button.toggled.connect(
                    lambda checked, t=track, f=field, b=button: self._button_toggled(
                        t, f, b, checked
                    )
                )
                self._buttons[(track, field)] = button
                buttons.addWidget(button, 0, index)
            row_layout.addLayout(buttons)
            self._layout.addWidget(row)
        self._layout.addStretch(1)
        self.setMinimumHeight(
            round(
                TRACK_LANE_TOP
                + len(tracks) * track_step_from_zoom(self._track_zoom_percent)
                + 8
                + 24  # V0.7.0: room for the view's horizontal scrollbar
            )
        )

    def set_track_zoom_percent(self, value: float) -> None:
        percent = max(
            MIN_TRACK_ZOOM_PERCENT,
            min(MAX_TRACK_ZOOM_PERCENT, float(value)),
        )
        if abs(percent - self._track_zoom_percent) < 0.000001:
            return
        self._track_zoom_percent = percent
        self._rebuild(self._video_track_count, self._audio_track_count)

    def set_project(self, project: Project) -> None:
        if (
            self._audio_track_count != project.timeline.audio_track_count
            or self._video_track_count != project.timeline.video_track_count
        ):
            self._audio_track_count = project.timeline.audio_track_count
            self._video_track_count = project.timeline.video_track_count
            self._rebuild(self._video_track_count, self._audio_track_count)
        for (track, field), button in self._buttons.items():
            state = (
                project.subtitle_track
                if track == SUBTITLE_TRACK_ID
                else project.timeline.track_state(track)
            )
            value = bool(getattr(state, field))
            button.blockSignals(True)
            button.setChecked(value)
            self._update_button_text(field, button, value)
            button.blockSignals(False)
        for track, label in self._labels.items():
            if track == SUBTITLE_TRACK_ID:
                label.setText("ST")
                state = project.subtitle_track
                label.setToolTip(
                    "Piste de sous-titres"
                    + (" verrouillée" if state.locked else "")
                    + (" masquée" if not state.visible else "")
                )
                label.setStyleSheet(
                    "border:0; font-weight:700; color:#65d5e5;"
                    if state.visible
                    else "border:0; font-weight:700; color:#60777d;"
                )
                continue
            state = project.timeline.track_state(track)
            if track < 2:
                number = project.timeline.video_track_number(track) or 1
                label.setText(f"V{number}" + ("  GFX" if state.graphic else ""))
                label.setToolTip(project.timeline.track_label(track, long=True))
                label.setStyleSheet(
                    "border:0; font-weight:600; color:#c9b9ff;"
                    if state.graphic
                    else "border:0; color:#c8d0dd; font-weight:600;"
                )
            else:
                label.setText(project.timeline.track_label(track))
                label.setToolTip(project.timeline.track_label(track, long=True))

    def _button_toggled(
        self,
        track: int,
        field: str,
        button: QPushButton,
        checked: bool,
    ) -> None:
        self._update_button_text(field, button, checked)
        self.stateChanged.emit(track, field, checked)

    @staticmethod
    def _update_button_text(
        field: str,
        button: QPushButton,
        checked: bool,
    ) -> None:
        labels = {
            "locked": ("Piste déverrouillée", "Piste verrouillée"),
            "visible": ("Vidéo masquée", "Vidéo visible"),
            "muted": ("Son actif", "Son coupé"),
            "solo": ("Solo désactivé", "Solo activé"),
            "graphic": ("Piste vidéo standard", "Piste graphique"),
        }
        button.setToolTip(labels[field][1 if checked else 0])


class _LinkedHeaderScrollArea(QScrollArea):
    """Track headers: the mouse wheel scrolls the timeline itself.

    The header column used to scroll on its own with the wheel, sliding the
    V1/A1 labels away from their lanes.  The timeline view is now the only
    scroller; the headers just follow its vertical position.
    """

    def __init__(self, view: QGraphicsView) -> None:
        super().__init__()
        self._view = view
        # V0.7.0: after a vertical zoom both heights change at different
        # moments; re-align the headers whenever either scroll range moves,
        # otherwise a clip could appear next to the wrong track name.
        view.verticalScrollBar().valueChanged.connect(self.sync_to_view)
        view.verticalScrollBar().rangeChanged.connect(lambda *_: self.sync_to_view())
        self.verticalScrollBar().rangeChanged.connect(lambda *_: self.sync_to_view())

    def sync_to_view(self, *_args) -> None:
        self.verticalScrollBar().setValue(self._view.verticalScrollBar().value())

    def wheelEvent(self, event: QWheelEvent) -> None:
        self._view.wheelEvent(event)


class TimelinePanel(QWidget):
    gapCloseRequested = Signal(int, object, object)
    scrubRequested = Signal(object)
    cutRequested = Signal()
    deleteRequested = Signal(object)
    rippleDeleteRequested = Signal(object)
    seekRequested = Signal(object)
    moveRequested = Signal(object, str, object, int)
    trimStartRequested = Signal(str, object)
    trimEndRequested = Signal(str, object)
    insertMediaRequested = Signal(str, object, int)
    insertMediaListRequested = Signal(list, object, int)
    soundDropRequested = Signal(list, object, int)
    trackStateRequested = Signal(int, str, bool)
    addVideoTrackRequested = Signal()
    removeVideoTrackRequested = Signal()
    addAudioTrackRequested = Signal()
    removeAudioTrackRequested = Signal()
    maximizeRequested = Signal()
    layerToolRequested = Signal()  # V0.10.7.1 : coin d'outils
    textToolRequested = Signal()
    transitionDurationRequested = Signal(str, object)
    transitionRemoveRequested = Signal(str)
    transitionDropRequested = Signal(str, object, int, object)
    transitionSelected = Signal(object)
    transitionEditRequested = Signal(str)
    editPointSelected = Signal(object)
    freezeFrameRequested = Signal()
    keyframeMoveRequested = Signal(str, object, object)
    keyframeDeleteRequested = Signal(str, object)
    keyframeSelected = Signal(str, object)
    followModeChanged = Signal(bool)
    followSuspendedChanged = Signal(bool)
    titleSelected = Signal(object)
    titleDeleteRequested = Signal(str)
    titleBehindSubjectRequested = Signal(str, bool)  # V0.12.4 : clic droit
    markerEditRequested = Signal(str)                 # V0.14.4 : double-clic sur un marqueur
    titleDurationRequested = Signal(str, object)
    titleMoveRequested = Signal(str, object, int)
    subtitleSelected = Signal(object)
    subtitleDeleteRequested = Signal(str)
    # V0.4.9.3 : several captions at once (Ctrl+clic or rubber band).
    subtitlesDeleteRequested = Signal(object)
    subtitleTimingRequested = Signal(str, object, object)
    subtitleEditRequested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.project: Project | None = None
        self.waveform_service = WaveformService()
        self.thumbnail_service = ThumbnailService()
        self._waveform_pool = QThreadPool(self)
        self._waveform_pool.setMaxThreadCount(2)
        self._waveform_sources = {}
        self._thumbnail_pool = QThreadPool(self)
        # V0.9.3 : une seule vignette à la fois, et aucune pendant la lecture.
        # Après une découpe des silences (400 clips d'une vidéo 4K), deux
        # décodages 4K en continu pendant des minutes empêchaient la lecture
        # de démarrer.
        self._thumbnail_pool.setMaxThreadCount(1)
        self._thumbnail_queue: list[tuple[tuple[str, str, str], ThumbnailTask]] = []
        self._playing_for_thumbnails = False
        self._thumbnail_pump_pending = False
        self._waveform_tasks: dict[tuple[str, str], WaveformTask] = {}
        self._thumbnail_tasks: dict[tuple[str, str, str], ThumbnailTask] = {}
        self._thumbnail_keys: dict[str, str] = {}
        title = QLabel("Montage")
        title.setStyleSheet("font-size: 11pt; font-weight: 600;")
        # V0.14.2 : des icônes avec infobulle à la place des boutons texte.
        self.cut_button = QAction("Couper", self)
        self.cut_button.setToolTip("Couper à la tête de lecture (C)")
        self.delete_button = QAction("⌫", self)
        self.delete_button.setToolTip("Supprimer — garder l’espace (Suppr)")
        self.ripple_button = QAction("⇤", self)
        self.ripple_button.setToolTip("Supprimer + raccorder (Maj+Suppr)")
        self.add_video_button = QAction("+V", self)
        self.remove_video_button = QAction("−V", self)
        self.add_audio_button = QAction("+A", self)
        self.remove_audio_button = QAction("−A", self)
        self.maximize_button = QAction("⛶", self)
        self.maximize_button.setToolTip("Agrandir / restaurer la timeline (double-clic possible)")
        self.delete_button.setEnabled(False)
        self.ripple_button.setEnabled(False)
        self.snap_button = QAction("Aimant", self)
        self.snap_button.setToolTip("Aligner les clips sur les coupes et la tête (S)")
        self.snap_button.setCheckable(True)
        self.snap_button.setChecked(True)
        self.follow_button = QAction("Suivi", self)
        self.follow_button.setCheckable(True)
        self.follow_button.setChecked(True)
        self.follow_button.setToolTip(
            "Suivi : faire défiler la timeline pour garder la tête de lecture visible"
        )
        self.fit_button = QAction("Tout voir", self)
        self.zoom_slider = QSlider(Qt.Orientation.Horizontal)
        # V0.9.3 : curseur logarithmique, de « tout le montage » à 320 px/s.
        self.zoom_slider.setRange(0, ZOOM_SLIDER_STEPS)
        self.zoom_slider.setFixedWidth(115)
        self.zoom_slider.setToolTip(
            "Agrandir la timeline autour de la tête de lecture"
        )
        self.fit_button.setToolTip("Voir toute la séquence (\\)")
        self.track_zoom_slider = QSlider(Qt.Orientation.Horizontal)
        self.track_zoom_slider.setRange(
            round(MIN_TRACK_ZOOM_PERCENT), round(MAX_TRACK_ZOOM_PERCENT)
        )
        self.track_zoom_slider.setValue(100)
        self.track_zoom_slider.setFixedWidth(78)
        self.track_zoom_slider.setToolTip(
            "Hauteur des pistes : dézoomez pour voir davantage de pistes à la fois"
        )
        self.fit_tracks_button = QAction("Toutes les pistes", self)
        self.fit_tracks_button.setToolTip(
            "Adapter automatiquement la hauteur pour afficher le plus de pistes possible"
        )

        toolbar = QToolBar("Montage", self)
        toolbar.setObjectName("timelineToolbar")
        toolbar.setMovable(False)
        toolbar.setMinimumWidth(0)
        toolbar.addWidget(title)
        toolbar.addSeparator()
        for action in (self.cut_button, self.delete_button, self.ripple_button):
            toolbar.addAction(action)
        toolbar.addSeparator()
        self.prev_edit = toolbar.addAction("‹ Coupe")
        self.next_edit = toolbar.addAction("Coupe ›")
        self.prev_edit.setToolTip("Point de montage précédent (↑)")
        self.next_edit.setToolTip("Point de montage suivant (↓)")
        self.prev_edit.triggered.connect(lambda: self._jump_edit(-1))
        self.next_edit.triggered.connect(lambda: self._jump_edit(1))
        self.center_action = toolbar.addAction("Recentrer")
        self.center_action.setToolTip("Retrouver la tête de lecture sans changer le zoom")
        self.center_action.triggered.connect(self.center_playhead)
        toolbar.addAction(self.fit_button)
        zoom_out = toolbar.addAction("−", lambda: self.zoom_step(-1))
        zoom_out.setToolTip("Zoom arrière (−)")
        toolbar.addWidget(self.zoom_slider)
        zoom_in = toolbar.addAction("+", lambda: self.zoom_step(1))
        zoom_in.setToolTip("Zoom avant (=)")
        toolbar.addSeparator()
        toolbar.addAction(self.snap_button)
        toolbar.addAction(self.follow_button)
        self._track_tool_actions = [toolbar.addSeparator()]
        tracks = QToolButton()
        tracks.setText("Pistes")
        tracks.setToolTip("Ajouter ou retirer une piste vidéo ou audio")
        tracks.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        track_menu = QMenu(tracks)
        for action, text in ((self.add_video_button, "Ajouter une piste vidéo"),
                             (self.add_audio_button, "Ajouter une piste audio"),
                             (self.remove_video_button, "Retirer la dernière piste vidéo vide"),
                             (self.remove_audio_button, "Retirer la dernière piste audio vide")):
            action.setText(text)
            track_menu.addAction(action)
        tracks.setMenu(track_menu)
        self._track_tool_actions.append(toolbar.addWidget(tracks))
        self._track_tool_actions.append(toolbar.addWidget(self.track_zoom_slider))
        toolbar.addAction(self.fit_tracks_button)
        self._track_tool_actions.append(self.fit_tracks_button)
        toolbar.addAction(self.maximize_button)
        help_action = toolbar.addAction("Aide")
        help_action.setToolTip("Raccourcis de la timeline")
        help_action.triggered.connect(self._navigation_help)
        self.toolbar = toolbar

        self.view = TimelineView()
        self.navigator = TimelineNavigator(self.view)
        self._has_content = False
        for slider in (self.zoom_slider, self.track_zoom_slider):
            slider.setTracking(False)
        self.zoom_slider.setValue(self._pps_to_slider(self.view.pixels_per_second))
        self.track_controls = TrackControlsWidget()
        self.track_controls_scroll = _LinkedHeaderScrollArea(self.view)
        self.track_controls_scroll.setFixedWidth(126)
        self.track_controls_scroll.setWidgetResizable(True)
        self.track_controls_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.track_controls_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.track_controls_scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.track_controls_scroll.setWidget(self.track_controls)
        # V0.10.7.1 : outils rapides dans le coin au-dessus des pistes (fixe,
        # comme la règle du temps).
        self.tool_corner = QWidget(self.track_controls_scroll)
        self.tool_corner.setObjectName("timelineToolCorner")
        self.tool_corner.setStyleSheet(
            "#timelineToolCorner{background:#171324;}"
            "#timelineToolCorner QToolButton{color:#e8eefb;background:#2d2448;"
            "border:1px solid #443967;border-radius:5px;font-weight:700;}"
            "#timelineToolCorner QToolButton:hover{background:#46347e;}"
        )
        corner_layout = QHBoxLayout(self.tool_corner)
        corner_layout.setContentsMargins(4, 3, 4, 3)
        corner_layout.setSpacing(4)
        self.layer_tool_button = QToolButton()
        self.layer_tool_button.setText("⧉")
        self.layer_tool_button.setToolTip(
            "Calque : fusion, image dans l’image, écran partagé, bordure"
        )
        self.layer_tool_button.clicked.connect(self.layerToolRequested)
        self.text_tool_button = QToolButton()
        self.text_tool_button.setText("T")
        self.text_tool_button.setToolTip("Outil Texte (T) : clique dans l’image pour placer un titre")
        self.text_tool_button.clicked.connect(self.textToolRequested)
        # V0.14.2 : « ⋯ » regroupe les autres outils (pistes, suivi, zoom…) ; en
        # mode Simple ils ne sont plus dans la barre.
        self.more_tools_button = QToolButton()
        self.more_tools_button.setText("⋯")
        self.more_tools_button.setToolTip("Autres outils : pistes, suivi, aimant, zoom")
        self.more_tools_button.clicked.connect(self._show_more_tools)
        for button in (self.layer_tool_button, self.text_tool_button, self.more_tools_button):
            button.setFixedSize(26, 23)
            corner_layout.addWidget(button)
        corner_layout.addStretch(1)
        self.tool_corner.setGeometry(0, 0, 126, 29)
        self.tool_corner.raise_()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 2, 6, 4)
        layout.setSpacing(3)
        layout.addWidget(toolbar)
        tracks_layout = QHBoxLayout()
        tracks_layout.setContentsMargins(0, 0, 0, 0)
        tracks_layout.setSpacing(6)
        tracks_layout.addWidget(self.track_controls_scroll)
        tracks_layout.addWidget(self.view, 1)
        # V0.6.2: vertical bar on the right (like Premiere) to shrink the tracks.
        self.track_zoom_vslider = QSlider(Qt.Orientation.Vertical)
        self.track_zoom_vslider.setRange(
            round(MIN_TRACK_ZOOM_PERCENT), round(MAX_TRACK_ZOOM_PERCENT)
        )
        self.track_zoom_vslider.setValue(100)
        self.track_zoom_vslider.setFixedWidth(18)
        self.track_zoom_vslider.setToolTip(
            "Hauteur des pistes : descendez pour voir toutes les pistes "
            "(Alt + molette, ou bouton « Toutes pistes »)"
        )
        # Un seul curseur visible pour la hauteur. L'alias reste synchronisé.
        self.track_zoom_vslider.setParent(self)
        self.track_zoom_vslider.hide()
        layout.addLayout(tracks_layout, 1)

        self.cut_button.triggered.connect(self.cutRequested)
        self.delete_button.triggered.connect(self._delete_current_selection)
        self.ripple_button.triggered.connect(
            lambda: self.rippleDeleteRequested.emit(self.selected_clip_ids)
        )
        self.add_video_button.triggered.connect(self.addVideoTrackRequested)
        self.remove_video_button.triggered.connect(self.removeVideoTrackRequested)
        self.add_audio_button.triggered.connect(self.addAudioTrackRequested)
        self.remove_audio_button.triggered.connect(self.removeAudioTrackRequested)
        self.maximize_button.triggered.connect(self.maximizeRequested)
        self.snap_button.toggled.connect(self._set_snap_enabled)
        self.follow_button.toggled.connect(self._set_follow_enabled)
        self.zoom_slider.valueChanged.connect(
            lambda step: self.view.set_pixels_per_second(self._slider_to_pps(step))
        )
        self.view.zoomChanged.connect(self._zoom_changed)
        self.track_zoom_slider.valueChanged.connect(self._set_track_zoom)
        self.track_zoom_vslider.valueChanged.connect(self._set_track_zoom)
        self.view.trackZoomChanged.connect(self._track_zoom_changed)
        self.fit_button.triggered.connect(self._fit_timeline)
        self.fit_tracks_button.triggered.connect(self._fit_tracks)
        self.view.selectionChanged.connect(self._selection_changed)
        self.view.deleteRequested.connect(self.deleteRequested)
        self.view.gapCloseRequested.connect(self.gapCloseRequested)
        self.view.rippleDeleteRequested.connect(self.rippleDeleteRequested)
        self.view.seekRequested.connect(self.seekRequested)
        self.view.scrubRequested.connect(self.scrubRequested)
        self.view.moveRequested.connect(self.moveRequested)
        self.view.trimStartRequested.connect(self.trimStartRequested)
        self.view.trimEndRequested.connect(self.trimEndRequested)
        self.view.insertMediaRequested.connect(self.insertMediaRequested)
        self.view.insertMediaListRequested.connect(self.insertMediaListRequested)
        self.view.soundDropRequested.connect(self.soundDropRequested)
        self.view.freezeFrameRequested.connect(self.freezeFrameRequested)
        self.view.transitionDurationRequested.connect(self.transitionDurationRequested)
        self.view.transitionRemoveRequested.connect(self.transitionRemoveRequested)
        self.view.transitionDropRequested.connect(self.transitionDropRequested)
        self.view.transitionSelected.connect(self.transitionSelected)
        self.view.transitionEditRequested.connect(self.transitionEditRequested)
        self.view.editPointSelected.connect(self.editPointSelected)
        self.view.keyframeMoveRequested.connect(self.keyframeMoveRequested)
        self.view.keyframeDeleteRequested.connect(self.keyframeDeleteRequested)
        self.view.keyframeSelected.connect(self.keyframeSelected)
        self.view.titleSelected.connect(self.titleSelected)
        self.view.titleSelected.connect(
            lambda _title_id: self._selection_changed(self.selected_clip_ids)
        )
        self.view.titleDeleteRequested.connect(self.titleDeleteRequested)
        self.view.titleBehindSubjectRequested.connect(self.titleBehindSubjectRequested)
        self.view.markerEditRequested.connect(self.markerEditRequested)
        self.view.titleDurationRequested.connect(self.titleDurationRequested)
        self.view.titleMoveRequested.connect(self.titleMoveRequested)
        self.view.subtitleSelected.connect(self.subtitleSelected)
        self.view.subtitleSelected.connect(
            lambda _cue_id: self._selection_changed(self.selected_clip_ids)
        )
        self.view.subtitleDeleteRequested.connect(self.subtitleDeleteRequested)
        self.view.subtitlesDeleteRequested.connect(self.subtitlesDeleteRequested)
        self.view.subtitleTimingRequested.connect(self.subtitleTimingRequested)
        self.view.subtitleEditRequested.connect(self.subtitleEditRequested)
        self.view.followSuspendedChanged.connect(self._follow_suspended_changed)
        self.view.maximizeRequested.connect(lambda: self.maximizeRequested.emit())
        self.track_controls.stateChanged.connect(self.trackStateRequested)

    @property
    def selected_clip_ids(self) -> list[str]:
        return self.view.selected_clip_ids

    @property
    def selected_keyframe(self) -> tuple[str, int] | None:
        return self.view.selected_keyframe

    @property
    def selected_title_id(self) -> str | None:
        return self.view.selected_title_id

    @property
    def selected_gap(self) -> tuple[int, int, int] | None:
        return self.view.selected_gap

    @property
    def selected_subtitle_id(self) -> str | None:
        return self.view.selected_subtitle_id

    @property
    def selected_cut(self) -> tuple[int, int, str, str] | None:
        return self.view.selected_cut

    def set_project(self, project: Project) -> None:
        if self.project is None or self.project.id != project.id:
            self.cancel_pending_waveforms()
            self._waveform_sources.clear()
            self.view.waveforms.clear()
            self.view.clip_thumbnails.clear()
            self._thumbnail_keys.clear()
        self.project = project
        self._update_track_buttons()
        self.track_controls.set_project(project)
        self.view.set_project(project)
        self._sync_navigation()
        self._request_waveforms()
        self._request_thumbnails()

    def set_position(self, position_us: int) -> None:
        self.view.set_position(position_us)
        self.navigator.set_position(position_us)

    def _sync_navigation(self) -> None:
        if self.project is None:
            return
        self.navigator.set_project(self.project)
        has_content = self.navigator.overview.duration > 0
        for action in (self.prev_edit, self.next_edit, self.center_action, self.fit_button):
            action.setEnabled(has_content)
        if has_content and not self._has_content and self.view.isVisible():
            # Une seule fois au premier dépôt, jamais en cours de montage.
            if self.navigator.overview.duration * self.view.pixels_per_second / 1e6 > self.view.viewport().width():
                self.view.fit_timeline()
            if self.view.verticalScrollBar().maximum() and self.view.track_zoom_percent == 100:
                self.view.fit_tracks()
        self._has_content = has_content
        self._zoom_changed(self.view.pixels_per_second)

    def center_playhead(self) -> None:
        self.view.pan_to_time(self.view.position_us, manual=False)

    def _jump_edit(self, direction: int) -> None:
        if self.view.command_center:
            self.view.command_center.trigger("play.prev_edit" if direction < 0 else "play.next_edit")
            self.center_playhead()

    def _navigation_help(self) -> None:
        from PySide6.QtWidgets import QMessageBox

        QMessageBox.information(self, "Naviguer dans le montage",
            "Cliquez sur la règle ou sur la vue d’ensemble pour déplacer la tête.\n"
            "Glissez dans la vue d’ensemble pour parcourir le montage.\n"
            "Saisissez un temps (1:30 ou 90) et appuyez sur Entrée.\n\n"
            "Ctrl + molette    Zoom sous la souris\n"
            "Maj + molette    Défilement horizontal\n"
            "Clic molette + glisser    Déplacement libre\n"
            "Alt + molette    Hauteur des pistes\n"
            "↑ et ↓    Point de montage précédent ou suivant\n"
            "Début et Fin    Limites du montage\n"
            "Recentrer    Retrouver la tête de lecture\n"
            "Tout voir    Afficher la séquence entière")

    def set_playing(self, playing: bool) -> None:
        self.view.set_playing(playing)
        self._playing_for_thumbnails = bool(playing)
        if not playing:
            self._pump_thumbnails()

    def refresh(self) -> None:
        if self.project is not None:
            self._update_track_buttons()
            self.track_controls.set_project(self.project)
            self.view.rebuild()
            self._sync_navigation()
        self._request_waveforms()
        self._request_thumbnails()

    def preview_clip_volume(self, clip_id: str, volume_db: float) -> None:
        self.view.preview_clip_volume(clip_id, volume_db)

    def set_silence_preview_ranges(
        self,
        ranges: list[tuple[str, int, int]],
    ) -> None:
        self.view.set_silence_preview_ranges(ranges)

    def set_scene_preview_points(self, points: list[tuple[str, int]]) -> None:
        self.view.set_scene_preview_points(points)

    def select_all_clips(self) -> None:
        self.view.select_all_clips()

    def toggle_snapping(self) -> None:
        self.snap_button.toggle()

    def _fit_timeline(self) -> None:
        value = self.view.fit_timeline()
        self._zoom_changed(value)

    def set_command_center(self, center) -> None:
        self.view.command_center = center

    def zoom_step(self, direction: int) -> None:
        """Zoom de la timeline d'un dixième de la course du curseur (touches = et -)."""

        step = ZOOM_SLIDER_STEPS // 10
        self.zoom_slider.setValue(self.zoom_slider.value() + (step if direction > 0 else -step))

    def _slider_to_pps(self, step: int) -> float:
        low = self.view.minimum_pixels_per_second()
        ratio = max(0.0, min(1.0, step / ZOOM_SLIDER_STEPS))
        return low * (MAX_PIXELS_PER_SECOND / low) ** ratio

    def _pps_to_slider(self, value: float) -> int:
        import math

        low = self.view.minimum_pixels_per_second()
        value = max(low, min(MAX_PIXELS_PER_SECOND, float(value)))
        if MAX_PIXELS_PER_SECOND <= low:
            return 0
        return round(ZOOM_SLIDER_STEPS * math.log(value / low) / math.log(MAX_PIXELS_PER_SECOND / low))

    def _zoom_changed(self, value: float) -> None:
        self.zoom_slider.blockSignals(True)
        self.zoom_slider.setValue(self._pps_to_slider(value))
        self.zoom_slider.blockSignals(False)

    def _set_track_zoom(self, value: int) -> None:
        self.view.set_track_zoom_percent(float(value))

    def _track_zoom_changed(self, value: float) -> None:
        for slider in (self.track_zoom_slider, self.track_zoom_vslider):
            slider.blockSignals(True)
            slider.setValue(round(value))
            slider.blockSignals(False)
        self.track_controls.set_track_zoom_percent(value)
        if self.project is not None:
            self.track_controls.set_project(self.project)

    def _fit_tracks(self) -> None:
        self.view.fit_tracks()

    def _selection_changed(self, clip_ids: list[str]) -> None:
        enabled = (
            bool(clip_ids)
            or bool(self.selected_title_id)
            or bool(self.selected_subtitle_id)
        )
        self.delete_button.setEnabled(enabled)
        self.ripple_button.setEnabled(bool(clip_ids))

    def _delete_current_selection(self) -> None:
        if self.selected_subtitle_id:
            ids = self.view.selected_subtitle_ids
            if len(ids) > 1:
                self.subtitlesDeleteRequested.emit(ids)
            else:
                self.subtitleDeleteRequested.emit(self.selected_subtitle_id)
            return
        if self.selected_title_id:
            self.titleDeleteRequested.emit(self.selected_title_id)
            return
        self.deleteRequested.emit(self.selected_clip_ids)

    def _set_snap_enabled(self, enabled: bool) -> None:
        self.view.set_snap_enabled(enabled)
        self.snap_button.setToolTip(
            "Aimant activé (S)" if enabled else "Aimant désactivé (S)")

    def toggle_follow(self) -> None:
        self.follow_button.toggle()

    @property
    def follow_enabled(self) -> bool:
        return self.follow_button.isChecked()

    def _set_follow_enabled(self, enabled: bool) -> None:
        self.view.set_follow_enabled(enabled)
        self.follow_button.setToolTip(
            "Suivi de la tête de lecture activé" if enabled else "Suivi de la tête de lecture désactivé")
        self.followModeChanged.emit(bool(enabled))

    def _follow_suspended_changed(self, suspended: bool) -> None:
        if not self.follow_button.isChecked():
            self.follow_button.setText("Suivi")
        elif suspended:
            self.follow_button.setText("Suivi en pause")
            self.follow_button.setToolTip(
                "Suivi suspendu après un défilement manuel ; il reprendra à la prochaine lecture"
            )
        else:
            self.follow_button.setText("Suivi")
            self.follow_button.setToolTip(
                "Suivi : faire défiler la timeline pour garder la tête de lecture visible"
            )
        self.followSuspendedChanged.emit(bool(suspended))

    # -- V0.14.2 : mode Simple et menu « ⋯ » -----------------------------------------

    def set_simple_mode(self, simple: bool) -> None:
        """En mode Simple, les outils de pistes quittent la barre (ils restent dans
        le menu « ⋯ » du coin et dans Ctrl+K)."""

        for action in self._track_tool_actions:
            action.setVisible(not simple)

    def _show_more_tools(self) -> None:
        center = self.view.command_center
        menu = center.context_menu("timeline_tools", self) if center is not None else None
        if menu is None:
            return
        button = self.more_tools_button
        center.show_menu(menu, button.mapToGlobal(button.rect().bottomLeft()))

    def _update_track_buttons(self) -> None:
        if self.project is None:
            return
        timeline = self.project.timeline

        video_count = timeline.video_track_count
        self.add_video_button.setEnabled(video_count < MAX_VIDEO_TRACKS)
        last_video_track = timeline.video_track_ids[-1]
        last_video_empty = not any(
            clip.track == last_video_track for clip in timeline.clips
        )
        self.remove_video_button.setEnabled(video_count > 1 and last_video_empty)
        self.add_video_button.setToolTip(
            f"Ajouter une piste vidéo" if video_count < MAX_VIDEO_TRACKS else f"{MAX_VIDEO_TRACKS} pistes vidéo maximum"
        )
        self.remove_video_button.setToolTip(
            "Supprimer la piste vidéo supérieure si elle est vide"
        )

        audio_count = timeline.audio_track_count
        self.add_audio_button.setEnabled(audio_count < 3)
        last_audio_track = timeline.audio_track_ids[-1]
        last_audio_empty = not any(
            clip.track == last_audio_track for clip in timeline.clips
        )
        self.remove_audio_button.setEnabled(audio_count > 1 and last_audio_empty)
        self.add_audio_button.setToolTip(
            "Ajouter A2 ou A3" if audio_count < 3 else "Trois pistes audio maximum"
        )
        self.remove_audio_button.setToolTip(
            "Supprimer la dernière piste audio vide"
        )

    def cancel_pending_waveforms(self) -> None:
        # Les travaux en cours peuvent se terminer, les autres ne décoderont
        # pas l'ancien montage. Ne retirer que les tâches effectivement en file.
        for key, task in list(self._waveform_tasks.items()):
            try:
                removed = self._waveform_pool.tryTake(task)
            except RuntimeError:  # signal de fin en attente dans le fil Qt
                removed = False
            if removed:
                self._waveform_tasks.pop(key, None)

    def _request_waveforms(self) -> None:
        if self.project is None:
            return
        media_ids = {clip.media_id for clip in self.project.timeline.clips}
        for media_id in media_ids:
            task_key = (self.project.id, media_id)
            media = self.project.media.get(media_id)
            if media is None:
                continue
            source = (media.source_path, media.duration_us, media.has_audio)
            if self._waveform_sources.get(media_id) != source:
                self._waveform_sources[media_id] = source
                if self.view.waveforms.pop(media_id, None) is not None:
                    for item in getattr(self.view, "_clip_items", {}).values():
                        if item.clip.media_id == media_id:
                            item.waveform = None
                            item._peaks_cache = None
                            item.update()
            if media_id in self.view.waveforms or task_key in self._waveform_tasks:
                continue
            if not media.has_audio:
                self.view.waveforms[media_id] = []
                continue
            task = WaveformTask(self.waveform_service, self.project.id, media)
            task.signals.finished.connect(self._waveform_ready)
            self._waveform_tasks[task_key] = task
            self._waveform_pool.start(task)

    def _waveform_ready(
        self,
        project_id: str,
        media_id: str,
        waveform: list[float],
    ) -> None:
        task = self._waveform_tasks.pop((project_id, media_id), None)
        if (
            self.project is None
            or self.project.id != project_id
            or self.project.media.get(media_id) is None
        ):
            return
        if task is not None and (task.media.source_path, task.media.duration_us, task.media.has_audio
                                 ) != self._waveform_sources.get(media_id):
            self._request_waveforms()
            return
        self.view.set_waveform(media_id, array("f", waveform))

    def _request_thumbnails(self) -> None:
        if self.project is None:
            return
        active_clip_ids = {clip.id for clip in self.project.timeline.clips}
        for clip_id in list(self._thumbnail_keys):
            if clip_id not in active_clip_ids:
                self._thumbnail_keys.pop(clip_id, None)
                self.view.set_clip_thumbnail(clip_id, None)

        signatures = {}
        for clip in self.project.timeline.clips:
            media = self.project.media.get(clip.media_id)
            if media is None or not self.project.timeline.is_video_track(clip.track) or not media.has_video:
                if self._thumbnail_keys.pop(clip.id, None) is not None:
                    self.view.set_clip_thumbnail(clip.id, None)
                continue
            if media.id not in signatures:
                signatures[media.id] = self.thumbnail_service.source_signature(media)
            source = signatures[media.id]
            if not source[1]:
                if self._thumbnail_keys.pop(clip.id, None) is not None:
                    self.view.set_clip_thumbnail(clip.id, None)
                continue
            source_position = (
                clip.freeze_source_us
                if clip.is_freeze_frame
                else (0 if media.is_image else clip.source_in_us)
            )
            cache_key = self.thumbnail_service.key_from_source(media, source_position, source)
            if self._thumbnail_keys.get(clip.id) == cache_key and clip.id in self.view.clip_thumbnails:
                continue
            task_key = (self.project.id, clip.id, cache_key)
            self._thumbnail_keys[clip.id] = cache_key
            if task_key in self._thumbnail_tasks:
                continue
            self.view.set_clip_thumbnail(clip.id, None)
            cached = self.thumbnail_service.cached_key_path(cache_key)
            if cached is not None:
                self._apply_clip_thumbnail(clip.id, cache_key, str(cached))
                continue
            request_id = task_key
            task = ThumbnailTask(
                self.thumbnail_service,
                request_id,
                media,
                source_position,
            )
            task.signals.finished.connect(self._thumbnail_ready)
            self._thumbnail_tasks[task_key] = task
            self._thumbnail_queue.append((task_key, task))
        self._pump_thumbnails()

    def _pump_thumbnails(self) -> None:
        if self._playing_for_thumbnails:
            return
        while self._thumbnail_queue and self._thumbnail_pool.activeThreadCount() < 1:
            task_key, task = self._thumbnail_queue.pop(0)
            _project_id, clip_id, cache_key = task_key
            if (self.project is None or _project_id != self.project.id
                    or self._thumbnail_keys.get(clip_id) != cache_key):
                # Clip supprimé ou recoupé entre-temps : vignette inutile.
                self._thumbnail_tasks.pop(task_key, None)
                continue
            self._thumbnail_pool.start(task)
            return
        if self._thumbnail_queue and not self._thumbnail_pump_pending:
            # Le fil précédent se termine juste après son signal : réessayer.
            self._thumbnail_pump_pending = True
            QTimer.singleShot(60, self._retry_thumbnail_pump)

    def _retry_thumbnail_pump(self) -> None:
        self._thumbnail_pump_pending = False
        self._pump_thumbnails()

    def _thumbnail_ready(self, request_id: object, path: str) -> None:
        try:
            project_id, clip_id, cache_key = request_id  # type: ignore[misc]
        except (TypeError, ValueError):
            return
        task_key = (str(project_id), str(clip_id), str(cache_key))
        self._thumbnail_tasks.pop(task_key, None)
        QTimer.singleShot(0, self._pump_thumbnails)
        if self.project is None or self.project.id != str(project_id):
            return
        self._apply_clip_thumbnail(str(clip_id), str(cache_key), path)

    def _apply_clip_thumbnail(self, clip_id: str, cache_key: str, path: str) -> None:
        if self._thumbnail_keys.get(clip_id) != cache_key or not path:
            return
        pixmap = QPixmap(path)
        if pixmap.isNull():
            return
        if self.project is None or self.project.timeline.clip_index(clip_id) < 0:
            return
        self.view.set_clip_thumbnail(clip_id, pixmap)
