from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QEvent, QMimeData, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QDrag, QPainter, QPen, QPixmap, QResizeEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QDialog,
    QFrame,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QPlainTextEdit,
    QToolButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from cuvio.core.audio import MAX_VOLUME_DB, MIN_VOLUME_DB
from cuvio.core.color import COLOR_PROPERTY_DEFAULTS, COLOR_PROPERTY_NAMES
from cuvio.core.models import MediaAsset, Project, TimelineClip
from cuvio.core.models.transition import (
    TRANSITION_ALIGNMENT_LABELS,
    TRANSITION_EASING_LABELS,
    TRANSITION_LABELS,
    transition_label,
    transition_duration_is_editable,
)
from cuvio.core.transitions import TRANSITION_MIME_TYPE
from cuvio.core.transition_package import package_transition_ids, transition_package
from cuvio.core.transition_recipes import (
    LEGACY_SLIDE_DIRECTIONS,
    TRANSITION_DIRECTION_LABELS,
    movement_direction,
)
from cuvio.core.timecode import format_time, frame_duration_us
from cuvio.ui.subtitle_style_gallery import SubtitleStyleGallery
from cuvio.ui.clip_effects_panel import ClipEffectsPanel
from cuvio.ui.layer_panel import LayerPanel
from cuvio.ui.ui_mode import AdvancedGroup, ui_mode
from cuvio.ui.wrapping_tabs import WrappingTabWidget
from cuvio.ui.transition_library_widget import TransitionLibraryWidget
from cuvio.ui.text_panel_widget import TitleInspectorPage


class ElidedLabel(QLabel):
    """Single-line label which keeps long media names readable."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._full_text = text
        self.setToolTip(text)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def set_full_text(self, text: str) -> None:
        self._full_text = text
        self.setToolTip(text)
        self._update_elision()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._update_elision()

    def _update_elision(self) -> None:
        available = max(20, self.contentsRect().width())
        super().setText(
            self.fontMetrics().elidedText(
                self._full_text,
                Qt.TextElideMode.ElideMiddle,
                available,
            )
        )


class SubtitleInspectorPage(QWidget):
    """Compact contextual editor backed by the canonical subtitle model."""

    cueChangeRequested = Signal(str, object)
    trackChangeRequested = Signal(object)
    deleteRequested = Signal(str)
    editorRequested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.cue_id: str | None = None
        self._project: Project | None = None
        self._updating = False

        self.text_edit = QPlainTextEdit()
        self.text_edit.setMaximumHeight(105)
        self.text_edit.setPlaceholderText("Texte du sous-titre")
        self.start_input = QDoubleSpinBox()
        self.end_input = QDoubleSpinBox()
        for field in (self.start_input, self.end_input):
            field.setRange(0.0, 86_400.0)
            field.setDecimals(3)
            field.setSingleStep(0.04)
            field.setSuffix(" s")
            field.setKeyboardTracking(False)
        self.position_input = QDoubleSpinBox()
        self.position_input.setRange(5.0, 95.0)
        self.position_input.setDecimals(1)
        self.position_input.setSingleStep(1.0)
        self.position_input.setSuffix(" %")
        self.position_input.setKeyboardTracking(False)
        self.visible_checkbox = QCheckBox("Piste visible")
        self.burn_in_checkbox = QCheckBox("Afficher et incruster")
        self.locked_checkbox = QCheckBox("Verrouiller la piste")
        self.apply_button = QPushButton("Appliquer")
        self.open_button = QPushButton("Ouvrir l’espace Sous-titres…")
        self.delete_button = QPushButton("Supprimer le sous-titre")

        form = QFormLayout()
        form.addRow("Texte", self.text_edit)
        form.addRow("Début", self.start_input)
        form.addRow("Fin", self.end_input)
        form.addRow("Position verticale", self.position_input)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 10)
        layout.setSpacing(8)
        hint = QLabel(
            "SOUS-TITRE SÉLECTIONNÉ\nLe style et la position appartiennent à toute la piste."
        )
        hint.setWordWrap(True)
        hint.setObjectName("inspectorHint")
        layout.addWidget(hint)
        layout.addLayout(form)
        self.style_gallery = SubtitleStyleGallery(columns=2, thumbnail_width=112)
        self.style_gallery.trackChangeRequested.connect(self.trackChangeRequested.emit)
        layout.addWidget(self.style_gallery)
        layout.addWidget(self.visible_checkbox)
        layout.addWidget(self.burn_in_checkbox)
        layout.addWidget(self.locked_checkbox)
        layout.addWidget(self.apply_button)
        layout.addWidget(self.open_button)
        layout.addWidget(self.delete_button)
        layout.addStretch(1)

        self.apply_button.clicked.connect(self._apply)
        self.position_input.editingFinished.connect(self._position_changed)
        self.visible_checkbox.toggled.connect(
            lambda value: self._track_changed("visible", bool(value))
        )
        self.burn_in_checkbox.toggled.connect(
            lambda value: self._track_changed("burn_in", bool(value))
        )
        self.locked_checkbox.toggled.connect(
            lambda value: self._track_changed("locked", bool(value))
        )
        self.open_button.clicked.connect(self._open_editor)
        self.delete_button.clicked.connect(self._delete)
        self._set_editable(False)

    def set_subtitle(self, project: Project, cue_id: str | None) -> None:
        self._project = project
        cue = next(
            (cue for cue in project.subtitles if cue.id == str(cue_id)),
            None,
        ) if cue_id else None
        self.cue_id = cue.id if cue is not None else None
        self._updating = True
        try:
            track = project.subtitle_track
            self.style_gallery.set_project(project)
            self.visible_checkbox.setChecked(bool(track.visible))
            self.burn_in_checkbox.setChecked(bool(track.burn_in))
            self.locked_checkbox.setChecked(bool(track.locked))
            self.position_input.setValue(float(track.position_y_percent))
            if cue is None:
                self.text_edit.clear()
                self.start_input.setValue(0.0)
                self.end_input.setValue(0.0)
            else:
                self.text_edit.setPlainText(cue.text)
                self.start_input.setValue(cue.start_us / 1_000_000)
                self.end_input.setValue(cue.end_us / 1_000_000)
        finally:
            self._updating = False
        self._set_editable(cue is not None)

    def _set_editable(self, has_cue: bool) -> None:
        locked = bool(self._project and self._project.subtitle_track.locked)
        for widget in (
            self.text_edit,
            self.start_input,
            self.end_input,
            self.apply_button,
            self.position_input,
            self.burn_in_checkbox,
            self.delete_button,
        ):
            widget.setEnabled(bool(has_cue) and not locked)
        self.visible_checkbox.setEnabled(self._project is not None)
        self.locked_checkbox.setEnabled(self._project is not None)
        self.open_button.setEnabled(bool(has_cue))

    def _apply(self) -> None:
        if self._updating or not self.cue_id:
            return
        self.cueChangeRequested.emit(
            self.cue_id,
            {
                "text": self.text_edit.toPlainText().strip(),
                "start_us": round(self.start_input.value() * 1_000_000),
                "end_us": round(self.end_input.value() * 1_000_000),
            },
        )

    def _position_changed(self) -> None:
        if not self._updating and self.cue_id:
            self.trackChangeRequested.emit(
                {"position_y_percent": float(self.position_input.value())}
            )

    def _track_changed(self, field: str, value: bool) -> None:
        if not self._updating:
            self.trackChangeRequested.emit({field: value})

    def _open_editor(self) -> None:
        if self.cue_id:
            self.editorRequested.emit(self.cue_id)

    def _delete(self) -> None:
        if self.cue_id:
            self.deleteRequested.emit(self.cue_id)


class ScrubbableDoubleSpinBox(QDoubleSpinBox):
    """Editable number field with Premiere-style horizontal scrubbing."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._scrub_origin_x = 0.0
        self._scrub_origin_value = 0.0
        self._scrubbing = False
        self._pointer_down = False
        self._mouse_grabbed = False
        self.lineEdit().installEventFilter(self)
        self.setToolTip(
            "Cliquez pour saisir une valeur, ou maintenez le clic gauche et "
            "glissez horizontalement."
        )

    def eventFilter(self, watched, event) -> bool:
        if watched is self.lineEdit():
            if event.type() == QEvent.Type.MouseButtonPress:
                if event.button() == Qt.MouseButton.LeftButton:
                    self._scrub_origin_x = event.globalPosition().x()
                    self._scrub_origin_value = self.value()
                    self._scrubbing = False
                    self._pointer_down = True
                    self.lineEdit().grabMouse()
                    self._mouse_grabbed = True
                    return True
            elif event.type() == QEvent.Type.MouseMove:
                if self._pointer_down:
                    delta = event.globalPosition().x() - self._scrub_origin_x
                    self._apply_scrub(delta, event.modifiers())
                    return True
            elif event.type() == QEvent.Type.MouseButtonRelease:
                if (
                    event.button() == Qt.MouseButton.LeftButton
                    and self._pointer_down
                ):
                    was_scrubbing = self._scrubbing
                    self._release_pointer()
                    if was_scrubbing:
                        self._finish_scrub()
                    else:
                        self.lineEdit().setFocus()
                        self.lineEdit().selectAll()
                    return True
            elif event.type() == QEvent.Type.UngrabMouse and self._pointer_down:
                was_scrubbing = self._scrubbing
                self._pointer_down = False
                self._mouse_grabbed = False
                if was_scrubbing:
                    self._finish_scrub()
                else:
                    self.unsetCursor()
                    self.lineEdit().unsetCursor()
                return False
        return super().eventFilter(watched, event)

    @property
    def is_scrubbing(self) -> bool:
        return self._scrubbing

    def _apply_scrub(self, delta: float, modifiers) -> bool:
        if not self._scrubbing and abs(delta) < 3:
            return False
        self._scrubbing = True
        multiplier = 1.0
        if modifiers & Qt.KeyboardModifier.ShiftModifier:
            multiplier = 0.1
        elif modifiers & Qt.KeyboardModifier.ControlModifier:
            multiplier = 10.0
        self.setCursor(Qt.CursorShape.SizeHorCursor)
        self.lineEdit().setCursor(Qt.CursorShape.SizeHorCursor)
        self.setValue(
            self._scrub_origin_value + delta * self.singleStep() * multiplier
        )
        return True

    def _finish_scrub(self) -> None:
        self._scrubbing = False
        self.unsetCursor()
        self.lineEdit().unsetCursor()
        self.editingFinished.emit()

    def _release_pointer(self) -> None:
        self._pointer_down = False
        if self._mouse_grabbed:
            self.lineEdit().releaseMouse()
            self._mouse_grabbed = False


class DbSpinBox(ScrubbableDoubleSpinBox):
    def textFromValue(self, value: float) -> str:
        sign = "+" if value > 0 else ""
        return sign + self.locale().toString(value, "f", self.decimals())




class TransitionPresetButton(QToolButton):
    """Compact family button: click to apply, double-click to configure."""

    applyRequested = Signal(str, int)
    configureRequested = Signal(str)

    def __init__(
        self,
        kind: str,
        label: str,
        duration_provider,
        parent=None,
        *,
        family: str = "fade",
    ) -> None:
        super().__init__(parent)
        self.kind = str(kind)
        self.family = str(family)
        self._duration_provider = duration_provider
        self._press_pos = QPoint()
        self._drag_started = False
        self._double_clicking = False
        self._single_click_timer = QTimer(self)
        self._single_click_timer.setSingleShot(True)
        self._single_click_timer.setInterval(280)
        self._single_click_timer.timeout.connect(
            lambda: self.applyRequested.emit(
                self.kind, self._default_duration_us()
            )
        )
        self.setText(label)
        self.setObjectName("transitionFamilyButton")
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.setMinimumHeight(38)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setToolTip(
            f"{label} — clic : appliquer le choix par défaut. "
            "Double-clic : choisir le type et ses propriétés. "
            "Vous pouvez aussi le glisser sur une coupe."
        )

    @staticmethod
    def _preview_icon(kind: str):
        from PySide6.QtGui import QIcon
        pm = QPixmap(132, 62)
        pm.fill(QColor("#13101d"))
        painter = QPainter(pm)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = pm.rect().adjusted(2, 2, -2, -2)
        half = rect.width() // 2
        left = rect.adjusted(0, 0, -half, 0)
        right = rect.adjusted(half, 0, 0, 0)
        painter.fillRect(left, QColor("#612eba"))
        painter.fillRect(right, QColor("#b56a2c"))
        if kind == "fade_black":
            painter.fillRect(rect.adjusted(rect.width()//3, 0, -rect.width()//3, 0), QColor("#060509"))
        elif kind == "fade_white":
            painter.fillRect(rect.adjusted(rect.width()//3, 0, -rect.width()//3, 0), QColor("#f5f6f8"))
        elif kind == "soft_dissolve":
            painter.setOpacity(0.45)
            painter.fillRect(rect.adjusted(rect.width()//4, 0, -rect.width()//4, 0), QColor("#8b68c7"))
            painter.setOpacity(1.0)
        elif kind.startswith("slide_"):
            painter.fillRect(rect, QColor("#612eba"))
            moving = rect.adjusted(rect.width()//3, 4, -4, -4)
            painter.fillRect(moving, QColor("#b56a2c"))
            painter.setPen(QPen(QColor("#ffffff"), 2.2))
            center = rect.center()
            if kind == "slide_left":
                painter.drawLine(center.x()+18, center.y(), center.x()-18, center.y())
                painter.drawLine(center.x()-18, center.y(), center.x()-10, center.y()-7)
                painter.drawLine(center.x()-18, center.y(), center.x()-10, center.y()+7)
            elif kind == "slide_right":
                painter.drawLine(center.x()-18, center.y(), center.x()+18, center.y())
                painter.drawLine(center.x()+18, center.y(), center.x()+10, center.y()-7)
                painter.drawLine(center.x()+18, center.y(), center.x()+10, center.y()+7)
            elif kind == "slide_up":
                painter.drawLine(center.x(), center.y()+18, center.x(), center.y()-18)
                painter.drawLine(center.x(), center.y()-18, center.x()-7, center.y()-10)
                painter.drawLine(center.x(), center.y()-18, center.x()+7, center.y()-10)
            else:
                painter.drawLine(center.x(), center.y()-18, center.x(), center.y()+18)
                painter.drawLine(center.x(), center.y()+18, center.x()-7, center.y()+10)
                painter.drawLine(center.x(), center.y()+18, center.x()+7, center.y()+10)
        elif kind == "circle_reveal":
            painter.fillRect(rect, QColor("#612eba"))
            painter.setBrush(QColor("#b56a2c"))
            painter.setPen(QPen(QColor("#f5e7d8"), 2))
            painter.drawEllipse(rect.center(), 22, 22)
        elif kind == "zoom_soft":
            painter.setOpacity(0.55)
            painter.fillRect(rect.adjusted(13, 7, -13, -7), QColor("#b56a2c"))
            painter.setOpacity(1.0)
            painter.setPen(QPen(QColor("#ffffff"), 2))
            painter.drawLine(rect.center().x()-13, rect.center().y(), rect.center().x()+13, rect.center().y())
            painter.drawLine(rect.center().x()+13, rect.center().y(), rect.center().x()+7, rect.center().y()-5)
            painter.drawLine(rect.center().x()+13, rect.center().y(), rect.center().x()+7, rect.center().y()+5)
        elif kind == "blur_dissolve":
            painter.setOpacity(0.30)
            for inset in (4, 9, 14):
                painter.fillRect(rect.adjusted(inset, inset//2, -inset, -inset//2), QColor("#cbb6ef"))
            painter.setOpacity(1.0)
        elif kind == "lens_blur":
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#a9c9ff"))
            painter.setOpacity(0.18)
            painter.drawEllipse(rect.adjusted(9, 2, -9, -2))
            painter.setOpacity(0.35)
            painter.drawEllipse(rect.adjusted(25, 9, -25, -9))
            painter.setOpacity(0.75)
            painter.drawEllipse(rect.adjusted(42, 16, -42, -16))
            painter.setOpacity(1.0)
        elif kind == "zoom_impact":
            painter.setPen(QPen(QColor("#ffffff"), 2.2))
            painter.drawRect(rect.adjusted(17, 8, -17, -8))
            painter.drawRect(rect.adjusted(29, 15, -29, -15))
        elif kind == "flash_bloom":
            painter.setOpacity(0.35)
            painter.setBrush(QColor("#ffffff"))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(rect.adjusted(24, 3, -24, -3))
            painter.setOpacity(0.80)
            painter.drawEllipse(rect.adjusted(43, 14, -43, -14))
            painter.setOpacity(1.0)
        elif kind == "cinema_shutter":
            painter.fillRect(rect.adjusted(0, 0, 0, -rect.height()*2//3), QColor("#060509"))
            painter.fillRect(rect.adjusted(0, rect.height()*2//3, 0, 0), QColor("#060509"))
            painter.setPen(QPen(QColor("#dce7f8"), 1.4))
            painter.drawLine(rect.left()+8, rect.center().y(), rect.right()-8, rect.center().y())
        elif kind == "light_sweep":
            painter.setOpacity(0.75)
            painter.fillRect(rect.adjusted(rect.width()*5//9, 0, -rect.width()*3//9, 0), QColor("#ffffff"))
            painter.setOpacity(0.28)
            painter.fillRect(rect.adjusted(rect.width()*4//9, 0, -rect.width()*2//9, 0), QColor("#d9edff"))
            painter.setOpacity(1.0)
        elif kind == "light_leak":
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#ff8b3d"))
            painter.setOpacity(0.34)
            painter.drawEllipse(rect.adjusted(-18, 8, -46, -8))
            painter.setBrush(QColor("#ffd17c"))
            painter.setOpacity(0.52)
            painter.drawEllipse(rect.adjusted(19, 17, -73, -17))
            painter.setOpacity(1.0)
        else:
            painter.setOpacity(0.48)
            painter.fillRect(rect.adjusted(rect.width()//3, 0, -rect.width()//3, 0), QColor("#8b6f75"))
            painter.setOpacity(1.0)
        painter.setPen(QPen(QColor("#dce7f8"), 1))
        painter.drawRect(rect)
        painter.drawLine(rect.center().x(), rect.top()+5, rect.center().x(), rect.bottom()-5)
        painter.end()
        return QIcon(pm)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_pos = event.pos()
            self._drag_started = False
            if not self._double_clicking:
                self._double_clicking = False
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if not (event.buttons() & Qt.MouseButton.LeftButton):
            return super().mouseMoveEvent(event)
        if (event.pos() - self._press_pos).manhattanLength() < 8:
            return super().mouseMoveEvent(event)
        self._drag_started = True
        self._single_click_timer.stop()
        duration_us = self._default_duration_us()
        mime = QMimeData()
        mime.setData(TRANSITION_MIME_TYPE, f"{self.kind}|{duration_us}".encode("utf-8"))
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.setPixmap(self.grab())
        drag.exec(Qt.DropAction.CopyAction)

    def _default_duration_us(self) -> int:
        package = transition_package(self.kind)
        if package is not None:
            return int(package.default_duration_us)
        return max(1, int(self._duration_provider()))

    def mouseReleaseEvent(self, event) -> None:
        super().mouseReleaseEvent(event)
        if self._double_clicking:
            self._double_clicking = False
            return
        if event.button() == Qt.MouseButton.LeftButton and not self._drag_started:
            self._single_click_timer.start()

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._single_click_timer.stop()
            self._double_clicking = True
            self.configureRequested.emit(self.family)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

class TransitionWorkspaceDialog(QDialog):
    """Large, complete transition workspace used by the Effects inspector.

    The V32.1 experiment enlarged one transition preview, which did not solve
    the actual problem: the whole transition workflow was cramped in the right
    inspector. V32.2 opens the complete library *and* the selected-transition
    controls in one resizable window while preserving the same controller
    signals as the compact panel.
    """

    applyRequested = Signal(str, int)
    configureRequested = Signal(str)
    editRequested = Signal(str)
    durationChangeRequested = Signal(str, int)
    removeRequested = Signal(str)
    resetRequested = Signal(str)
    defaultDurationChanged = Signal(float)

    def __init__(self, default_duration_s: float, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.project: Project | None = None
        self.transition_id: str | None = None
        self._updating = False
        self.setWindowTitle("Transitions vidéo — Cuvio")
        from cuvio.ui.screen_fit import fit_window

        fit_window(self, 1220, 820, 900, 620)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)

        header = QHBoxLayout()
        title = QLabel("Transitions vidéo")
        font = title.font()
        font.setPointSize(max(14, font.pointSize() + 4))
        font.setBold(True)
        title.setFont(font)
        header.addWidget(title, 1)
        header.addWidget(QLabel("Durée par défaut"))
        self.default_duration = QDoubleSpinBox()
        self.default_duration.setRange(0.08, 10.0)
        self.default_duration.setDecimals(2)
        self.default_duration.setSingleStep(0.10)
        self.default_duration.setSuffix(" s")
        self.default_duration.setValue(float(default_duration_s))
        self.default_duration.setKeyboardTracking(False)
        self.default_duration.valueChanged.connect(self.defaultDurationChanged.emit)
        header.addWidget(self.default_duration)
        root.addLayout(header)

        hint = QLabel(
            "Une case par famille. Ouvrez une famille pour choisir sa variante, "
            "recherchez par nom ou utilisez les favoris."
        )
        hint.setObjectName("inspectorHint")
        hint.setWordWrap(True)
        root.addWidget(hint)

        body = QHBoxLayout()
        body.setSpacing(12)
        self.library = TransitionLibraryWidget(
            self._default_duration_us,
            self,
            expanded=True,
        )
        self.library.applyRequested.connect(self.applyRequested.emit)
        self.library.configureRequested.connect(self.configureRequested.emit)
        body.addWidget(self.library, 3)

        selected = QFrame()
        selected.setObjectName("inspectorSection")
        selected.setMinimumWidth(280)
        selected.setMaximumWidth(360)
        selected_layout = QVBoxLayout(selected)
        selected_layout.setContentsMargins(12, 12, 12, 12)
        selected_layout.setSpacing(8)
        selected_title = QLabel("TRANSITION SÉLECTIONNÉE")
        selected_title.setObjectName("inspectorSectionTitle")
        selected_layout.addWidget(selected_title)
        self.selected_label = QLabel("Aucune transition sélectionnée")
        self.selected_label.setObjectName("inspectorHint")
        self.selected_label.setWordWrap(True)
        selected_layout.addWidget(self.selected_label)

        duration_row = QHBoxLayout()
        duration_row.addWidget(QLabel("Durée"))
        self.duration_input = QDoubleSpinBox()
        self.duration_input.setRange(0.08, 10.0)
        self.duration_input.setDecimals(2)
        self.duration_input.setSingleStep(0.05)
        self.duration_input.setSuffix(" s")
        self.duration_input.setKeyboardTracking(False)
        self.duration_input.setEnabled(False)
        self.duration_input.editingFinished.connect(self._commit_duration)
        duration_row.addWidget(self.duration_input, 1)
        selected_layout.addLayout(duration_row)

        self.edit_button = QPushButton("Modifier les propriétés…")
        self.edit_button.setEnabled(False)
        self.edit_button.clicked.connect(self._edit)
        selected_layout.addWidget(self.edit_button)
        self.reset_button = QPushButton("Réinitialiser les réglages")
        self.reset_button.setEnabled(False)
        self.reset_button.clicked.connect(self._reset)
        selected_layout.addWidget(self.reset_button)
        self.remove_button = QPushButton("Retirer la transition")
        self.remove_button.setEnabled(False)
        self.remove_button.clicked.connect(self._remove)
        selected_layout.addWidget(self.remove_button)
        selected_layout.addStretch(1)
        body.addWidget(selected, 1)
        root.addLayout(body, 1)

        footer = QHBoxLayout()
        footer.addStretch(1)
        close = QPushButton("Fermer")
        close.clicked.connect(self.accept)
        footer.addWidget(close)
        root.addLayout(footer)

    def _default_duration_us(self) -> int:
        return round(float(self.default_duration.value()) * 1_000_000)

    def set_transition_selection(self, project: Project, transition_id: str | None) -> None:
        self.project = project
        self.transition_id = str(transition_id) if transition_id else None
        transition = None
        if self.transition_id:
            index = project.timeline.transition_index(self.transition_id)
            if index >= 0:
                transition = project.timeline.transitions[index]
        self._updating = True
        try:
            if transition is None:
                self.transition_id = None
                self.selected_label.setText("Aucune transition sélectionnée")
                self.duration_input.setEnabled(False)
                self.edit_button.setEnabled(False)
                self.reset_button.setEnabled(False)
                self.remove_button.setEnabled(False)
                return
            alignment = TRANSITION_ALIGNMENT_LABELS.get(transition.alignment, transition.alignment)
            easing = TRANSITION_EASING_LABELS.get(transition.easing, transition.easing)
            name = transition_label(transition.kind)
            if transition.kind in {
                "slide", "push", "whip_pan", "zoom_in_out", "motion_pop",
                "unfold", "spiral", *LEGACY_SLIDE_DIRECTIONS,
            }:
                direction = movement_direction(transition.kind, transition.recipe_parameters)
                name += f" — {TRANSITION_DIRECTION_LABELS.get(direction, direction)}"
            self.selected_label.setText(f"{name} · {alignment} · Courbe {easing.lower()}")
            self.duration_input.setEnabled(transition_duration_is_editable(transition.kind))
            self.duration_input.setValue(transition.duration_us / 1_000_000)
            self.edit_button.setEnabled(True)
            self.reset_button.setEnabled(True)
            self.remove_button.setEnabled(True)
        finally:
            self._updating = False

    def _commit_duration(self) -> None:
        if self._updating or not self.transition_id:
            return
        self.durationChangeRequested.emit(
            self.transition_id,
            round(float(self.duration_input.value()) * 1_000_000),
        )

    def _edit(self) -> None:
        if self.transition_id:
            self.editRequested.emit(self.transition_id)

    def _reset(self) -> None:
        if self.transition_id:
            self.resetRequested.emit(self.transition_id)

    def _remove(self) -> None:
        if self.transition_id:
            self.removeRequested.emit(self.transition_id)


class ClipInspectorWidget(QWidget):
    volumePreviewRequested = Signal(str, object)
    volumeChangeRequested = Signal(str, object)
    muteChangeRequested = Signal(str, bool)
    audioResetRequested = Signal(str)
    transformPreviewRequested = Signal(str, object)
    transformChangeRequested = Signal(str, object)
    keyframeTransformChangeRequested = Signal(str, object, object)
    transformResetRequested = Signal(str)
    keyframeAddRequested = Signal(str, object, object)
    keyframeRemoveRequested = Signal(str, object)
    keyframeClearRequested = Signal(str)
    keyframeInterpolationRequested = Signal(str, object, str)
    keyframeSeekRequested = Signal(object)
    propertyKeyframeToggleRequested = Signal(str, str, object, object)
    propertyKeyframeInterpolationRequested = Signal(str, str, object, str)
    propertyResetRequested = Signal(str, str)
    propertiesCopyRequested = Signal(str)
    propertiesPasteRequested = Signal(str)
    fadeChangeRequested = Signal(str, object)
    cropChangeRequested = Signal(str, object)
    cropModeRequested = Signal(str, bool)
    fitRequested = Signal(str, bool)
    flipChangeRequested = Signal(str, object)
    colorPreviewRequested = Signal(str, object)
    colorChangeRequested = Signal(str, object)
    colorEnabledRequested = Signal(str, bool)
    colorResetRequested = Signal(str, str)
    colorAutoRequested = Signal(str, float)
    colorCopyRequested = Signal(str)
    colorPasteRequested = Signal(str)
    lutImportRequested = Signal(str)
    lutRelinkRequested = Signal(str)
    lutSelectionRequested = Signal(str, str)
    lutPreviewRequested = Signal(str, float)
    lutChangeRequested = Signal(str, float)
    lutEnabledRequested = Signal(str, bool)
    lutClearRequested = Signal(str)
    lutGalleryRequested = Signal(str)
    speedChangeRequested = Signal(str, float, bool)
    # V0.10.10 : rampes, inversion, rembobinage, son détaché et coupes J / L.
    speedRampRequested = Signal(str, str)
    reverseRequested = Signal(str)
    rewindRequested = Signal(str)
    detachAudioRequested = Signal(str)
    jlCutRequested = Signal(str, str, float)
    transitionApplyRequested = Signal(str, int)
    transitionConfigureRequested = Signal(str)
    transitionEditRequested = Signal(str)
    transitionDurationChangeRequested = Signal(str, int)
    transitionRemoveRequested = Signal(str)
    transitionResetRequested = Signal(str)
    titleChangeRequested = Signal(str, object)
    titleDeleteRequested = Signal(str)
    titlePropertyKeyframeToggleRequested = Signal(str, str, object, object)
    titlePropertyKeyframeInterpolationRequested = Signal(str, str, object, str)
    titleAnimationSetRequested = Signal(str, str, str, int, object)
    titleAnimationRemoveRequested = Signal(str, str)
    titleKeyframePointRequested = Signal(str, object, object)
    titleKeyframePointRemoveRequested = Signal(str, object)
    titleKeyframePointInterpolationRequested = Signal(str, object, str)
    titleKeyframesClearRequested = Signal(str, object)
    titleRestoreRequested = Signal(str, object)
    subtitleChangeRequested = Signal(str, object)
    subtitleTrackChangeRequested = Signal(object)
    subtitleDeleteRequested = Signal(str)
    subtitleEditorRequested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.project: Project | None = None
        self.clip_id: str | None = None
        self._pending_volume: tuple[str, float] | None = None
        self._volume_timer = QTimer(self)
        self._volume_timer.setSingleShot(True)
        self._volume_timer.setInterval(300)
        self._volume_timer.timeout.connect(self._commit_volume)
        self._pending_transform: tuple[
            str, dict[str, float], int | None
        ] | None = None
        self._playhead_position_us = 0
        self._selected_keyframe_time_us: int | None = None
        self._last_transform_display_us = -1_000_000
        self._updating_keyframe_controls = False
        self._transform_timer = QTimer(self)
        self._transform_timer.setSingleShot(True)
        self._transform_timer.setInterval(300)
        self._transform_timer.timeout.connect(self._commit_transform)
        self._pending_crop: tuple[str, dict[str, object]] | None = None
        self._crop_timer = QTimer(self)
        self._crop_timer.setSingleShot(True)
        self._crop_timer.setInterval(250)
        self._crop_timer.timeout.connect(self._commit_crop)
        self._pending_color: tuple[str, dict[str, float]] | None = None
        self._color_timer = QTimer(self)
        self._color_timer.setSingleShot(True)
        self._color_timer.setInterval(300)
        self._color_timer.timeout.connect(self._commit_color)
        self._pending_lut: tuple[str, float] | None = None
        self._lut_timer = QTimer(self)
        self._lut_timer.setSingleShot(True)
        self._lut_timer.setInterval(300)
        self._lut_timer.timeout.connect(self._commit_lut_intensity)
        self._lut_library_items: list[dict[str, str]] = []
        self._updating_lut_controls = False
        self.transition_id: str | None = None
        self._updating_transition_controls = False
        self._transition_workspace: TransitionWorkspaceDialog | None = None

        self.name_label = ElidedLabel("Aucun clip")
        self.name_label.setObjectName("inspectorTitle")

        # The animation engine remains property-based internally, but the
        # inspector deliberately exposes one point for the complete clip
        # state. This keeps the workflow predictable and the panel compact.
        self.property_keyframe_buttons: dict[str, QPushButton] = {}
        self.property_reset_buttons: dict[str, QPushButton] = {}
        self.animation_bar = self._build_animation_bar()

        # V0.10.9.1 : onglets qui passent à la ligne (tous visibles).
        self.tabs = WrappingTabWidget()
        self.tabs.setObjectName("inspectorTabs")
        self.tabs.strip.setStyleSheet(
            "QPushButton#wrappingTabButton{padding:5px 10px;border-radius:6px;"
            "color:#aeb9ca;background:#201a31;border:1px solid #312948;}"
            "QPushButton#wrappingTabButton:hover{color:#ffffff;border-color:#4f3b8c;}"
            "QPushButton#wrappingTabButton:checked{color:#ffffff;background:#5424a8;"
            "border-color:#672fc8;}"
            "QPushButton#wrappingTabButton:disabled{color:#5d5574;background:#181523;}"
        )
        self.tabs.setDocumentMode(True)
        self.tabs.tabBar().setExpanding(True)
        self.tabs.tabBar().setObjectName("inspectorTabBar")
        video_page = self._build_video_tab()
        audio_page = self._build_audio_tab()
        # Audio is a collapsible group in Properties, not a third main tab.
        audio_body = audio_page.takeWidget()
        audio_page.deleteLater()
        audio_layout = QVBoxLayout()
        audio_layout.setContentsMargins(0, 0, 0, 0)
        audio_layout.addWidget(audio_body)
        self.audio_section = self._collapsible_section("AUDIO", audio_layout, expanded=False)
        self.properties_content_layout.insertWidget(1, self.audio_section)
        self.effects_page = self._build_effects_tab()
        self.transitions_page = self._build_transitions_tab()
        self.title_page = TitleInspectorPage()
        self.title_page.changeRequested.connect(self.titleChangeRequested.emit)
        self.title_page.deleteRequested.connect(self.titleDeleteRequested.emit)
        self.title_page.propertyKeyframeToggleRequested.connect(
            self.titlePropertyKeyframeToggleRequested.emit
        )
        self.title_page.propertyKeyframeInterpolationRequested.connect(
            self.titlePropertyKeyframeInterpolationRequested.emit
        )
        self.title_page.animationSetRequested.connect(
            self.titleAnimationSetRequested.emit
        )
        self.title_page.animationRemoveRequested.connect(
            self.titleAnimationRemoveRequested.emit
        )
        self.title_page.keyframePointRequested.connect(
            self.titleKeyframePointRequested.emit
        )
        self.title_page.keyframePointRemoveRequested.connect(
            self.titleKeyframePointRemoveRequested.emit
        )
        self.title_page.keyframePointInterpolationRequested.connect(
            self.titleKeyframePointInterpolationRequested.emit
        )
        self.title_page.keyframesClearRequested.connect(
            self.titleKeyframesClearRequested.emit
        )
        self.title_page.seekRequested.connect(self.keyframeSeekRequested.emit)
        self.title_page.restoreRequested.connect(self.titleRestoreRequested.emit)
        self.title_effects_page = self._build_title_effects_tab()
        self.effects_stack = QStackedWidget()
        self.effects_stack.addWidget(self.effects_page)
        self.effects_stack.addWidget(self.title_effects_page)
        self.empty_page = QWidget()
        empty_layout = QVBoxLayout(self.empty_page)
        empty_layout.setContentsMargins(12, 14, 12, 12)
        empty_layout.setSpacing(10)
        heading = QLabel("Que voulez-vous faire ?")
        heading.setStyleSheet("font-weight:600; font-size:14px; color:#e4eeff;")
        empty_layout.addWidget(heading)
        hint = QLabel("Sélectionnez un clip pour régler l’image, le son ou les effets.")
        hint.setWordWrap(True)
        hint.setObjectName("inspectorHint")
        empty_layout.addWidget(hint)
        self.quick_title = QPushButton("+  Ajouter un titre")
        self.quick_title.clicked.connect(lambda: self.tabs.setCurrentIndex(3))
        self.quick_title.setProperty("accent", True)
        empty_layout.addWidget(self.quick_title)
        self.quick_transition = QPushButton("Parcourir les transitions")
        self.quick_transition.clicked.connect(lambda: self.tabs.setCurrentIndex(5))
        empty_layout.addWidget(self.quick_transition)
        empty_layout.addStretch(1)
        self.effects_stack.addWidget(self.empty_page)
        self.tabs.addTab(video_page, "Propriétés")
        self.tabs.addTab(self.color_page, "Couleur")
        self.tabs.addTab(self.effects_stack, "Effets")
        self.tabs.addTab(self.title_page, "Texte")
        self.subtitle_page = SubtitleInspectorPage()
        self.subtitle_page.cueChangeRequested.connect(
            self.subtitleChangeRequested.emit
        )
        self.subtitle_page.trackChangeRequested.connect(
            self.subtitleTrackChangeRequested.emit
        )
        self.subtitle_page.deleteRequested.connect(
            self.subtitleDeleteRequested.emit
        )
        self.subtitle_page.editorRequested.connect(
            self.subtitleEditorRequested.emit
        )
        subtitle_scroll = QScrollArea()
        subtitle_scroll.setWidgetResizable(True)
        subtitle_scroll.setFrameShape(QFrame.Shape.NoFrame)
        subtitle_scroll.setWidget(self.subtitle_page)
        self.subtitle_tab = subtitle_scroll
        self.tabs.addTab(subtitle_scroll, "Sous-titres")
        # Ajouté en dernier : les autres onglets gardent leur numéro.
        self.transitions_tab_index = self.tabs.addTab(self.transitions_page, "Transitions")
        self.tabs.setTabToolTip(
            self.transitions_tab_index, "Bibliothèque et réglages des transitions entre clips"
        )
        # V0.10.7 : onglet Calque (ajouté après Transitions, mêmes numéros).
        layer_content = QWidget()
        layer_layout = QVBoxLayout(layer_content)
        layer_layout.setContentsMargins(5, 6, 5, 8)
        self.layer_panel = LayerPanel(layer_content)
        layer_layout.addWidget(self.layer_panel)
        layer_layout.addStretch(1)
        self.layer_page = self._scroll_page(layer_content)
        self.layer_tab_index = self.tabs.addTab(self.layer_page, "Calque")
        self.tabs.setTabToolTip(
            self.layer_tab_index,
            "Mode de fusion, image dans l’image, écran partagé, bordure et coins",
        )
        self.tabs.setTabToolTip(0, "Transformations, audio, recadrage et fondus")
        self.tabs.setTabToolTip(1, "LUT, correction automatique et réglages couleur")
        self.tabs.setTabToolTip(2, "Effets adaptés à l’élément sélectionné")
        self.tabs.setTabToolTip(3, "Texte, police, style, couleur et placement")
        self.tabs.setTabToolTip(4, "Texte, timecodes et réglages de la piste de sous-titres")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 5, 6, 5)
        layout.setSpacing(4)
        layout.addWidget(self.name_label)
        layout.addWidget(self.animation_bar)
        layout.addWidget(self.tabs.strip)
        layout.addWidget(self.tabs, 1)
        self.setEnabled(True)
        self.animation_bar.setEnabled(False)
        # V0.14.2 : en mode Simple, la barre d'animation (images-clés) et l'onglet
        # Calque n'apparaissent pas ; l'outil ⧉ de la timeline les révèle.
        self.title_page.transform_section.setVisible(True)
        self._layer_tab_revealed = False
        ui_mode().changed.connect(lambda _simple: self._apply_ui_mode())
        self._apply_ui_mode()
        self.tabs.setTabEnabled(0, False)
        self.tabs.setTabEnabled(1, False)
        self.tabs.setTabEnabled(3, True)
        self.tabs.setTabEnabled(4, False)
        self.tabs.currentChanged.connect(self._sync_animation_bar)

    def _sync_animation_bar(self, *_args) -> None:
        self.animation_bar.setVisible(bool(self.clip_id) and not ui_mode().simple
                                      and self.tabs.currentIndex() in (0, 1, 2, self.layer_tab_index))

    def _context_tabs(self, *, title=False, subtitle=False) -> None:
        # Les boutons inactifs ne doivent pas prendre une ligne entière.
        for index in (0, 1, 4):
            self.tabs.tab_button(index).setVisible(self.tabs.isTabEnabled(index)
                                                   and (index == 4 or not (title or subtitle)))
        self.tabs.tab_button(self.layer_tab_index).setVisible(
            not (title or subtitle) and (not ui_mode().simple or self._layer_tab_revealed))
        label = "Animations" if title else ("Effets" if self.clip_id else "Aperçu")
        if self.tabs.tabText(2) != label:
            self.tabs.setTabText(2, label)
        self._sync_animation_bar()

    def _apply_ui_mode(self) -> None:
        simple = ui_mode().simple
        self._sync_animation_bar()
        self.tabs.set_tab_visible(self.layer_tab_index, (not simple) or self._layer_tab_revealed)
        if simple and not self._layer_tab_revealed and self.tabs.currentIndex() == self.layer_tab_index:
            self.tabs.setCurrentIndex(0)
        self.title_page.set_simple_mode(simple)

    def reveal_layer_tab(self) -> None:
        """L'outil Calque de la timeline : l'onglet apparaît même en mode Simple."""

        self._layer_tab_revealed = True
        self.tabs.set_tab_visible(self.layer_tab_index, True)
        self.tabs.setCurrentIndex(self.layer_tab_index)

    def set_title_selection(self, project: Project, title_id: str | None) -> None:
        self.project = project
        previous_title_id = self.title_page.title_id
        self.title_page.set_title(project, title_id)
        selected = None
        if title_id:
            index = project.timeline.title_clip_index(str(title_id))
            if index >= 0:
                selected = project.timeline.title_clips[index]
        self.tabs.setTabEnabled(3, True)
        if selected is not None:
            self.clip_id = None
            self.name_label.set_full_text(selected.text or "Titre sans texte")
            self.animation_bar.setEnabled(False)
            self.effects_stack.setCurrentWidget(self.title_effects_page)
            if previous_title_id != selected.id:
                self.tabs.setCurrentIndex(3)
        else:
            self.effects_stack.setCurrentWidget(self.effects_page if self.clip_id else self.empty_page)
        self._context_tabs(title=bool(selected))

    def set_subtitle_selection(self, project: Project, cue_id: str | None) -> None:
        self.project = project
        self.subtitle_page.set_subtitle(project, cue_id)
        selected = next(
            (cue for cue in project.subtitles if cue.id == str(cue_id)),
            None,
        ) if cue_id else None
        self.tabs.setTabEnabled(4, selected is not None)
        if selected is not None:
            self.clip_id = None
            self.name_label.set_full_text(selected.text or "Sous-titre sans texte")
            self.animation_bar.setEnabled(False)
            self.tabs.setCurrentIndex(4)
        self._context_tabs(title=bool(self.title_page.title_id), subtitle=bool(selected))

    def _build_title_effects_tab(self) -> QScrollArea:
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(6, 7, 6, 10)
        layout.setSpacing(8)
        hint = QLabel(
            "EFFETS DE TEXTE\nChoisissez une animation d’entrée, d’accent ou de sortie. "
            "Les réglages restent non destructifs et peuvent être retirés à tout moment."
        )
        hint.setWordWrap(True)
        hint.setObjectName("inspectorHint")
        layout.addWidget(hint)
        self.title_effects_editor = self.title_page.animation_editor
        layout.addWidget(self.title_effects_editor)
        self.title_effects_editor.show()
        layout.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(content)
        return scroll

    def focus_title_text(self) -> None:
        self.title_page.focus_text()

    def flush_title_edit(self) -> None:
        self.title_page.flush_pending()

    def cancel_title_edit(self, title_id: str | None = None) -> None:
        self.title_page.cancel_pending(title_id)

    def _build_effects_tab(self) -> QScrollArea:
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(5, 6, 5, 8)
        layout.setSpacing(8)

        # V0.10.7 : raccourci vers l'onglet Calque (souvent masqué par les
        # flèches de la barre d'onglets, l'inspecteur étant étroit).
        layer_link = QPushButton("⧉ Calque : fusion, image dans l’image, écran partagé →")
        layer_link.setToolTip("Ouvre l’onglet Calque")
        layer_link.clicked.connect(
            lambda: self.tabs.setCurrentIndex(getattr(self, "layer_tab_index", 0))
        )
        layout.addWidget(layer_link)
        # V0.10.0 : pile d'effets du clip et effets combinés.
        self.clip_effects_panel = ClipEffectsPanel(content)
        layout.addWidget(self.clip_effects_panel)
        layout.addStretch(1)
        return self._scroll_page(content)

    def _build_transitions_tab(self) -> QScrollArea:
        """V0.10.2 : les transitions ont leur propre onglet."""

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(5, 6, 5, 8)
        layout.setSpacing(8)

        hint = QLabel(
            "Cliquez sur la séparation entre deux clips : la coupe devient bleue. "
            "Un clic applique la transition, un glisser-déposer la pose sur la coupe. "
            "La bibliothèque compacte affiche une seule case par famille ; utilisez ⛶ "
            "pour ouvrir toute la fenêtre Transitions."
        )
        hint.setWordWrap(True)
        hint.setObjectName("inspectorHint")
        layout.addWidget(hint)

        duration_row = QHBoxLayout()
        duration_row.addWidget(QLabel("Durée par défaut"))
        self.transition_default_duration = QDoubleSpinBox()
        self.transition_default_duration.setRange(0.08, 10.0)
        self.transition_default_duration.setDecimals(2)
        self.transition_default_duration.setSingleStep(0.10)
        self.transition_default_duration.setSuffix(" s")
        self.transition_default_duration.setValue(0.80)
        self.transition_default_duration.setKeyboardTracking(False)
        duration_row.addWidget(self.transition_default_duration, 1)
        layout.addLayout(duration_row)

        category_label = QLabel("BIBLIOTHÈQUE")
        category_label.setObjectName("inspectorSectionTitle")
        layout.addWidget(category_label)
        self.transition_preset_buttons = {}
        self.transition_library = TransitionLibraryWidget(
            self._transition_default_duration_us, content
        )
        self.transition_library.applyRequested.connect(self.transitionApplyRequested.emit)
        self.transition_library.configureRequested.connect(
            self.transitionConfigureRequested.emit
        )
        self.transition_library.expandRequested.connect(self._open_transition_workspace)
        layout.addWidget(self.transition_library)

        selected = QFrame()
        selected.setObjectName("inspectorSection")
        selected_layout = QVBoxLayout(selected)
        selected_layout.setContentsMargins(9, 8, 9, 9)
        selected_layout.setSpacing(6)
        title = QLabel("TRANSITION SÉLECTIONNÉE")
        title.setObjectName("inspectorSectionTitle")
        selected_layout.addWidget(title)
        self.transition_selected_label = QLabel("Aucune transition sélectionnée")
        self.transition_selected_label.setWordWrap(True)
        self.transition_selected_label.setObjectName("inspectorHint")
        selected_layout.addWidget(self.transition_selected_label)
        row = QHBoxLayout()
        row.addWidget(QLabel("Durée"))
        self.transition_duration_input = QDoubleSpinBox()
        self.transition_duration_input.setRange(0.08, 10.0)
        self.transition_duration_input.setDecimals(2)
        self.transition_duration_input.setSingleStep(0.05)
        self.transition_duration_input.setSuffix(" s")
        self.transition_duration_input.setKeyboardTracking(False)
        self.transition_duration_input.setEnabled(False)
        self.transition_duration_input.editingFinished.connect(
            self._commit_transition_duration
        )
        row.addWidget(self.transition_duration_input, 1)
        selected_layout.addLayout(row)
        self.transition_remove_button = QPushButton("Retirer la transition")
        self.transition_remove_button.setEnabled(False)
        self.transition_remove_button.clicked.connect(self._remove_selected_transition)
        selected_layout.addWidget(self.transition_remove_button)
        self.transition_edit_button = QPushButton("Modifier les propriétés…")
        self.transition_edit_button.setEnabled(False)
        self.transition_edit_button.clicked.connect(self._edit_selected_transition)
        selected_layout.addWidget(self.transition_edit_button)
        self.transition_reset_button = QPushButton("Réinitialiser les réglages")
        self.transition_reset_button.setEnabled(False)
        self.transition_reset_button.clicked.connect(self._reset_selected_transition)
        selected_layout.addWidget(self.transition_reset_button)
        layout.addWidget(selected)

        layout.addStretch(1)
        return self._scroll_page(content)

    @staticmethod
    def _scroll_page(content: QWidget) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setObjectName("inspectorScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(content)
        return scroll

    def _transition_default_duration_us(self) -> int:
        return round(float(self.transition_default_duration.value()) * 1_000_000)

    def set_transition_selection(self, project: Project, transition_id: str | None) -> None:
        self.project = project
        self.transition_id = str(transition_id) if transition_id else None
        transition = None
        if self.transition_id:
            index = project.timeline.transition_index(self.transition_id)
            if index >= 0:
                transition = project.timeline.transitions[index]
        self._updating_transition_controls = True
        try:
            if transition is None:
                self.transition_id = None
                self.transition_selected_label.setText("Aucune transition sélectionnée")
                self.transition_duration_input.setEnabled(False)
                self.transition_remove_button.setEnabled(False)
                self.transition_edit_button.setEnabled(False)
                self.transition_reset_button.setEnabled(False)
                return
            alignment = TRANSITION_ALIGNMENT_LABELS.get(
                transition.alignment, transition.alignment
            )
            easing = TRANSITION_EASING_LABELS.get(transition.easing, transition.easing)
            name = transition_label(transition.kind)
            if transition.kind in {
                "slide", "push", "whip_pan", "zoom_in_out", "motion_pop",
                "unfold", "spiral", *LEGACY_SLIDE_DIRECTIONS,
            }:
                direction = movement_direction(
                    transition.kind, transition.recipe_parameters
                )
                name += f" — {TRANSITION_DIRECTION_LABELS.get(direction, direction)}"
            self.transition_selected_label.setText(
                f"{name} · {alignment} · Courbe {easing.lower()}"
            )
            self.transition_duration_input.setEnabled(
                transition_duration_is_editable(transition.kind)
            )
            self.transition_duration_input.setValue(transition.duration_us / 1_000_000)
            self.transition_remove_button.setEnabled(True)
            self.transition_edit_button.setEnabled(True)
            self.transition_reset_button.setEnabled(True)
        finally:
            self._updating_transition_controls = False
        if self._transition_workspace is not None:
            self._transition_workspace.set_transition_selection(project, self.transition_id)

    def _open_transition_workspace(self) -> None:
        if self._transition_workspace is not None:
            self._transition_workspace.raise_()
            self._transition_workspace.activateWindow()
            return
        dialog = TransitionWorkspaceDialog(
            float(self.transition_default_duration.value()),
            self,
        )
        dialog.applyRequested.connect(self.transitionApplyRequested.emit)
        dialog.configureRequested.connect(self.transitionConfigureRequested.emit)
        dialog.editRequested.connect(self.transitionEditRequested.emit)
        dialog.durationChangeRequested.connect(self.transitionDurationChangeRequested.emit)
        dialog.removeRequested.connect(self.transitionRemoveRequested.emit)
        dialog.resetRequested.connect(self.transitionResetRequested.emit)
        dialog.defaultDurationChanged.connect(self.transition_default_duration.setValue)
        if self.project is not None:
            dialog.set_transition_selection(self.project, self.transition_id)
        self._transition_workspace = dialog
        dialog.exec()
        self.transition_default_duration.setValue(dialog.default_duration.value())
        self._transition_workspace = None

    def _commit_transition_duration(self) -> None:
        if self._updating_transition_controls or not self.transition_id:
            return
        self.transitionDurationChangeRequested.emit(
            self.transition_id,
            round(float(self.transition_duration_input.value()) * 1_000_000),
        )

    def _remove_selected_transition(self) -> None:
        if self.transition_id:
            self.transitionRemoveRequested.emit(self.transition_id)

    def _edit_selected_transition(self) -> None:
        if self.transition_id:
            self.transitionEditRequested.emit(self.transition_id)

    def _reset_selected_transition(self) -> None:
        if self.transition_id:
            self.transitionResetRequested.emit(self.transition_id)

    def _build_animation_bar(self) -> QWidget:
        self.keyframe_status = QLabel("Aucun point d’animation")
        self.keyframe_status.setObjectName("animationStatus")
        self.keyframe_status.setWordWrap(True)

        self.keyframe_add_button = QPushButton("◇")
        self.keyframe_add_button.setFixedWidth(30)
        self.keyframe_add_button.setAccessibleName("Ajouter une keyframe globale")
        self.keyframe_add_button.setProperty("accent", True)
        self.keyframe_add_button.setToolTip(
            "Créer un point qui mémorise toutes les propriétés du clip"
        )
        self.keyframe_previous_button = QPushButton("◀")
        self.keyframe_previous_button.setFixedWidth(26)
        self.keyframe_previous_button.setToolTip("Point précédent")
        self.keyframe_next_button = QPushButton("▶")
        self.keyframe_next_button.setFixedWidth(26)
        self.keyframe_next_button.setToolTip("Point suivant")
        self.keyframe_delete_button = QPushButton("−")
        self.keyframe_delete_button.setFixedWidth(26)
        self.keyframe_delete_button.setAccessibleName("Supprimer la keyframe")
        self.keyframe_delete_button.setToolTip("Supprimer le point actuel")

        navigation = QHBoxLayout()
        navigation.setSpacing(3)
        navigation.addWidget(self.keyframe_previous_button)
        navigation.addWidget(self.keyframe_add_button)
        navigation.addWidget(self.keyframe_next_button)
        navigation.addWidget(self.keyframe_delete_button)

        self.keyframe_interpolation = QComboBox()
        from cuvio.core.keyframes import INTERPOLATION_CHOICES

        for label, value in INTERPOLATION_CHOICES:  # V0.9.2 : courbes
            self.keyframe_interpolation.addItem(label, value)
        self.keyframe_interpolation.setToolTip(
            "Façon d’aller de ce point au suivant : douce, linéaire, fixe, "
            "accélération, ralentissement…"
        )
        navigation.addWidget(self.keyframe_interpolation, 1)

        self.keyframe_clear_button = QPushButton("↺")
        self.keyframe_clear_button.setFixedWidth(26)
        self.keyframe_clear_button.setAccessibleName("Effacer toute l’animation")
        navigation.addWidget(self.keyframe_clear_button)
        self.keyframe_clear_button.setToolTip(
            "Supprimer tous les points en conservant l’état affiché"
        )

        self.keyframe_add_button.clicked.connect(self._add_keyframe)
        self.keyframe_previous_button.clicked.connect(
            lambda: self._seek_keyframe(-1)
        )
        self.keyframe_next_button.clicked.connect(lambda: self._seek_keyframe(1))
        self.keyframe_delete_button.clicked.connect(self._delete_keyframe)
        self.keyframe_clear_button.clicked.connect(self._clear_keyframes)
        self.keyframe_interpolation.currentIndexChanged.connect(
            self._change_keyframe_interpolation
        )

        container = QWidget()
        container.setObjectName("animationBar")
        content = QVBoxLayout(container)
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(5)
        content.addWidget(self.keyframe_status)
        content.addLayout(navigation)
        return container

    def _build_video_tab(self) -> QWidget:
        content_widget = QWidget()
        self.resolution_value = QLabel("—")
        self.fps_value = QLabel("—")
        self.duration_value = QLabel("—")
        self.source_range_value = QLabel("—")
        metadata = QGridLayout()
        metadata.setColumnStretch(1, 1)
        self._add_metadata_row(metadata, 0, "Résolution", self.resolution_value)
        self._add_metadata_row(metadata, 1, "Images/s", self.fps_value)
        self._add_metadata_row(metadata, 2, "Durée", self.duration_value)
        self._add_metadata_row(metadata, 3, "Plage source", self.source_range_value)

        self.source_range_value.setWordWrap(True)
        section = self._collapsible_section("INFORMATIONS DU MÉDIA", metadata, expanded=False)
        self.speed_input = self._transform_spin(25, 400, " %", 5)
        self.speed_input.setDecimals(0)
        self.speed_input.setValue(100)
        self.speed_input.setToolTip("Vitesse du clip de 25 % à 400 %")
        self.preserve_pitch_button = QPushButton("Conserver la tonalité")
        self.preserve_pitch_button.setCheckable(True)
        self.preserve_pitch_button.setChecked(True)
        speed_buttons = QHBoxLayout()
        speed_buttons.setSpacing(4)
        self.speed_preset_buttons: list[QPushButton] = []
        for value in (25, 50, 100, 200, 400):
            button = QPushButton(f"{value} %")
            button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            button.clicked.connect(lambda _checked=False, v=value: self._set_speed_preset(v))
            self.speed_preset_buttons.append(button)
            speed_buttons.addWidget(button)
        speed_grid = QGridLayout()
        speed_grid.setColumnStretch(1, 1)
        speed_grid.addWidget(QLabel("Vitesse"), 0, 0)
        speed_grid.addWidget(self.speed_input, 0, 1)
        speed_content = QVBoxLayout()
        speed_content.setSpacing(7)
        speed_content.addLayout(speed_grid)
        speed_content.addLayout(speed_buttons)
        speed_content.addWidget(self.preserve_pitch_button)
        # V0.10.10 : rampes de vitesse et lecture à l'envers.
        ramp_title = QLabel("Rampes (à la tête de lecture)")
        ramp_title.setObjectName("inspectorHint")
        speed_content.addWidget(ramp_title)
        ramp_row = QGridLayout()
        ramp_row.setSpacing(4)
        for column, (kind, label, tip) in enumerate((
            ("ralenti_dramatique", "Ralenti dramatique",
             "Ralentit jusqu’à 25 % autour de la tête de lecture, puis repart"),
            ("acceleration", "Accélère ↗", "Accélère jusqu’à 400 % de la tête à la fin du clip"),
            ("deceleration", "Ralentit ↘", "Ralentit jusqu’à 25 % de la tête à la fin du clip"),
        )):
            button = QPushButton(label)
            button.setToolTip(tip)
            button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            button.clicked.connect(
                lambda _=False, k=kind: self.clip_id and self.speedRampRequested.emit(self.clip_id, k)
            )
            ramp_row.addWidget(button, 0 if column == 0 else 1, 0 if column < 2 else 1,
                               1, 2 if column == 0 else 1)
        speed_content.addLayout(ramp_row)
        reverse_row = QHBoxLayout()
        reverse_row.setSpacing(4)
        self.reverse_button = QPushButton("⟲ Inverser")
        self.reverse_button.setToolTip(
            "Lit le clip à l’envers (préparé en arrière-plan). Recliquer le remet à l’endroit."
        )
        self.reverse_button.clicked.connect(
            lambda: self.clip_id and self.reverseRequested.emit(self.clip_id)
        )
        self.rewind_button = QPushButton("⏪ Rembobinage")
        self.rewind_button.setToolTip(
            "À la tête de lecture : les 2 dernières secondes repassent à l’envers en "
            "accéléré (effet VHS + son), puis la vidéo reprend"
        )
        self.rewind_button.clicked.connect(
            lambda: self.clip_id and self.rewindRequested.emit(self.clip_id)
        )
        for button in (self.reverse_button, self.rewind_button):
            button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        reverse_row.addWidget(self.reverse_button)
        reverse_row.addWidget(self.rewind_button)
        speed_content.addLayout(reverse_row)
        speed_section = self._collapsible_section("VITESSE", speed_content, expanded=True)
        self.speed_input.editingFinished.connect(self._commit_speed)
        self.preserve_pitch_button.toggled.connect(lambda _v: self._commit_speed())

        self.position_x_input = self._transform_spin(-10_000, 10_000, " px", 1)
        self.position_y_input = self._transform_spin(-10_000, 10_000, " px", 1)
        self.scale_input = self._transform_spin(1, 400, " %", 1)
        self.rotation_input = self._transform_spin(-180, 180, "°", 0.5)
        self.opacity_input = self._transform_spin(0, 100, " %", 1)
        transform_grid = QGridLayout()
        transform_grid.setColumnStretch(1, 1)
        transform_grid.setHorizontalSpacing(12)
        transform_grid.setVerticalSpacing(8)
        controls = (
            ("Position X", self.position_x_input),
            ("Position Y", self.position_y_input),
            ("Échelle", self.scale_input),
            ("Rotation", self.rotation_input),
            ("Opacité", self.opacity_input),
        )
        self._control_properties = {
            self.position_x_input: "position_x",
            self.position_y_input: "position_y",
            self.scale_input: "scale_percent",
            self.rotation_input: "rotation_degrees",
            self.opacity_input: "opacity_percent",
        }
        for row, (label, control) in enumerate(controls):
            transform_grid.addWidget(QLabel(label), row, 0)
            transform_grid.addWidget(control, row, 1)
            control.valueChanged.connect(self._preview_transform)
            control.editingFinished.connect(self._commit_transform)
        self.transform_reset_button = QPushButton("Réinitialiser")
        self.transform_reset_button.setToolTip(
            "Réinitialiser position, échelle, rotation et opacité"
        )
        self.transform_reset_button.clicked.connect(self._reset_transform)
        transform_content = QVBoxLayout()
        transform_content.setContentsMargins(4, 4, 4, 4)
        transform_content.setSpacing(9)
        transform_content.addLayout(transform_grid)
        transform_actions = QHBoxLayout()
        transform_actions.setSpacing(6)
        self.fit_button = QPushButton("Adapter")
        self.fit_button.setToolTip("Afficher tout le média dans le cadre")
        self.fill_button = QPushButton("Remplir")
        self.fill_button.setToolTip("Remplir le cadre sans bandes vides")
        self.properties_copy_button = QPushButton("Copier")
        self.properties_copy_button.setToolTip(
            "Copier les propriétés et l’animation du clip"
        )
        self.properties_paste_button = QPushButton("Coller")
        self.properties_paste_button.setToolTip(
            "Coller les propriétés et l’animation sur ce clip"
        )
        self.properties_copy_button.clicked.connect(self._copy_properties)
        self.properties_paste_button.clicked.connect(self._paste_properties)
        self.fit_button.clicked.connect(lambda: self._request_fit(False))
        self.fill_button.clicked.connect(lambda: self._request_fit(True))
        transform_actions.addWidget(self.fit_button)
        transform_actions.addWidget(self.fill_button)
        transform_content.addLayout(transform_actions)
        transform_content.addWidget(self.transform_reset_button)
        clipboard_actions = QHBoxLayout()
        clipboard_actions.setSpacing(6)
        clipboard_actions.addWidget(self.properties_copy_button)
        clipboard_actions.addWidget(self.properties_paste_button)
        transform_content.addLayout(clipboard_actions)
        transform_section = QWidget()
        transform_section.setLayout(transform_content)

        self.color_enabled_button = QPushButton("Correction active")
        self.color_enabled_button.setObjectName("colorEnabledButton")
        self.color_enabled_button.setCheckable(True)
        self.color_enabled_button.setChecked(True)
        self.color_enabled_button.setToolTip(
            "Afficher ou masquer temporairement la correction sans perdre les réglages"
        )
        self.color_auto_button = QPushButton("✨ Automatique (80 %)")
        self.color_auto_button.setProperty("accent", True)
        self.color_auto_button.setToolTip(
            "Analyse cinq images du clip et règle lumière, contraste, balance des "
            "blancs et saturation : noirs profonds, blancs nets, gris neutres. "
            "Tous les réglages restent modifiables."
        )
        self.color_auto_intensity_input = self._color_spin(
            0.0,
            100.0,
            " %",
            5.0,
        )
        self.color_auto_intensity_input.setDecimals(0)
        # V0.13.3 : 80 % (la correction est maintenant calculée pour de vrai).
        self.color_auto_intensity_input.setValue(80.0)
        self.color_auto_intensity_input.setToolTip(
            "0 % conserve l’image originale ; 100 % applique toute la "
            "correction calculée."
        )
        auto_intensity_row = QHBoxLayout()
        auto_intensity_row.setSpacing(8)
        auto_intensity_row.addWidget(QLabel("Intensité auto"))
        auto_intensity_row.addWidget(self.color_auto_intensity_input, 1)

        self.lut_status = QLabel("Aucune LUT appliquée")
        self.lut_status.setObjectName("inspectorHint")
        self.lut_status.setWordWrap(True)
        self.lut_combo = QComboBox()
        self.lut_combo.addItem("Aucune LUT", "")
        self.lut_combo.setMinimumWidth(0)
        self.lut_combo.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.lut_combo.setToolTip("Choisir une LUT 3D déjà importée dans Cuvio")
        self.lut_gallery_button = QPushButton("▦ Galerie visuelle des LUTs")
        self.lut_gallery_button.setObjectName("lutGalleryButton")
        self.lut_gallery_button.setToolTip(
            "Voir les LUT importées sous forme de vignettes sur l’image du clip"
        )
        self.lut_gallery_button.setMinimumWidth(0)
        self.lut_gallery_button.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.lut_import_button = QPushButton("Importer / remplacer une .cube")
        self.lut_import_button.setProperty("accent", True)
        self.lut_import_button.setMinimumWidth(0)
        self.lut_import_button.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.lut_relink_button = QPushButton("Retrouver la LUT manquante")
        self.lut_relink_button.setMinimumWidth(0)
        self.lut_relink_button.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        # La relocalisation n'est utile que si une LUT du projet a disparu.
        # La masquer le reste du temps libère de la largeur dans l'inspecteur.
        self.lut_relink_button.setVisible(False)
        self.lut_clear_button = QPushButton("Retirer")
        self.lut_intensity_input = self._color_spin(0.0, 100.0, " %", 5.0)
        self.lut_intensity_input.setDecimals(0)
        self.lut_intensity_input.setValue(100.0)
        self.lut_intensity_input.setToolTip(
            "Mélange entre l’image originale et le rendu complet de la LUT"
        )
        lut_intensity_row = QHBoxLayout()
        lut_intensity_row.setSpacing(8)
        lut_intensity_row.addWidget(QLabel("Intensité"))
        lut_intensity_row.addWidget(self.lut_intensity_input, 1)
        self.lut_enabled_button = QPushButton("LUT active")
        self.lut_enabled_button.setCheckable(True)
        self.lut_enabled_button.setChecked(True)
        lut_bottom_actions = QHBoxLayout()
        lut_bottom_actions.setSpacing(6)
        lut_bottom_actions.addWidget(self.lut_enabled_button, 1)
        lut_bottom_actions.addWidget(self.lut_clear_button)
        lut_content = QVBoxLayout()
        # _collapsible_section ajoute déjà ses propres marges. Les anciennes
        # marges du layout LUT réduisaient inutilement la largeur disponible
        # et donnaient l'impression que la carte débordait du panneau.
        lut_content.setContentsMargins(0, 0, 0, 0)
        lut_content.setSpacing(7)
        lut_content.addWidget(self.lut_status)
        lut_content.addWidget(self.lut_combo)
        lut_content.addWidget(self.lut_gallery_button)
        lut_content.addWidget(self.lut_import_button)
        lut_content.addWidget(self.lut_relink_button)
        lut_content.addLayout(lut_intensity_row)
        lut_content.addLayout(lut_bottom_actions)
        lut_section = self._collapsible_section("LUT", lut_content, expanded=True)

        self.exposure_input = self._color_spin(-3.0, 3.0, " EV", 0.1)
        self.contrast_input = self._color_spin(-100.0, 100.0, " %", 1.0)
        self.highlights_input = self._color_spin(-100.0, 100.0, " %", 1.0)
        self.shadows_input = self._color_spin(-100.0, 100.0, " %", 1.0)
        self.whites_input = self._color_spin(-100.0, 100.0, " %", 1.0)
        self.blacks_input = self._color_spin(-100.0, 100.0, " %", 1.0)
        self.saturation_input = self._color_spin(0.0, 200.0, " %", 1.0)
        self.vibrance_input = self._color_spin(-100.0, 100.0, " %", 1.0)
        self.temperature_input = self._color_spin(-100.0, 100.0, "", 1.0)
        self.tint_input = self._color_spin(-100.0, 100.0, "", 1.0)
        self.fade_input = self._color_spin(0.0, 100.0, " %", 1.0)
        self._color_controls = {
            "exposure_ev": self.exposure_input,
            "contrast_percent": self.contrast_input,
            "highlights_percent": self.highlights_input,
            "shadows_percent": self.shadows_input,
            "whites_percent": self.whites_input,
            "blacks_percent": self.blacks_input,
            "saturation_percent": self.saturation_input,
            "vibrance_percent": self.vibrance_input,
            "temperature_percent": self.temperature_input,
            "tint_percent": self.tint_input,
            "fade_percent": self.fade_input,
        }
        # V0.14.2 : trois réglages essentiels visibles ; le reste (balance des
        # blancs, tons, vibrance, décoloration) derrière « Avancé ▸ » en mode Simple.
        essential_rows = (
            ("Exposition", "exposure_ev", self.exposure_input),
            ("Contraste", "contrast_percent", self.contrast_input),
            ("Saturation", "saturation_percent", self.saturation_input),
        )
        advanced_rows = (
            ("BALANCE DES BLANCS", None, None),
            ("Température", "temperature_percent", self.temperature_input),
            ("Teinte", "tint_percent", self.tint_input),
            ("LUMIÈRE", None, None),
            ("Tons clairs", "highlights_percent", self.highlights_input),
            ("Tons foncés", "shadows_percent", self.shadows_input),
            ("Blancs", "whites_percent", self.whites_input),
            ("Noirs", "blacks_percent", self.blacks_input),
            ("COULEUR ET STYLE", None, None),
            ("Vibrance", "vibrance_percent", self.vibrance_input),
            ("Décoloration", "fade_percent", self.fade_input),
        )
        color_grid = self._color_grid(essential_rows)
        color_advanced_grid = self._color_grid(advanced_rows)

        self.color_reset_button = QPushButton("Tout réinitialiser")
        self.color_copy_button = QPushButton("Copier")
        self.color_paste_button = QPushButton("Coller")
        color_clipboard = QHBoxLayout()
        color_clipboard.setSpacing(6)
        color_clipboard.addWidget(self.color_copy_button)
        color_clipboard.addWidget(self.color_paste_button)
        color_content = QVBoxLayout()
        color_content.setSpacing(8)
        color_content.addWidget(self.color_auto_button)
        color_content.addLayout(auto_intensity_row)
        color_content.addLayout(color_grid)
        color_content.addWidget(self.color_reset_button)
        self.color_advanced = AdvancedGroup("Avancé")
        self.color_advanced.add_layout(color_advanced_grid)
        self.color_advanced.add(self.color_enabled_button)
        self.color_advanced.add(lut_section)
        self.color_advanced.add_layout(color_clipboard)
        self.lut_section = lut_section
        color_content.addWidget(self.color_advanced)
        color_widget = QWidget()
        color_content.setContentsMargins(6, 6, 6, 6)
        color_content.addStretch(1)
        color_widget.setLayout(color_content)
        self.color_page = QScrollArea()
        self.color_page.setObjectName("inspectorScroll")
        self.color_page.setWidgetResizable(True)
        self.color_page.setFrameShape(QFrame.Shape.NoFrame)
        self.color_page.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.color_page.setWidget(color_widget)
        self.color_enabled_button.toggled.connect(self._change_color_enabled)
        self.color_auto_button.clicked.connect(self._request_auto_color)
        self.color_auto_intensity_input.valueChanged.connect(
            self._update_auto_color_button
        )
        self.color_reset_button.clicked.connect(lambda: self._reset_color(""))
        self.color_copy_button.clicked.connect(self._copy_color)
        self.color_paste_button.clicked.connect(self._paste_color)
        self.lut_combo.currentIndexChanged.connect(self._change_lut_selection)
        self.lut_gallery_button.clicked.connect(self._request_lut_gallery)
        self.lut_import_button.clicked.connect(self._request_lut_import)
        self.lut_relink_button.clicked.connect(self._request_lut_relink)
        self.lut_clear_button.clicked.connect(self._clear_lut)
        self.lut_enabled_button.toggled.connect(self._change_lut_enabled)
        self.lut_intensity_input.valueChanged.connect(
            self._preview_lut_intensity
        )
        self.lut_intensity_input.editingFinished.connect(
            self._commit_lut_intensity
        )

        self.crop_mode_button = QPushButton("Recadrer dans le lecteur")
        self.crop_mode_button.setCheckable(True)
        self.crop_mode_button.setProperty("accent", True)
        self.crop_ratio_combo = QComboBox()
        self.crop_ratio_combo.addItem("Libre", "free")
        self.crop_ratio_combo.addItem("16:9", "16:9")
        self.crop_ratio_combo.addItem("9:16", "9:16")
        self.crop_ratio_combo.addItem("1:1", "1:1")
        self.crop_ratio_combo.addItem("4:5", "4:5")
        self.crop_left_input = self._crop_spin()
        self.crop_right_input = self._crop_spin()
        self.crop_top_input = self._crop_spin()
        self.crop_bottom_input = self._crop_spin()
        crop_grid = QGridLayout()
        crop_grid.setColumnStretch(1, 1)
        crop_grid.setHorizontalSpacing(8)
        crop_grid.setVerticalSpacing(7)
        crop_grid.addWidget(QLabel("Ratio"), 0, 0)
        crop_grid.addWidget(self.crop_ratio_combo, 0, 1)
        crop_grid.addWidget(QLabel("Gauche"), 1, 0)
        crop_grid.addWidget(self.crop_left_input, 1, 1)
        crop_grid.addWidget(QLabel("Droite"), 2, 0)
        crop_grid.addWidget(self.crop_right_input, 2, 1)
        crop_grid.addWidget(QLabel("Haut"), 3, 0)
        crop_grid.addWidget(self.crop_top_input, 3, 1)
        crop_grid.addWidget(QLabel("Bas"), 4, 0)
        crop_grid.addWidget(self.crop_bottom_input, 4, 1)
        self.flip_horizontal_button = QPushButton("↔ Horizontal")
        self.flip_horizontal_button.setCheckable(True)
        self.flip_vertical_button = QPushButton("↕ Vertical")
        self.flip_vertical_button.setCheckable(True)
        self.crop_reset_button = QPushButton("Réinitialiser le recadrage")
        crop_content = QVBoxLayout()
        crop_content.setSpacing(8)
        crop_content.addWidget(self.crop_mode_button)
        crop_content.addLayout(crop_grid)
        crop_content.addWidget(self.flip_horizontal_button)
        crop_content.addWidget(self.flip_vertical_button)
        crop_content.addWidget(self.crop_reset_button)
        crop_section = self._collapsible_section("RECADRAGE", crop_content, expanded=False)

        for control in (
            self.crop_left_input,
            self.crop_right_input,
            self.crop_top_input,
            self.crop_bottom_input,
        ):
            control.valueChanged.connect(self._preview_crop)
            control.editingFinished.connect(self._commit_crop)
        self.crop_ratio_combo.currentIndexChanged.connect(
            self._change_crop_ratio
        )
        self.crop_mode_button.toggled.connect(self._change_crop_mode)
        self.flip_horizontal_button.toggled.connect(self._change_flips)
        self.flip_vertical_button.toggled.connect(self._change_flips)
        self.crop_reset_button.clicked.connect(self._reset_crop)

        self.video_fade_in_input = self._fade_spin()
        self.video_fade_out_input = self._fade_spin()
        video_fade_grid = QGridLayout()
        video_fade_grid.setColumnStretch(1, 1)
        video_fade_grid.setHorizontalSpacing(12)
        video_fade_grid.setVerticalSpacing(8)
        video_fade_grid.addWidget(QLabel("Entrée"), 0, 0)
        video_fade_grid.addWidget(self.video_fade_in_input, 0, 1)
        video_fade_grid.addWidget(QLabel("Sortie"), 1, 0)
        video_fade_grid.addWidget(self.video_fade_out_input, 1, 1)
        self.video_fade_reset_button = QPushButton("Supprimer les fondus vidéo")
        video_fade_content = QVBoxLayout()
        video_fade_content.addLayout(video_fade_grid)
        video_fade_content.addWidget(self.video_fade_reset_button)
        video_fade_section = self._collapsible_section("FONDUS VIDÉO", video_fade_content, expanded=False)

        layout = QVBoxLayout(content_widget)
        self.properties_content_layout = layout
        layout.setContentsMargins(0, 6, 0, 0)
        layout.setSpacing(8)
        # V0.14.2 : l'essentiel d'abord (taille et position, puis AUDIO inséré en
        # position 1) ; vitesse, recadrage, fondus, informations et copier / coller
        # derrière « Avancé ▸ » en mode Simple.
        layout.addWidget(transform_section)
        self.properties_advanced = AdvancedGroup("Avancé")
        transform_content.removeItem(clipboard_actions)
        self.properties_advanced.add_layout(clipboard_actions)
        for widget in (speed_section, crop_section, video_fade_section, section):
            self.properties_advanced.add(widget)
        self.speed_section = speed_section
        self.crop_section = crop_section
        self.video_fade_section = video_fade_section
        self.media_info_section = section
        layout.addWidget(self.properties_advanced)
        layout.addStretch(1)

        self.video_fade_in_input.editingFinished.connect(
            self._change_video_fades
        )
        self.video_fade_out_input.editingFinished.connect(
            self._change_video_fades
        )
        self.video_fade_reset_button.clicked.connect(
            self._reset_video_fades
        )

        scroll = QScrollArea()
        scroll.setObjectName("inspectorScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        scroll.setWidget(content_widget)
        return scroll

    def _build_audio_tab(self) -> QWidget:
        content_widget = QWidget()
        self.audio_state = QLabel("Audio du média lié")
        self.audio_state.setObjectName("inspectorHint")

        level_label = QLabel("Niveau")
        self.volume_input = DbSpinBox()
        self.volume_input.setRange(MIN_VOLUME_DB, MAX_VOLUME_DB)
        self.volume_input.setDecimals(1)
        self.volume_input.setSingleStep(0.5)
        self.volume_input.setSuffix(" dB")
        self.volume_input.setSpecialValueText("−∞ dB")
        self.volume_input.setValue(0.0)
        self.volume_input.setKeyboardTracking(True)
        self.volume_input.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.volume_input.setToolTip("Niveau du clip, de −∞ à +6 dB.")

        level_row = QHBoxLayout()
        level_row.addWidget(level_label)
        level_row.addStretch(1)
        level_row.addWidget(self.volume_input)

        self.mute_button = QPushButton("Muet")
        self.mute_button.setCheckable(True)
        self.reset_button = QPushButton("Réinitialiser")
        button_row = QHBoxLayout()
        button_row.addWidget(self.mute_button)
        button_row.addWidget(self.reset_button)

        content = QVBoxLayout()
        content.addWidget(self.audio_state)
        content.addSpacing(8)
        content.addLayout(level_row)
        content.addLayout(button_row)
        section = self._section("VOLUME DU CLIP", content)

        self.audio_fade_in_input = self._fade_spin()
        self.audio_fade_out_input = self._fade_spin()
        audio_fade_grid = QGridLayout()
        audio_fade_grid.setColumnStretch(1, 1)
        audio_fade_grid.setHorizontalSpacing(12)
        audio_fade_grid.setVerticalSpacing(8)
        audio_fade_grid.addWidget(QLabel("Entrée"), 0, 0)
        audio_fade_grid.addWidget(self.audio_fade_in_input, 0, 1)
        audio_fade_grid.addWidget(QLabel("Sortie"), 1, 0)
        audio_fade_grid.addWidget(self.audio_fade_out_input, 1, 1)
        self.audio_fade_reset_button = QPushButton("Supprimer les fondus audio")
        audio_fade_content = QVBoxLayout()
        audio_fade_content.addLayout(audio_fade_grid)
        audio_fade_content.addWidget(self.audio_fade_reset_button)
        audio_fade_section = self._section("FONDUS AUDIO", audio_fade_content)

        # V0.10.10 : son détaché et coupes J / L.
        jl_hint = QLabel(
            "Coupe J : on entend le plan avant de le voir. Coupe L : le son du plan "
            "continue sur le suivant. Le son est détaché sur une piste audio."
        )
        jl_hint.setObjectName("inspectorHint")
        jl_hint.setWordWrap(True)
        self.jl_duration_input = QDoubleSpinBox()
        self.jl_duration_input.setRange(0.2, 5.0)
        self.jl_duration_input.setSingleStep(0.25)
        self.jl_duration_input.setDecimals(2)
        self.jl_duration_input.setValue(1.0)
        self.jl_duration_input.setSuffix(" s")
        jl_buttons = QGridLayout()
        jl_buttons.setSpacing(4)
        self.j_cut_button = QPushButton("Coupe J ⟵")
        self.j_cut_button.setToolTip("Le son de ce clip commence avant son image (sur le clip d’avant)")
        self.l_cut_button = QPushButton("Coupe L ⟶")
        self.l_cut_button.setToolTip("Le son de ce clip continue sur le clip suivant")
        self.detach_audio_button = QPushButton("Détacher le son")
        self.detach_audio_button.setToolTip("Place le son du clip sur une piste audio, à part")
        self.j_cut_button.clicked.connect(lambda: self._request_jl("J"))
        self.l_cut_button.clicked.connect(lambda: self._request_jl("L"))
        self.detach_audio_button.clicked.connect(
            lambda: self.clip_id and self.detachAudioRequested.emit(self.clip_id)
        )
        for button in (self.j_cut_button, self.l_cut_button, self.detach_audio_button):
            button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        jl_buttons.addWidget(QLabel("Décalage"), 0, 0)
        jl_buttons.addWidget(self.jl_duration_input, 0, 1)
        jl_buttons.addWidget(self.j_cut_button, 1, 0)
        jl_buttons.addWidget(self.l_cut_button, 1, 1)
        jl_buttons.addWidget(self.detach_audio_button, 2, 0, 1, 2)
        jl_content = QVBoxLayout()
        jl_content.addWidget(jl_hint)
        jl_content.addLayout(jl_buttons)
        jl_section = self._section("COUPES J / L", jl_content)

        layout = QVBoxLayout(content_widget)
        layout.setContentsMargins(0, 12, 0, 0)
        layout.setSpacing(8)
        layout.addWidget(section)
        layout.addWidget(audio_fade_section)
        layout.addWidget(jl_section)
        layout.addStretch(1)

        self.volume_input.valueChanged.connect(self._preview_volume)
        self.volume_input.editingFinished.connect(self._commit_volume)
        self.mute_button.toggled.connect(self._change_mute)
        self.reset_button.clicked.connect(self._reset_audio)
        self.audio_fade_in_input.editingFinished.connect(
            self._change_audio_fades
        )
        self.audio_fade_out_input.editingFinished.connect(
            self._change_audio_fades
        )
        self.audio_fade_reset_button.clicked.connect(
            self._reset_audio_fades
        )

        scroll = QScrollArea()
        scroll.setObjectName("inspectorScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        scroll.setWidget(content_widget)
        return scroll

    def _request_jl(self, kind: str) -> None:
        if self.clip_id:
            self.jlCutRequested.emit(self.clip_id, kind, float(self.jl_duration_input.value()))

    def _set_speed_preset(self, value: float) -> None:
        self.speed_input.setValue(value)
        self._commit_speed()

    def _commit_speed(self) -> None:
        if not self.clip_id:
            return
        self.speedChangeRequested.emit(
            self.clip_id, float(self.speed_input.value()), self.preserve_pitch_button.isChecked()
        )

    def set_selection(self, project: Project, clip_ids: list[str]) -> None:
        if self._pending_volume is not None:
            self._commit_volume()
        if self._pending_transform is not None:
            self._commit_transform()
        if self._pending_crop is not None:
            self._commit_crop()
        if self._pending_color is not None:
            self._commit_color()
        if self._pending_lut is not None:
            self._commit_lut_intensity()
        self.project = project
        next_clip_id = clip_ids[0] if len(clip_ids) == 1 else None
        if next_clip_id != self.clip_id:
            for page in (self.tabs.widget(0), self.color_page, self.effects_page):
                page.verticalScrollBar().setValue(0)
                page.horizontalScrollBar().setValue(0)
            self._selected_keyframe_time_us = None
            self.crop_mode_button.blockSignals(True)
            self.crop_mode_button.setChecked(False)
            self.crop_mode_button.setText("Recadrer dans le lecteur")
            self.crop_mode_button.blockSignals(False)
        self.clip_id = next_clip_id
        selected = self._selected_clip()
        self.clip_effects_panel.set_clip(
            selected[0] if selected is not None else None,
            getattr(self, "_playhead_position_us", 0),
        )
        first = None
        if selected is None and clip_ids:
            first = next((c for c in project.timeline.clips if c.id == clip_ids[0]), None)
        self.layer_panel.set_clip(
            selected[0] if selected is not None else first, len(clip_ids)
        )
        if selected is None:
            self.name_label.set_full_text("Aucun clip")
            self.setEnabled(True)
            self.animation_bar.setEnabled(False)
            self.tabs.setTabEnabled(0, False)
            self.tabs.setTabEnabled(1, False)
            self.tabs.setTabEnabled(2, True)
            self.effects_stack.setCurrentWidget(self.empty_page)
            self._context_tabs()
            return

        clip, media = selected
        self.effects_stack.setCurrentWidget(self.effects_page)
        self.setEnabled(True)
        self.animation_bar.setEnabled(True)
        self.tabs.setTabEnabled(0, True)
        self.tabs.setTabEnabled(1, media.has_video)
        self.tabs.setTabEnabled(2, True)
        self._context_tabs()
        self.color_auto_intensity_input.setEnabled(media.has_video)
        if not media.has_video:
            self.audio_section.findChild(QPushButton, "collapsibleHeader").setChecked(True)
        self.name_label.set_full_text(media.filename)
        self.resolution_value.setText(f"{media.width} × {media.height}")
        fps = f"{media.fps:.2f}".rstrip("0").rstrip(".")
        self.fps_value.setText(f"{fps} i/s")
        self.duration_value.setText(
            format_time(clip.duration_us, show_milliseconds=True)
        )
        source_in = format_time(clip.source_in_us, show_milliseconds=True)
        source_out = format_time(clip.source_out_us, show_milliseconds=True)
        if clip.is_freeze_frame:
            freeze_source = format_time(clip.freeze_source_us, show_milliseconds=True)
            self.source_range_value.setText(f"Arrêt sur image • {freeze_source}")
        else:
            self.source_range_value.setText(f"{source_in} → {source_out}")
        self.speed_input.blockSignals(True)
        self.preserve_pitch_button.blockSignals(True)
        self.speed_input.setValue(clip.speed_percent)
        self.preserve_pitch_button.setChecked(clip.preserve_pitch)
        speed_enabled = not clip.is_freeze_frame and not media.is_image
        self.speed_input.setEnabled(speed_enabled)
        self.preserve_pitch_button.setEnabled(speed_enabled)
        for button in self.speed_preset_buttons:
            button.setEnabled(speed_enabled)
        self.speed_input.blockSignals(False)
        self.preserve_pitch_button.blockSignals(False)

        video_controls = (
            self.position_x_input,
            self.position_y_input,
            self.scale_input,
            self.rotation_input,
            self.opacity_input,
            self.transform_reset_button,
        )
        for control in video_controls:
            control.setEnabled(media.has_video)
        for control in (
            self.fit_button,
            self.fill_button,
            self.properties_copy_button,
            self.properties_paste_button,
            self.crop_mode_button,
            self.crop_ratio_combo,
            self.crop_left_input,
            self.crop_right_input,
            self.crop_top_input,
            self.crop_bottom_input,
            self.flip_horizontal_button,
            self.flip_vertical_button,
            self.crop_reset_button,
            self.color_enabled_button,
            self.color_auto_button,
            self.color_reset_button,
            self.color_copy_button,
            self.color_paste_button,
            self.lut_combo,
            self.lut_gallery_button,
            self.lut_import_button,
            self.lut_relink_button,
            self.lut_clear_button,
            self.lut_enabled_button,
            self.lut_intensity_input,
            *self._color_controls.values(),
        ):
            control.setEnabled(media.has_video)
        for control in video_controls[:-1]:
            control.blockSignals(True)
        position_x, position_y, scale = clip.transform_at(
            self._playhead_position_us
        )
        self.position_x_input.setValue(position_x)
        self.position_y_input.setValue(position_y)
        self.scale_input.setValue(scale)
        self.rotation_input.setValue(
            clip.property_value_at("rotation_degrees", self._playhead_position_us)
        )
        self.opacity_input.setValue(
            clip.property_value_at("opacity_percent", self._playhead_position_us)
        )
        for control in video_controls[:-1]:
            control.blockSignals(False)
        crop_controls = (
            self.crop_left_input,
            self.crop_right_input,
            self.crop_top_input,
            self.crop_bottom_input,
            self.crop_ratio_combo,
            self.flip_horizontal_button,
            self.flip_vertical_button,
        )
        for control in crop_controls:
            control.blockSignals(True)
        self.crop_left_input.setValue(clip.crop_left_percent)
        self.crop_right_input.setValue(clip.crop_right_percent)
        self.crop_top_input.setValue(clip.crop_top_percent)
        self.crop_bottom_input.setValue(clip.crop_bottom_percent)
        ratio_index = self.crop_ratio_combo.findData(clip.crop_ratio)
        self.crop_ratio_combo.setCurrentIndex(max(0, ratio_index))
        self.flip_horizontal_button.setChecked(clip.flip_horizontal)
        self.flip_vertical_button.setChecked(clip.flip_vertical)
        for control in crop_controls:
            control.blockSignals(False)
        self.color_enabled_button.blockSignals(True)
        self.color_enabled_button.setChecked(clip.color_correction_enabled)
        self.color_enabled_button.setText(
            "Correction active"
            if clip.color_correction_enabled
            else "Correction masquée"
        )
        self.color_enabled_button.blockSignals(False)
        self._set_lut_controls(clip)
        for property_name, control in self._color_controls.items():
            control.blockSignals(True)
            control.setValue(
                clip.property_value_at(property_name, self._playhead_position_us)
            )
            control.blockSignals(False)
        self._refresh_keyframe_controls()

        duration_seconds = clip.duration_us / 1_000_000
        video_fade_controls = (
            self.video_fade_in_input,
            self.video_fade_out_input,
        )
        for control in video_fade_controls:
            control.blockSignals(True)
            control.setMaximum(duration_seconds)
            control.setEnabled(media.has_video)
        self.video_fade_in_input.setValue(clip.video_fade_in_us / 1_000_000)
        self.video_fade_out_input.setValue(clip.video_fade_out_us / 1_000_000)
        for control in video_fade_controls:
            control.blockSignals(False)
        self.video_fade_reset_button.setEnabled(media.has_video)

        has_audio = media.has_audio
        self.audio_state.setText(
            "Audio du média lié"
            if has_audio
            else "Ce média ne contient aucune piste audio"
        )
        self.volume_input.setEnabled(has_audio)
        self.mute_button.setEnabled(has_audio)
        self.reset_button.setEnabled(has_audio)
        self.audio_fade_in_input.setEnabled(has_audio)
        self.audio_fade_out_input.setEnabled(has_audio)
        self.audio_fade_reset_button.setEnabled(has_audio)
        self.volume_input.blockSignals(True)
        self.mute_button.blockSignals(True)
        self.volume_input.setValue(
            clip.property_value_at("volume_db", self._playhead_position_us)
        )
        self.mute_button.setChecked(clip.muted)
        self.mute_button.setText("Muet activé" if clip.muted else "Muet")
        self.audio_fade_in_input.blockSignals(True)
        self.audio_fade_out_input.blockSignals(True)
        self.audio_fade_in_input.setMaximum(duration_seconds)
        self.audio_fade_out_input.setMaximum(duration_seconds)
        self.audio_fade_in_input.setValue(clip.audio_fade_in_us / 1_000_000)
        self.audio_fade_out_input.setValue(clip.audio_fade_out_us / 1_000_000)
        self.audio_fade_in_input.blockSignals(False)
        self.audio_fade_out_input.blockSignals(False)
        self.volume_input.blockSignals(False)
        self.mute_button.blockSignals(False)

    def set_playhead_position(self, position_us: int) -> None:
        self._playhead_position_us = max(0, int(position_us))
        self.title_page.set_playhead_position(self._playhead_position_us)
        selected = self._selected_clip()
        self.clip_effects_panel.set_clip(
            selected[0] if selected is not None else None, self._playhead_position_us
        )
        if (
            selected is None
            or self._pending_transform is not None
            or self._pending_color is not None
            or self._pending_lut is not None
        ):
            return
        clip, media = selected
        if self._selected_keyframe_time_us is not None:
            selected_timeline_time = (
                clip.timeline_start_us + self._selected_keyframe_time_us
            )
            if (
                abs(selected_timeline_time - self._playhead_position_us)
                > self._frame_duration_us() / 2
            ):
                self._selected_keyframe_time_us = None
        controls = (
            self.position_x_input,
            self.position_y_input,
            self.scale_input,
            self.rotation_input,
            self.opacity_input,
        )
        if any(control.hasFocus() or control.is_scrubbing for control in controls) or (
            self.volume_input.hasFocus() or self.volume_input.is_scrubbing
        ) or any(
            control.hasFocus() or control.is_scrubbing
            for control in self._color_controls.values()
        ) or self.lut_intensity_input.hasFocus() or self.lut_intensity_input.is_scrubbing:
            return
        frame_us = self._frame_duration_us()
        on_keyframe = any(
            abs(
                clip.timeline_start_us
                + time_us
                - self._playhead_position_us
            )
            <= frame_us / 2
            for time_us in clip.keyframe_times
        )
        if (
            not on_keyframe
            and abs(self._playhead_position_us - self._last_transform_display_us)
            < 70_000
        ):
            return
        self._last_transform_display_us = self._playhead_position_us
        if media.has_video:
            position_x, position_y, scale = clip.transform_at(self._playhead_position_us)
            rotation = clip.property_value_at(
                "rotation_degrees",
                self._playhead_position_us,
            )
            opacity = clip.property_value_at(
                "opacity_percent",
                self._playhead_position_us,
            )
            for control, value in zip(
                controls,
                (position_x, position_y, scale, rotation, opacity),
                strict=True,
            ):
                control.blockSignals(True)
                control.setValue(value)
                control.blockSignals(False)
            for property_name, control in self._color_controls.items():
                control.blockSignals(True)
                control.setValue(
                    clip.property_value_at(
                        property_name,
                        self._playhead_position_us,
                    )
                )
                control.blockSignals(False)
        if media.has_audio:
            self.volume_input.blockSignals(True)
            self.volume_input.setValue(
                clip.property_value_at("volume_db", self._playhead_position_us)
            )
            self.volume_input.blockSignals(False)
        self._refresh_keyframe_controls()

    def select_keyframe(self, clip_id: str, time_us: int) -> None:
        """Make one timeline marker the explicit target of inspector edits."""

        if self.clip_id != str(clip_id):
            return
        selected = self._selected_clip()
        if selected is None:
            return
        clip = selected[0]
        time_us = max(0, min(int(time_us), clip.duration_us))
        if time_us not in clip.keyframe_times:
            return
        self._selected_keyframe_time_us = time_us
        self._playhead_position_us = clip.timeline_start_us + time_us
        self._last_transform_display_us = -1_000_000
        self.set_playhead_position(self._playhead_position_us)

    def _selected_clip(self) -> tuple[TimelineClip, MediaAsset] | None:
        if self.project is None or self.clip_id is None:
            return None
        index = self.project.timeline.clip_index(self.clip_id)
        if index < 0:
            return None
        clip = self.project.timeline.clips[index]
        media = self.project.media.get(clip.media_id)
        return (clip, media) if media is not None else None

    def _preview_volume(self, value: float) -> None:
        selected = self._selected_clip()
        if selected is None or not selected[1].has_audio:
            return
        self._pending_volume = (selected[0].id, float(value))
        self.volumePreviewRequested.emit(*self._pending_volume)
        if self.volume_input.is_scrubbing:
            self._volume_timer.stop()
        else:
            self._volume_timer.start()

    def _commit_volume(self) -> None:
        pending = self._pending_volume
        if pending is None:
            return
        self._volume_timer.stop()
        self._pending_volume = None
        self.volumeChangeRequested.emit(*pending)

    def _change_mute(self, muted: bool) -> None:
        selected = self._selected_clip()
        if selected is None or not selected[1].has_audio:
            return
        self.mute_button.setText("Muet activé" if muted else "Muet")
        self.muteChangeRequested.emit(selected[0].id, muted)

    def _reset_audio(self) -> None:
        selected = self._selected_clip()
        if selected is None or not selected[1].has_audio:
            return
        self._volume_timer.stop()
        self._pending_volume = None
        self.volume_input.blockSignals(True)
        self.mute_button.blockSignals(True)
        self.volume_input.setValue(0.0)
        self.mute_button.setChecked(False)
        self.mute_button.setText("Muet")
        self.volume_input.blockSignals(False)
        self.mute_button.blockSignals(False)
        self.volumePreviewRequested.emit(selected[0].id, 0.0)
        self.audioResetRequested.emit(selected[0].id)

    def _preview_transform(self, _value: float) -> None:
        selected = self._selected_clip()
        if selected is None or not selected[1].has_video:
            return
        sender = self.sender()
        property_name = self._control_properties.get(sender)
        if property_name is None:
            return
        values = {property_name: float(sender.value())}
        self._pending_transform = (selected[0].id, values, None)
        self.transformPreviewRequested.emit(selected[0].id, values)
        controls = (
            self.position_x_input,
            self.position_y_input,
            self.scale_input,
            self.rotation_input,
            self.opacity_input,
        )
        if any(control.is_scrubbing for control in controls):
            self._transform_timer.stop()
        else:
            self._transform_timer.start()

    def _commit_transform(self) -> None:
        pending = self._pending_transform
        if pending is None:
            return
        self._transform_timer.stop()
        self._pending_transform = None
        clip_id, values, _keyframe_time_us = pending
        self.transformChangeRequested.emit(clip_id, values)

    def _add_keyframe(self) -> None:
        selected = self._selected_clip()
        if selected is None or not (selected[1].has_video or selected[1].has_audio):
            return
        clip = selected[0]
        if not (
            clip.timeline_start_us
            <= self._playhead_position_us
            <= clip.timeline_end_us
        ):
            return
        current = self._current_keyframe()
        interpolation = (
            current[1].interpolation if current is not None else "smooth"
        )
        relative_time = max(
            0,
            min(
                self._playhead_position_us - clip.timeline_start_us,
                clip.duration_us,
            ),
        )
        self._selected_keyframe_time_us = int(relative_time)
        self.keyframeAddRequested.emit(
            selected[0].id,
            self._playhead_position_us,
            {
                "position_x": self.position_x_input.value(),
                "position_y": self.position_y_input.value(),
                "scale_percent": self.scale_input.value(),
                "rotation_degrees": self.rotation_input.value(),
                "opacity_percent": self.opacity_input.value(),
                **{
                    name: control.value()
                    for name, control in self._color_controls.items()
                },
                "volume_db": self.volume_input.value(),
                "interpolation": interpolation,
            },
        )

    def _delete_keyframe(self) -> None:
        selected = self._selected_clip()
        current = self._current_keyframe()
        if selected is None or current is None:
            return
        self._selected_keyframe_time_us = None
        self.keyframeRemoveRequested.emit(selected[0].id, current[1].time_us)

    def _clear_keyframes(self) -> None:
        selected = self._selected_clip()
        if selected is not None and selected[0].keyframe_times:
            self._selected_keyframe_time_us = None
            self.keyframeClearRequested.emit(selected[0].id)

    def _seek_keyframe(self, direction: int) -> None:
        selected = self._selected_clip()
        if selected is None or not selected[0].keyframe_times:
            return
        clip = selected[0]
        relative = max(
            0,
            min(self._playhead_position_us - clip.timeline_start_us, clip.duration_us),
        )
        frame_half = self._frame_duration_us() / 2
        if direction < 0:
            candidates = [
                time_us
                for time_us in clip.keyframe_times
                if time_us < relative - frame_half
            ]
            if not candidates:
                return
            target = max(candidates)
        else:
            candidates = [
                time_us
                for time_us in clip.keyframe_times
                if time_us > relative + frame_half
            ]
            if not candidates:
                return
            target = min(candidates)
        self.keyframeSeekRequested.emit(clip.timeline_start_us + target)

    def _change_keyframe_interpolation(self, _index: int) -> None:
        if self._updating_keyframe_controls:
            return
        selected = self._selected_clip()
        current = self._current_keyframe()
        mode = self.keyframe_interpolation.currentData()
        if selected is None or current is None or not mode:
            return
        if current[1].interpolation != mode:
            self.keyframeInterpolationRequested.emit(
                selected[0].id,
                current[1].time_us,
                str(mode),
            )

    def _change_volume_interpolation(self, _index: int) -> None:
        if self._updating_keyframe_controls:
            return
        selected = self._selected_clip()
        mode = self.volume_interpolation.currentData()
        if selected is None or not mode:
            return
        clip = selected[0]
        relative = max(
            0,
            min(self._playhead_position_us - clip.timeline_start_us, clip.duration_us),
        )
        tolerance = self._frame_duration_us() / 2
        keyframe = next(
            (
                item
                for item in clip.keyframes_for("volume_db")
                if abs(item.time_us - relative) <= tolerance
            ),
            None,
        )
        if keyframe is not None and keyframe.interpolation != mode:
            self.propertyKeyframeInterpolationRequested.emit(
                clip.id,
                "volume_db",
                keyframe.time_us,
                str(mode),
            )

    def _current_keyframe(self):
        selected = self._selected_clip()
        if selected is None:
            return None
        clip = selected[0]
        if self._selected_keyframe_time_us is not None:
            explicit = self._property_keyframe_at(
                clip,
                self._selected_keyframe_time_us,
            )
            if explicit is not None:
                return explicit
            self._selected_keyframe_time_us = None
        if not (
            clip.timeline_start_us
            <= self._playhead_position_us
            <= clip.timeline_end_us
        ):
            return None
        relative = max(
            0,
            min(self._playhead_position_us - clip.timeline_start_us, clip.duration_us),
        )
        tolerance = self._frame_duration_us() / 2
        candidate_times = [
            time_us
            for time_us in clip.keyframe_times
            if abs(time_us - relative) <= tolerance
        ]
        if not candidate_times:
            return None
        target = min(candidate_times, key=lambda value: abs(value - relative))
        return self._property_keyframe_at(clip, target)

    def _property_keyframe_at(self, clip: TimelineClip, time_us: int):
        ordered_names = [
            "position_x",
            "position_y",
            "scale_percent",
            "rotation_degrees",
            "opacity_percent",
            *COLOR_PROPERTY_NAMES,
            "volume_db",
        ]
        for property_name in dict.fromkeys(ordered_names):
            if not property_name:
                continue
            values = clip.keyframes_for(property_name)
            for index, item in enumerate(values):
                if item.time_us == int(time_us):
                    return index, item, property_name
        return None

    def _refresh_keyframe_controls(self) -> None:
        selected = self._selected_clip()
        if selected is None:
            return
        clip, media = selected
        active = bool(clip.keyframe_times)
        playhead_on_clip = (
            clip.timeline_start_us
            <= self._playhead_position_us
            <= clip.timeline_end_us
        )
        current = self._current_keyframe() if active else None
        relative = max(
            0,
            min(self._playhead_position_us - clip.timeline_start_us, clip.duration_us),
        )
        previous_exists = active and any(
            time_us < relative - self._frame_duration_us() / 2
            for time_us in clip.keyframe_times
        )
        next_exists = active and any(
            time_us > relative + self._frame_duration_us() / 2
            for time_us in clip.keyframe_times
        )
        self.keyframe_add_button.setEnabled(playhead_on_clip)
        self.keyframe_previous_button.setEnabled(previous_exists)
        self.keyframe_next_button.setEnabled(next_exists)
        self.keyframe_delete_button.setEnabled(current is not None)
        # V0.9.1 : animation héritée d'une coupe (points hors du clip).
        inherited = not active and bool(clip.property_keyframes)
        self.keyframe_clear_button.setEnabled(active or inherited)
        self.keyframe_interpolation.setEnabled(current is not None)
        self.scale_input.setMinimum(1.0)
        self.scale_input.setToolTip("Échelle : 1 à 400 %.")
        if not playhead_on_clip:
            self.keyframe_status.setText("Placez la tête de lecture sur le clip")
            self.keyframe_add_button.setText("◇")
            return
        if current is None:
            self.keyframe_status.setText(
                f"Entre les points • {len(clip.keyframe_times)} point(s)"
                if active
                else (
                    "Animation continue de part et d’autre de la coupe"
                    if inherited
                    else "Aucun point d’animation"
                )
            )
            self.keyframe_add_button.setText("◇")
            return
        index, keyframe, property_name = current
        point_times = clip.keyframe_times
        point_index = point_times.index(keyframe.time_us)
        self.keyframe_status.setText(
            f"◆ Point {point_index + 1}/{len(point_times)} • "
            f"{format_time(keyframe.time_us, show_milliseconds=True)}"
        )
        self.keyframe_add_button.setText("◆")
        self._updating_keyframe_controls = True
        try:
            from cuvio.core.keyframes import select_interpolation

            select_interpolation(self.keyframe_interpolation, keyframe.interpolation)
        finally:
            self._updating_keyframe_controls = False

    def _refresh_property_buttons(
        self,
        clip: TimelineClip,
        media: MediaAsset,
        relative: int,
        playhead_on_clip: bool,
    ) -> None:
        tolerance = self._frame_duration_us() / 2
        for name, button in self.property_keyframe_buttons.items():
            supported = media.has_audio if name == "volume_db" else media.has_video
            exact = any(
                abs(item.time_us - relative) <= tolerance
                for item in clip.keyframes_for(name)
            )
            animated = clip.has_property_animation(name)
            button.setEnabled(supported and playhead_on_clip)
            reset_button = self.property_reset_buttons.get(name)
            if reset_button is not None:
                reset_button.setEnabled(supported)
            button.setText("◆" if exact else ("◇" if not animated else "◈"))
            button.setProperty("keyframeActive", exact)
            button.style().unpolish(button)
            button.style().polish(button)
            if name == "volume_db":
                self.volume_interpolation.setEnabled(exact and supported)
                if exact:
                    keyframe = min(
                        clip.keyframes_for(name),
                        key=lambda item: abs(item.time_us - relative),
                    )
                    self._updating_keyframe_controls = True
                    try:
                        index = self.volume_interpolation.findData(
                            keyframe.interpolation
                        )
                        if index >= 0:
                            self.volume_interpolation.setCurrentIndex(index)
                    finally:
                        self._updating_keyframe_controls = False

    def _frame_duration_us(self) -> float:
        if self.project is None:
            return 40_000.0
        return frame_duration_us(
            self.project.settings.fps_numerator,
            self.project.settings.fps_denominator,
        )

    def _reset_transform(self) -> None:
        selected = self._selected_clip()
        if selected is None or not selected[1].has_video:
            return
        self._transform_timer.stop()
        self._pending_transform = None
        defaults = (0.0, 0.0, 100.0, 0.0, 100.0)
        controls = (
            self.position_x_input,
            self.position_y_input,
            self.scale_input,
            self.rotation_input,
            self.opacity_input,
        )
        for control, value in zip(controls, defaults, strict=True):
            control.blockSignals(True)
            control.setValue(value)
            control.blockSignals(False)
        self._set_crop_controls(0.0, 0.0, 0.0, 0.0, "free")
        for button in (self.flip_horizontal_button, self.flip_vertical_button):
            button.blockSignals(True)
            button.setChecked(False)
            button.blockSignals(False)
        self.transformPreviewRequested.emit(selected[0].id, self._transform_values())
        self.transformResetRequested.emit(selected[0].id)

    def _preview_color(self, _value: float) -> None:
        selected = self._selected_clip()
        sender = self.sender()
        if selected is None or not selected[1].has_video:
            return
        property_name = next(
            (name for name, control in self._color_controls.items() if control is sender),
            None,
        )
        if property_name is None:
            return
        values = {property_name: float(sender.value())}
        self._pending_color = (selected[0].id, values)
        self.colorPreviewRequested.emit(selected[0].id, values)
        if any(control.is_scrubbing for control in self._color_controls.values()):
            self._color_timer.stop()
        else:
            self._color_timer.start()

    def _commit_color(self) -> None:
        pending = self._pending_color
        if pending is None:
            return
        self._color_timer.stop()
        self._pending_color = None
        self.colorChangeRequested.emit(*pending)

    def _change_color_enabled(self, enabled: bool) -> None:
        selected = self._selected_clip()
        if selected is not None and selected[1].has_video:
            self.color_enabled_button.setText(
                "Correction active" if enabled else "Correction masquée"
            )
            self.colorEnabledRequested.emit(selected[0].id, bool(enabled))

    def _reset_color(self, property_name: str) -> None:
        selected = self._selected_clip()
        if selected is None or not selected[1].has_video:
            return
        self._color_timer.stop()
        self._pending_color = None
        self.colorResetRequested.emit(selected[0].id, str(property_name))

    def _request_auto_color(self) -> None:
        selected = self._selected_clip()
        if selected is not None and selected[1].has_video:
            self.colorAutoRequested.emit(
                selected[0].id,
                float(self.color_auto_intensity_input.value()),
            )

    def _update_auto_color_button(self, _value: float = 0.0) -> None:
        if self.color_auto_button.isEnabled():
            self.color_auto_button.setText(
                f"✨ Automatique ({self.color_auto_intensity_input.value():.0f} %)"
            )

    def _copy_color(self) -> None:
        selected = self._selected_clip()
        if selected is not None and selected[1].has_video:
            self.colorCopyRequested.emit(selected[0].id)

    def _paste_color(self) -> None:
        selected = self._selected_clip()
        if selected is not None and selected[1].has_video:
            self.colorPasteRequested.emit(selected[0].id)

    def set_lut_library(self, items: list[dict[str, str]]) -> None:
        self._lut_library_items = [
            {"name": str(item.get("name", "")), "path": str(item.get("path", ""))}
            for item in items
            if item.get("path")
        ]
        selected = self._selected_clip()
        self._populate_lut_combo(selected[0] if selected is not None else None)
        self.lut_gallery_button.setEnabled(
            bool(self._lut_library_items)
            and selected is not None
            and selected[1].has_video
        )

    def _populate_lut_combo(self, clip: TimelineClip | None) -> None:
        current_path = clip.lut_path if clip is not None else ""
        self._updating_lut_controls = True
        try:
            self.lut_combo.clear()
            self.lut_combo.addItem("Aucune LUT", "")
            known_paths: set[str] = set()
            for item in self._lut_library_items:
                path = item["path"]
                known_paths.add(path)
                self.lut_combo.addItem(item["name"], path)
            if current_path and current_path not in known_paths:
                label = (clip.lut_name if clip is not None else "") or "LUT"
                if not Path(current_path).is_file():
                    label = "⚠ Manquante — " + label
                self.lut_combo.addItem(label, current_path)
            index = self.lut_combo.findData(current_path)
            self.lut_combo.setCurrentIndex(max(0, index))
        finally:
            self._updating_lut_controls = False
        self.transition_id: str | None = None
        self._updating_transition_controls = False

    def _set_lut_controls(self, clip: TimelineClip) -> None:
        self._populate_lut_combo(clip)
        has_lut = bool(clip.lut_path)
        available = has_lut and Path(clip.lut_path).is_file()
        self.lut_intensity_input.blockSignals(True)
        self.lut_enabled_button.blockSignals(True)
        self.lut_intensity_input.setValue(clip.lut_intensity_percent)
        self.lut_enabled_button.setChecked(clip.lut_enabled)
        self.lut_enabled_button.setText(
            "LUT active" if clip.lut_enabled else "LUT masquée"
        )
        self.lut_intensity_input.blockSignals(False)
        self.lut_enabled_button.blockSignals(False)
        self.lut_status.setText(
            "Aucune LUT appliquée"
            if not has_lut
            else (
                f"{clip.lut_name or Path(clip.lut_path).stem} • prête"
                if available
                else "⚠ LUT introuvable — correction temporairement ignorée"
            )
        )
        self.lut_intensity_input.setEnabled(available)
        self.lut_enabled_button.setEnabled(has_lut)
        self.lut_clear_button.setEnabled(has_lut)
        selected = self._selected_clip()
        self.lut_gallery_button.setEnabled(
            bool(self._lut_library_items)
            and selected is not None
            and selected[1].has_video
        )
        missing_lut = has_lut and not available
        self.lut_relink_button.setEnabled(missing_lut)
        self.lut_relink_button.setVisible(missing_lut)

    def _change_lut_selection(self, _index: int) -> None:
        if self._updating_lut_controls:
            return
        selected = self._selected_clip()
        if selected is not None and selected[1].has_video:
            self.lutSelectionRequested.emit(
                selected[0].id,
                str(self.lut_combo.currentData() or ""),
            )

    def _request_lut_gallery(self) -> None:
        selected = self._selected_clip()
        if selected is not None and selected[1].has_video and self._lut_library_items:
            self.lutGalleryRequested.emit(selected[0].id)

    def _request_lut_import(self) -> None:
        selected = self._selected_clip()
        if selected is not None and selected[1].has_video:
            self.lutImportRequested.emit(selected[0].id)

    def _request_lut_relink(self) -> None:
        selected = self._selected_clip()
        if selected is not None and selected[1].has_video:
            self.lutRelinkRequested.emit(selected[0].id)

    def _clear_lut(self) -> None:
        selected = self._selected_clip()
        if selected is not None and selected[1].has_video:
            self.lutClearRequested.emit(selected[0].id)

    def _change_lut_enabled(self, enabled: bool) -> None:
        selected = self._selected_clip()
        self.lut_enabled_button.setText(
            "LUT active" if enabled else "LUT masquée"
        )
        if selected is not None and selected[1].has_video:
            self.lutEnabledRequested.emit(selected[0].id, bool(enabled))

    def _preview_lut_intensity(self, value: float) -> None:
        selected = self._selected_clip()
        if selected is None or not selected[1].has_video or not selected[0].lut_path:
            return
        self._pending_lut = (selected[0].id, float(value))
        self.lutPreviewRequested.emit(*self._pending_lut)
        if self.lut_intensity_input.is_scrubbing:
            self._lut_timer.stop()
        else:
            self._lut_timer.start()

    def _commit_lut_intensity(self) -> None:
        pending = self._pending_lut
        if pending is None:
            return
        self._lut_timer.stop()
        self._pending_lut = None
        self.lutChangeRequested.emit(*pending)

    def set_auto_color_running(self, clip_id: str | None, running: bool) -> None:
        applies = bool(running and self.clip_id == str(clip_id))
        self.color_auto_button.setEnabled(not running)
        self.color_auto_intensity_input.setEnabled(not running)
        self.color_auto_button.setText(
            "Analyse en cours…"
            if applies
            else f"✨ Automatique ({self.color_auto_intensity_input.value():.0f} %)"
        )

    def _preview_crop(self, _value: float) -> None:
        selected = self._selected_clip()
        if selected is None or not selected[1].has_video:
            return
        if self.crop_ratio_combo.currentData() != "free":
            blocked = self.crop_ratio_combo.blockSignals(True)
            self.crop_ratio_combo.setCurrentIndex(
                self.crop_ratio_combo.findData("free")
            )
            self.crop_ratio_combo.blockSignals(blocked)
        values = self._crop_values()
        self._pending_crop = (selected[0].id, values)
        controls = (
            self.crop_left_input,
            self.crop_right_input,
            self.crop_top_input,
            self.crop_bottom_input,
        )
        if any(control.is_scrubbing for control in controls):
            self._crop_timer.stop()
        else:
            self._crop_timer.start()

    def _commit_crop(self) -> None:
        pending = self._pending_crop
        if pending is None:
            return
        self._crop_timer.stop()
        self._pending_crop = None
        self.cropChangeRequested.emit(*pending)

    def _change_crop_ratio(self, _index: int) -> None:
        selected = self._selected_clip()
        ratio = self.crop_ratio_combo.currentData()
        if selected is None or not selected[1].has_video or not ratio:
            return
        self._crop_timer.stop()
        self._pending_crop = None
        self.cropChangeRequested.emit(selected[0].id, {"crop_ratio": str(ratio)})

    def _change_crop_mode(self, enabled: bool) -> None:
        selected = self._selected_clip()
        if selected is not None and selected[1].has_video:
            self.crop_mode_button.setText(
                "Terminer le recadrage" if enabled else "Recadrer dans le lecteur"
            )
            self.cropModeRequested.emit(selected[0].id, bool(enabled))

    def _change_flips(self, _checked: bool) -> None:
        selected = self._selected_clip()
        if selected is None or not selected[1].has_video:
            return
        self.flipChangeRequested.emit(
            selected[0].id,
            {
                "flip_horizontal": self.flip_horizontal_button.isChecked(),
                "flip_vertical": self.flip_vertical_button.isChecked(),
            },
        )

    def _reset_crop(self) -> None:
        selected = self._selected_clip()
        if selected is None or not selected[1].has_video:
            return
        self._crop_timer.stop()
        self._pending_crop = None
        self._set_crop_controls(0.0, 0.0, 0.0, 0.0, "free")
        self.cropChangeRequested.emit(selected[0].id, self._crop_values())

    def _request_fit(self, fill: bool) -> None:
        selected = self._selected_clip()
        if selected is not None and selected[1].has_video:
            self.fitRequested.emit(selected[0].id, bool(fill))

    def _crop_values(self) -> dict[str, object]:
        return {
            "crop_left_percent": self.crop_left_input.value(),
            "crop_right_percent": self.crop_right_input.value(),
            "crop_top_percent": self.crop_top_input.value(),
            "crop_bottom_percent": self.crop_bottom_input.value(),
            "crop_ratio": str(self.crop_ratio_combo.currentData() or "free"),
        }

    def _set_crop_controls(
        self,
        left: float,
        right: float,
        top: float,
        bottom: float,
        ratio: str,
    ) -> None:
        controls = (
            self.crop_left_input,
            self.crop_right_input,
            self.crop_top_input,
            self.crop_bottom_input,
            self.crop_ratio_combo,
        )
        for control in controls:
            control.blockSignals(True)
        self.crop_left_input.setValue(left)
        self.crop_right_input.setValue(right)
        self.crop_top_input.setValue(top)
        self.crop_bottom_input.setValue(bottom)
        index = self.crop_ratio_combo.findData(ratio)
        self.crop_ratio_combo.setCurrentIndex(max(0, index))
        for control in controls:
            control.blockSignals(False)

    def _toggle_property_keyframe(self, property_name: str) -> None:
        selected = self._selected_clip()
        if selected is None:
            return
        clip, media = selected
        if (property_name == "volume_db" and not media.has_audio) or (
            property_name != "volume_db" and not media.has_video
        ):
            return
        if not (
            clip.timeline_start_us
            <= self._playhead_position_us
            <= clip.timeline_end_us
        ):
            return
        if property_name == "volume_db":
            self._commit_volume()
            value = self.volume_input.value()
        else:
            self._commit_transform()
            controls = {
                "position_x": self.position_x_input,
                "position_y": self.position_y_input,
                "scale_percent": self.scale_input,
                "opacity_percent": self.opacity_input,
            }
            value = controls[property_name].value()
        self._selected_keyframe_time_us = max(
            0,
            min(
                self._playhead_position_us - clip.timeline_start_us,
                clip.duration_us,
            ),
        )
        self.propertyKeyframeToggleRequested.emit(
            clip.id,
            property_name,
            self._playhead_position_us,
            float(value),
        )

    def _reset_property(self, property_name: str) -> None:
        selected = self._selected_clip()
        if selected is None:
            return
        self.propertyResetRequested.emit(selected[0].id, property_name)

    def _copy_properties(self) -> None:
        selected = self._selected_clip()
        if selected is not None:
            self.propertiesCopyRequested.emit(selected[0].id)

    def _paste_properties(self) -> None:
        selected = self._selected_clip()
        if selected is not None:
            self.propertiesPasteRequested.emit(selected[0].id)

    def _change_video_fades(self) -> None:
        selected = self._selected_clip()
        if selected is None or not selected[1].has_video:
            return
        self.fadeChangeRequested.emit(
            selected[0].id,
            {
                "video_fade_in_us": round(
                    self.video_fade_in_input.value() * 1_000_000
                ),
                "video_fade_out_us": round(
                    self.video_fade_out_input.value() * 1_000_000
                ),
            },
        )

    def _change_audio_fades(self) -> None:
        selected = self._selected_clip()
        if selected is None or not selected[1].has_audio:
            return
        self.fadeChangeRequested.emit(
            selected[0].id,
            {
                "audio_fade_in_us": round(
                    self.audio_fade_in_input.value() * 1_000_000
                ),
                "audio_fade_out_us": round(
                    self.audio_fade_out_input.value() * 1_000_000
                ),
            },
        )

    def _reset_video_fades(self) -> None:
        self.video_fade_in_input.setValue(0.0)
        self.video_fade_out_input.setValue(0.0)
        self._change_video_fades()

    def _reset_audio_fades(self) -> None:
        self.audio_fade_in_input.setValue(0.0)
        self.audio_fade_out_input.setValue(0.0)
        self._change_audio_fades()

    def _transform_values(self) -> dict[str, float]:
        return {
            "position_x": self.position_x_input.value(),
            "position_y": self.position_y_input.value(),
            "scale_percent": self.scale_input.value(),
            "rotation_degrees": self.rotation_input.value(),
            "opacity_percent": self.opacity_input.value(),
        }

    @staticmethod
    def _transform_spin(
        minimum: float, maximum: float, suffix: str, step: float
    ) -> QDoubleSpinBox:
        control = ScrubbableDoubleSpinBox()
        control.setRange(minimum, maximum)
        control.setDecimals(1)
        control.setSingleStep(step)
        control.setSuffix(suffix)
        control.setKeyboardTracking(True)
        control.setAlignment(Qt.AlignmentFlag.AlignRight)
        control.setMinimumHeight(24)
        control.setMinimumWidth(70)
        return control

    @staticmethod
    def _crop_spin() -> QDoubleSpinBox:
        control = ScrubbableDoubleSpinBox()
        control.setRange(0.0, 99.0)
        control.setDecimals(1)
        control.setSingleStep(1.0)
        control.setSuffix(" %")
        control.setKeyboardTracking(True)
        control.setAlignment(Qt.AlignmentFlag.AlignRight)
        control.setMinimumHeight(24)
        control.setMinimumWidth(70)
        return control

    @staticmethod
    def _color_spin(
        minimum: float,
        maximum: float,
        suffix: str,
        step: float,
    ) -> QDoubleSpinBox:
        control = ScrubbableDoubleSpinBox()
        control.setRange(minimum, maximum)
        control.setDecimals(1)
        control.setSingleStep(step)
        control.setSuffix(suffix)
        control.setKeyboardTracking(True)
        control.setAlignment(Qt.AlignmentFlag.AlignRight)
        control.setMinimumHeight(24)
        control.setMinimumWidth(70)
        return control

    @staticmethod
    def _fade_spin() -> QDoubleSpinBox:
        control = QDoubleSpinBox()
        control.setRange(0.0, 60.0)
        control.setDecimals(2)
        control.setSingleStep(0.1)
        control.setSuffix(" s")
        control.setKeyboardTracking(False)
        control.setAlignment(Qt.AlignmentFlag.AlignRight)
        control.setMinimumHeight(24)
        control.setMinimumWidth(70)
        return control

    @staticmethod
    def _add_metadata_row(
        layout: QGridLayout,
        row: int,
        label: str,
        value: QLabel,
    ) -> None:
        name = QLabel(label)
        name.setObjectName("inspectorHint")
        value.setAlignment(Qt.AlignmentFlag.AlignRight)
        layout.addWidget(name, row, 0)
        layout.addWidget(value, row, 1)

    def _color_grid(self, rows) -> QGridLayout:
        grid = QGridLayout()
        grid.setColumnStretch(1, 1)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(7)
        row_index = 0
        for label, property_name, control in rows:
            if control is None:
                heading = QLabel(label)
                heading.setObjectName("inspectorSectionTitle")
                grid.addWidget(heading, row_index, 0, 1, 3)
            else:
                grid.addWidget(QLabel(label), row_index, 0)
                grid.addWidget(control, row_index, 1)
                reset = QPushButton("↺")
                reset.setFixedWidth(34)
                reset.setToolTip(f"Réinitialiser {label.lower()}")
                reset.clicked.connect(
                    lambda _checked=False, name=property_name: self._reset_color(name)
                )
                grid.addWidget(reset, row_index, 2)
                control.valueChanged.connect(self._preview_color)
                control.editingFinished.connect(self._commit_color)
            row_index += 1
        return grid

    @staticmethod
    def _section(title: str, content) -> QFrame:
        frame = QFrame()
        frame.setObjectName("inspectorSection")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(12, 11, 12, 12)
        heading = QLabel(title)
        heading.setObjectName("inspectorSectionTitle")
        layout.addWidget(heading)
        layout.addSpacing(5)
        layout.addLayout(content)
        return frame

    @staticmethod
    def _collapsible_section(
        title: str,
        content,
        *,
        expanded: bool = True,
    ) -> QFrame:
        frame = QFrame()
        frame.setObjectName("inspectorSection")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(8, 7, 8, 9)
        layout.setSpacing(6)
        header = QPushButton(("▾  " if expanded else "▸  ") + title)
        header.setObjectName("collapsibleHeader")
        header.setCheckable(True)
        header.setChecked(expanded)
        body = QWidget()
        body.setLayout(content)
        body.setVisible(expanded)

        def toggle(checked: bool) -> None:
            body.setVisible(bool(checked))
            header.setText(("▾  " if checked else "▸  ") + title)

        header.toggled.connect(toggle)
        layout.addWidget(header)
        layout.addWidget(body)
        return frame
