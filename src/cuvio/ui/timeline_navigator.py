"""Navigation globale de la séquence, indépendante du zoom de la timeline."""
from __future__ import annotations

import re

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QLineEdit, QSizePolicy, QToolTip, QWidget

from cuvio.core.timecode import format_time


def parse_position(text: str) -> int | None:
    """Secondes, mm:ss ou hh:mm:ss, avec des fractions de seconde facultatives."""
    match = re.fullmatch(r"([0-9]{1,6}(?::[0-9]{1,2}){0,2})(?:[.,]([0-9]{1,6}))?", text.strip())
    if not match:
        return None
    parts = [int(x) for x in match[1].split(":")]
    if any(n >= 60 for n in parts[1:]):
        return None
    seconds = 0
    for part in parts:
        seconds = seconds * 60 + part
    return seconds * 1_000_000 + int((match[2] or "").ljust(6, "0"))


class _TimeField(QLineEdit):
    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.selectAll()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.clearFocus()
            event.accept()
            return
        super().keyPressEvent(event)


class Overview(QWidget):
    """Le fond est mis en cache. En lecture, seuls le curseur et le cadre changent."""
    seekRequested = Signal(object)

    def __init__(self, view):
        super().__init__()
        self.view = view
        self.duration = self.position = 0
        self._lanes = ()
        self._thumb = None
        self._anchor = None
        self._dragging = False
        self.setMinimumWidth(84)
        self.setFixedHeight(24)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName("Vue d’ensemble de la séquence")
        self.setToolTip("Cliquez pour aller à un instant. Glissez pour déplacer la vue sans déplacer la tête de lecture.")
        view.horizontalScrollBar().valueChanged.connect(self.update_view)
        view.horizontalScrollBar().rangeChanged.connect(self.update_view)
        view.zoomChanged.connect(self.update_view)

    def update_view(self, *_):
        self.update()

    def set_project(self, project):
        timeline = project.timeline
        duration = timeline.duration_us
        lanes = tuple((clip.timeline_start_us, clip.timeline_end_us,
                       0 if timeline.is_video_track(clip.track) else 1)
                      for clip in timeline.clips) + tuple(
            (title.timeline_start_us, title.timeline_end_us, 2) for title in timeline.title_clips
        )
        if lanes != self._lanes or duration != self.duration:
            self._lanes, self.duration, self._thumb = lanes, duration, None
            self.update()

    def _background(self):
        pix = QPixmap(self.size())
        pix.fill(QColor("#100d1b"))
        p = QPainter(pix)
        try:
            if self.duration:
                scale = self.width() / self.duration
                colors = ("#476898", "#358783", "#af75db")
                for start, end, lane in self._lanes:
                    left = round(start * scale)
                    p.fillRect(left, (7, 16, 3)[lane], max(1, round(end * scale) - left - 1),
                               (8, 4, 3)[lane], QColor(colors[lane]))
        finally:
            p.end()
        return pix

    def _window(self):
        width = self.width()
        pixels = max(1, self.duration * self.view.pixels_per_second / 1e6)
        span = min(width, max(5, self.view.viewport().width() * width / pixels))
        left = min(width - span, self.view.horizontalScrollBar().value() * width / pixels)
        return QRectF(left + 0.5, 1, span - 1, self.height() - 2)

    def paintEvent(self, event):
        if self._thumb is None or self._thumb.size() != self.size():
            self._thumb = self._background()
        p = QPainter(self)
        try:
            p.drawPixmap(0, 0, self._thumb)
            if not self.duration:
                p.setPen(QColor("#94a6bf"))
                p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter,
                           "Vue d’ensemble" if self.width() >= 130 else "")
                return
            p.setBrush(QColor(191, 157, 251, 40))
            p.setPen(QPen(QColor("#bf9dfb"), 1))
            p.drawRoundedRect(self._window(), 3, 3)
            x = min(self.width() - 1, max(1, self.position * self.width() / self.duration))
            p.setPen(QPen(QColor("#ff6378"), 2))
            p.drawLine(QPointF(x, 0), QPointF(x, self.height()))
        finally:
            p.end()

    def _time_at(self, x):
        return min(self.duration, max(0, round(x * self.duration / max(1, self.width()))))

    def mousePressEvent(self, event):
        if self.duration and event.button() == Qt.MouseButton.LeftButton:
            self._anchor = event.position()
            self._offset = (self._anchor.x() - self._window().center().x()
                            if self._window().contains(self._anchor) else 0)
            self._dragging = False
            event.accept()

    def mouseMoveEvent(self, event):
        if self._anchor is None:
            return
        if not self._dragging:
            if abs(event.position().x() - self._anchor.x()) < QApplication.startDragDistance():
                return
            self._dragging = True
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        self.view.pan_to_time(self._time_at(event.position().x() - self._offset))

    def mouseReleaseEvent(self, event):
        if self._anchor is None or event.button() != Qt.MouseButton.LeftButton:
            return
        self._anchor = None
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        if not self._dragging:
            self.seekRequested.emit(self._time_at(event.position().x()))
        self._dragging = False


class TimelineNavigator(QWidget):
    def __init__(self, view):
        super().__init__()
        self.view = view
        self.overview = Overview(view)
        self.time = _TimeField()
        self.time.setFixedWidth(112)
        self.time.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.time.setAccessibleName("Aller à un instant")
        self.time.setToolTip("Saisissez 90 ou 1:30, puis Entrée. Échap pour annuler.")
        self.time.setStyleSheet("color:#a7cdff;background:#18112b;border:1px solid #3e3262;"
                                "padding:3px 4px;border-radius:4px;font-weight:600;")
        self.end = QLabel()
        self.end.setStyleSheet("color:#9aaac1;")
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        row.addWidget(self.time)
        row.addWidget(self.overview, 1)
        row.addWidget(self.end)
        # V0.21.2 : la bande d'ensemble est retirée (Clément) ; on garde le
        # champ « Aller à un instant » (Ctrl+G).
        self.overview.hide()
        self.end.hide()
        row.addStretch(1)
        self.time.returnPressed.connect(self._go)
        self.time.editingFinished.connect(self._reset)
        self.overview.seekRequested.connect(self._seek)
        self._reset()

    def set_project(self, project):
        self.overview.set_project(project)
        self.time.setEnabled(self.overview.duration > 0)
        self.end.setText(format_time(self.overview.duration))

    def set_position(self, value):
        self.overview.position = value
        self.overview.update()
        if not self.time.hasFocus():
            self._reset()

    def _reset(self):
        if not self.time.hasFocus():
            self.time.setText(format_time(self.overview.position, True))

    def _go(self):
        target = parse_position(self.time.text())
        if target is None or target > self.overview.duration:
            QToolTip.showText(self.time.mapToGlobal(self.time.rect().bottomLeft()),
                              "Entrez un temps entre 0 et " + format_time(self.overview.duration, True)
                              + " (secondes ou min:sec).", self.time)
            self.time.selectAll()
            return
        self.view.setFocus()
        self._seek(target)

    def _seek(self, target):
        self.view.seekRequested.emit(target)
        self.view.pan_to_time(target, manual=False)
