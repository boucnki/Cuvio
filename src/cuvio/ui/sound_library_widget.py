"""V0.17.0 : onglet « Sons » — pack de sons Cuvio et Ma bibliothèque.

Recherche (sans accents, synonymes), catégories, favoris, écoute d’un clic,
glisser-déposer vers la timeline, double-clic = à la tête de lecture.
"""

from __future__ import annotations

import sys
import threading
from pathlib import Path

from PySide6.QtCore import (
    QEvent, QFileSystemWatcher, QMimeData, QPoint, QProcess, QRect, QSettings, QSize, Qt, QTimer,
    QUrl, Signal,
)
from PySide6.QtGui import (
    QColor, QDesktopServices, QDrag, QFont, QFontMetrics, QPainter, QPalette, QPen, QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMenu, QStackedWidget, QStyle, QStyledItemDelegate,
    QStyleOptionViewItem, QToolButton, QVBoxLayout, QWidget,
)
from PySide6.QtCore import QFile

from cuvio.services.sound_library import (
    CATEGORY_ALL, CATEGORY_FAVORITES, CATEGORY_USER, LIBRARY_EXTENSIONS, SOUND_MIME_TYPE,
    SoundEntry, SoundLibrary, kind_of, shared_library,
)

ROW_HEIGHT = 42
WAVE_WIDTH = 56
STAR_WIDTH = 22
SETTING_FOLDER = "sons/dossier"
SETTING_CATEGORY = "sons/categorie"
SETTING_EFFECT = "sons/effet"

ACCENT = QColor("#4c82ed")
PLAYING = QColor("#76e1d2")
TEXT = QColor("#e8ebf2")
MUTED = QColor("#8f99aa")
GOLD = QColor("#f3cc4b")


def _muted(palette) -> QColor:
    """Texte secondaire : mélange du texte et du fond (thème sombre ou clair)."""

    text = palette.color(QPalette.ColorRole.Text)
    base = palette.color(QPalette.ColorRole.Base)
    return QColor((text.red() + base.red()) // 2 + 10, (text.green() + base.green()) // 2 + 10,
                  (text.blue() + base.blue()) // 2 + 14)


class _SoundDelegate(QStyledItemDelegate):
    def __init__(self, owner: "SoundLibraryWidget") -> None:
        super().__init__(owner)
        self.owner = owner

    def sizeHint(self, option, index) -> QSize:  # noqa: N802 - Qt
        return QSize(160, ROW_HEIGHT)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        entry = self.owner.entry_for_index(index)
        if entry is None:
            return super().paint(painter, option, index)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = option.rect
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        if selected:
            painter.fillRect(rect, QColor(76, 130, 237, 70))
        elif hovered:
            painter.fillRect(rect, QColor(255, 255, 255, 14))
        playing = self.owner.playing_path == str(entry.path)
        wave = QRect(rect.left() + 6, rect.top() + 7, WAVE_WIDTH, rect.height() - 14)
        painter.fillRect(wave, QColor(22, 28, 38, 235))
        thumb = self.owner.thumbnail(entry) if entry.kind == "video" else None
        if thumb is not None:
            scaled = thumb.scaled(wave.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                  Qt.TransformationMode.SmoothTransformation)
            painter.drawPixmap(wave.left() + (wave.width() - scaled.width()) // 2,
                               wave.top() + (wave.height() - scaled.height()) // 2, scaled)
        elif entry.peaks:
            bars = len(entry.peaks)
            step = wave.width() / bars
            color = PLAYING if playing else ACCENT
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            middle = wave.center().y()
            for i, value in enumerate(entry.peaks):
                h = max(1.0, (wave.height() - 4) * value / 100.0)
                x = wave.left() + i * step
                painter.drawRect(int(x), int(middle - h / 2), max(1, int(step - 0.4)), int(h))
        else:
            painter.setPen(MUTED)
            small = QFont(painter.font())
            small.setPointSizeF(max(6.5, small.pointSizeF() - 2))
            painter.setFont(small)
            label = {"video": "VIDÉO", "image": "IMAGE"}.get(entry.kind, "SON")
            painter.drawText(wave, Qt.AlignmentFlag.AlignCenter, label)
        if playing:
            painter.setPen(QPen(PLAYING, 1.5))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(wave.adjusted(0, 0, -1, -1))
        text_left = wave.right() + 7
        text_rect = QRect(text_left, rect.top() + 4, rect.right() - text_left - STAR_WIDTH - 2,
                          rect.height() // 2 - 2)
        font = QFont(option.font)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(option.palette.color(QPalette.ColorRole.Text))
        metrics = QFontMetrics(font)
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                         metrics.elidedText(entry.title, Qt.TextElideMode.ElideRight, text_rect.width()))
        small = QFont(option.font)
        small.setPointSizeF(max(7.0, small.pointSizeF() - 1.2))
        painter.setFont(small)
        painter.setPen(_muted(option.palette))
        detail_rect = QRect(text_left, rect.top() + rect.height() // 2, text_rect.width(),
                            rect.height() // 2 - 4)
        detail = f"{self.owner.category_label(entry)} · {entry.duration_label}"
        painter.drawText(detail_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                         QFontMetrics(small).elidedText(detail, Qt.TextElideMode.ElideRight,
                                                        detail_rect.width()))
        favorite = self.owner.is_favorite(entry)
        if favorite or hovered:
            star = QRect(rect.right() - STAR_WIDTH, rect.top(), STAR_WIDTH, rect.height())
            star_font = QFont(option.font)
            star_font.setPointSizeF(star_font.pointSizeF() + 2)
            painter.setFont(star_font)
            painter.setPen(GOLD if favorite else MUTED)
            painter.drawText(star, Qt.AlignmentFlag.AlignCenter, "★" if favorite else "☆")
        painter.restore()


class _SoundList(QListWidget):
    hovered = Signal(object)            # QListWidgetItem ou None
    starClicked = Signal(object)
    playClicked = Signal(object)        # V0.17.3 : un simple clic écoute

    def __init__(self, owner: "SoundLibraryWidget") -> None:
        super().__init__(owner)
        self.owner = owner
        self._press: QPoint | None = None
        self._press_item = None
        self._after_double = False
        self._hover_item = None
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setUniformItemSizes(True)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setDragEnabled(True)
        self.setAcceptDrops(False)
        self.viewport().installEventFilter(self)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - Qt
        if obj is self.viewport() and event.type() == QEvent.Type.Leave:
            self._set_hover(None)
        return super().eventFilter(obj, event)

    def _set_hover(self, item) -> None:
        if item is not self._hover_item:
            self._hover_item = item
            self.hovered.emit(item)

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt
        point = event.position().toPoint()
        item = self.itemAt(point)
        self._press = point if (item is not None and event.button() == Qt.MouseButton.LeftButton) else None
        if item is not None and event.button() == Qt.MouseButton.LeftButton:
            rect = self.visualItemRect(item)
            if point.x() >= rect.right() - STAR_WIDTH:
                self._press = None
                self.starClicked.emit(item)
                event.accept()
                return
            plain = not (event.modifiers() & (Qt.KeyboardModifier.ControlModifier
                                              | Qt.KeyboardModifier.ShiftModifier))
            self._press_item = item if plain else None
        else:
            self._press_item = None
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 - Qt
        # Double-clic = ajouter à la timeline : le second relâchement n'écoute pas.
        self._after_double = True
        self._press_item = None
        super().mouseDoubleClickEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt
        point = event.position().toPoint()
        if not event.buttons():
            self._set_hover(self.itemAt(point))
        if (self._press is not None and event.buttons() & Qt.MouseButton.LeftButton
                and (point - self._press).manhattanLength() >= QApplication.startDragDistance()):
            self._press = None
            self._press_item = None
            self._set_hover(None)
            self.startDrag(Qt.DropAction.CopyAction)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt
        item, self._press_item = self._press_item, None
        self._press = None
        double, self._after_double = self._after_double, False
        super().mouseReleaseEvent(event)
        if (item is not None and not double and event.button() == Qt.MouseButton.LeftButton
                and self.itemAt(event.position().toPoint()) is item):
            self.playClicked.emit(item)

    def startDrag(self, supported_actions) -> None:  # noqa: N802 - Qt
        items = sorted(self.selectedItems(), key=self.row)
        current = self.currentItem()
        if current is not None and current not in items:
            items = [current]
        ids = [str(item.data(Qt.ItemDataRole.UserRole)) for item in items]
        if not ids:
            return
        mime = QMimeData()
        mime.setData(SOUND_MIME_TYPE, "\n".join(ids).encode("utf-8"))
        entries = [self.owner.library.entry(i) for i in ids]
        mime.setText("\n".join(e.title for e in entries if e is not None))
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.setPixmap(self._drag_pixmap(entries))
        drag.setHotSpot(QPoint(12, 14))
        drag.exec(Qt.DropAction.CopyAction)

    def _drag_pixmap(self, entries) -> QPixmap:
        title = entries[0].title if entries and entries[0] is not None else "Son"
        if len(entries) > 1:
            title = f"{len(entries)} sons"
        metrics = QFontMetrics(self.font())
        width = min(260, metrics.horizontalAdvance(title) + 34)
        pixmap = QPixmap(width, 28)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor(47, 111, 237, 220))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(pixmap.rect(), 6, 6)
        painter.setPen(QColor("#ffffff"))
        painter.drawText(QRect(8, 0, width - 12, 28), Qt.AlignmentFlag.AlignVCenter,
                         "♪ " + metrics.elidedText(title, Qt.TextElideMode.ElideRight, width - 30))
        painter.end()
        return pixmap


class SoundLibraryWidget(QWidget):
    """Onglet Sons."""

    addRequested = Signal(list)         # ids d'entrées → à la tête de lecture
    filesAddRequested = Signal(list)    # V0.18.13 : fichiers téléchargés (sons en ligne)
    effectAddRequested = Signal(str, str)   # V0.17.3 : id du son, effet
    statusMessage = Signal(str)
    _scanned = Signal(int, object)

    def __init__(self, library: SoundLibrary | None = None, parent: QWidget | None = None,
                 *, settings: QSettings | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("soundLibrary")
        self._settings = settings or QSettings()
        self.library = library or shared_library()
        saved_folder = str(self._settings.value(SETTING_FOLDER, "") or "")
        if saved_folder and library is None:
            self.library.set_user_folder(Path(saved_folder))
        self.preview = None
        self.playing_path = ""
        self._scan_generation = 0
        self._scanning = False
        self._scanned_once = False
        self._entries: dict[str, SoundEntry] = {}
        self._categories = self.library.categories()

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Chercher un son (whoosh, boum, fail…)")
        self.search_edit.setClearButtonEnabled(True)
        self.category_combo = QComboBox()
        self.category_combo.addItem("Tous les sons", CATEGORY_ALL)
        self.category_combo.addItem("★ Favoris", CATEGORY_FAVORITES)
        self.category_combo.addItem("Ma bibliothèque", CATEGORY_USER)
        self.category_combo.insertSeparator(self.category_combo.count())
        for key, label in self._categories.items():
            self.category_combo.addItem(label, key)
        saved = str(self._settings.value(SETTING_CATEGORY, CATEGORY_ALL) or CATEGORY_ALL)
        found = self.category_combo.findData(saved)
        self.category_combo.setCurrentIndex(max(0, found))
        self.count_label = QLabel()
        self.count_label.setStyleSheet("color: #8f99aa;")

        self.list = _SoundList(self)
        self.list.setItemDelegate(_SoundDelegate(self))
        self.empty_label = QLabel(self.list.viewport())
        self.empty_label.setWordWrap(True)
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setStyleSheet("color: #8f99aa; padding: 12px;")
        self.empty_label.hide()

        self.add_button = QToolButton()
        self.add_button.setText("＋ Ajouter")
        self.add_button.setToolTip("Copier des sons ou de petits clips dans Ma bibliothèque")
        self.folder_button = QToolButton()
        self.folder_button.setText("Dossier")
        self.folder_button.setToolTip("Ouvrir le dossier Ma bibliothèque")
        from cuvio.core.effect_recipes import RECIPES, SOUND_EFFECT_KEYS

        self.effect_keys = [key for key in SOUND_EFFECT_KEYS if key in RECIPES]
        self.effect_combo = QComboBox()
        self.effect_combo.addItem("Sans effet", "")
        for key in self.effect_keys:
            self.effect_combo.addItem(f"+ {RECIPES[key].label}", key)
            self.effect_combo.setItemData(self.effect_combo.count() - 1,
                                          RECIPES[key].description, Qt.ItemDataRole.ToolTipRole)
        self.effect_combo.setToolTip(
            "Effet posé sur la vidéo avec le son (double-clic, glisser ou Entrée).\n"
            "Le son choisi remplace le bruitage de l'effet ; un seul Ctrl+Z.")
        found = self.effect_combo.findData(str(self._settings.value(SETTING_EFFECT, "") or ""))
        self.effect_combo.setCurrentIndex(max(0, found))
        self.effect_combo.currentIndexChanged.connect(
            lambda _i: self._settings.setValue(SETTING_EFFECT, self.current_effect()))
        # V0.18.13 : sons et musiques libres d'internet, sans passer par Claude.
        from cuvio.ui.online_sounds_widget import OnlineSoundPanel

        self.online_button = QToolButton()
        self.online_button.setText("🌐 En ligne")
        self.online_button.setCheckable(True)
        self.online_button.setToolTip(
            "Chercher des bruitages et des musiques libres sur internet (Freesound, Openverse)."
            "\nÉcoute d'un clic, téléchargés dans Ma bibliothèque › En ligne avec leur crédit.")
        self.online = OnlineSoundPanel(self)
        self.more_button = QToolButton()
        self.more_button.setText("⋯")
        self.more_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        more = QMenu(self.more_button)
        more.addAction("Changer de dossier pour Ma bibliothèque…", self.choose_folder)
        more.addAction("Actualiser Ma bibliothèque", self.rescan)
        self.more_button.setMenu(more)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)
        top.addWidget(self.category_combo, 1)
        top.addWidget(self.count_label)
        top.addWidget(self.online_button)
        bottom = QHBoxLayout()
        bottom.setContentsMargins(0, 0, 0, 0)
        bottom.setSpacing(4)
        bottom.addWidget(self.add_button)
        bottom.addWidget(self.folder_button)
        bottom.addWidget(self.effect_combo, 1)
        bottom.addWidget(self.more_button)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(6)
        layout.addWidget(self.search_edit)
        layout.addLayout(top)
        self.stack = QStackedWidget()
        self.stack.addWidget(self.list)
        self.stack.addWidget(self.online)
        layout.addWidget(self.stack, 1)
        self.bottom_bar = QWidget()
        self.bottom_bar.setLayout(bottom)
        layout.addWidget(self.bottom_bar)
        self.setAcceptDrops(True)

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(120)
        self._search_timer.timeout.connect(self.refresh)
        self._watch_timer = QTimer(self)
        self._watch_timer.setSingleShot(True)
        self._watch_timer.setInterval(900)
        self._watch_timer.timeout.connect(self.rescan)
        self._watcher = QFileSystemWatcher(self)
        self._watcher.directoryChanged.connect(lambda _path: self._watch_timer.start())

        self._online_timer = QTimer(self)
        self._online_timer.setSingleShot(True)
        self._online_timer.setInterval(800)
        self._online_timer.timeout.connect(lambda: self.online.search(self.search_edit.text()))
        self.search_edit.textChanged.connect(self._text_changed)
        self.search_edit.returnPressed.connect(self._return_pressed)
        self.online_button.toggled.connect(self.set_online)
        self.online.filesAddRequested.connect(self.filesAddRequested)
        self.online.statusMessage.connect(self.statusMessage)
        self.category_combo.currentIndexChanged.connect(self._category_changed)
        self.list.starClicked.connect(self._toggle_favorite_item)
        self.list.playClicked.connect(self._toggle_play_item)
        self.list.itemDoubleClicked.connect(lambda item: self._add_ids([self._id(item)]))
        self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._context_menu)
        self.add_button.clicked.connect(self.add_files_dialog)
        self.folder_button.clicked.connect(self.open_folder)
        self._scanned.connect(self._on_scanned, Qt.ConnectionType.QueuedConnection)
        self.refresh()

    # -- en ligne (V0.18.13) ---------------------------------------------------

    @property
    def online_mode(self) -> bool:
        return self.online_button.isChecked()

    def set_online(self, enabled: bool) -> None:
        if self.online_button.isChecked() != bool(enabled):
            self.online_button.setChecked(bool(enabled))     # rappelle set_online
            return
        self.stop_preview()
        self.stack.setCurrentWidget(self.online if enabled else self.list)
        self.category_combo.setEnabled(not enabled)
        self.count_label.setVisible(not enabled)
        self.bottom_bar.setVisible(not enabled)
        self.search_edit.setPlaceholderText(
            "Chercher en ligne (applaudissements, whoosh, lofi…) puis Entrée" if enabled
            else "Chercher un son (whoosh, boum, fail…)")
        if enabled and self.search_edit.text().strip():
            self.online.search(self.search_edit.text())
        self.search_edit.setFocus(Qt.FocusReason.OtherFocusReason)

    def _text_changed(self, _text: str) -> None:
        if self.online_mode:
            self._online_timer.start()
        else:
            self._search_timer.start()

    def _return_pressed(self) -> None:
        if not self.online_mode:
            self._add_selection()
            return
        self._online_timer.stop()
        from cuvio.ui.online_sounds_widget import english_query

        text = self.search_edit.text()
        if self.online.sounds and english_query(text) == self.online.last_query:
            self.online.add_current()
        else:
            self.online.search(text, force=True)

    # -- données ----------------------------------------------------------------

    def set_preview_player(self, player) -> None:
        self.preview = player
        player.playingChanged.connect(self._playing_changed)
        player.unavailable.connect(self.statusMessage)

    def category_label(self, entry: SoundEntry) -> str:
        if not entry.is_pack:
            return "Ma bibliothèque" + (f" › {entry.folder.replace('/', ' › ')}" if entry.folder else "")
        return self._categories.get(entry.category, entry.category)

    def is_favorite(self, entry: SoundEntry) -> bool:
        return entry.id in self._favorites

    def entry_for_index(self, index) -> SoundEntry | None:
        return self._entries.get(str(index.data(Qt.ItemDataRole.UserRole)))

    @staticmethod
    def _id(item) -> str:
        return str(item.data(Qt.ItemDataRole.UserRole)) if item is not None else ""

    def thumbnail(self, entry: SoundEntry):
        """V0.17.4 : vignette d'une vidéo (gardée en mémoire), ``None`` sans."""

        if not entry.thumb:
            return None
        cache = self.__dict__.setdefault("_thumbs", {})
        pixmap = cache.get(entry.thumb)
        if pixmap is None:
            pixmap = QPixmap(entry.thumb)
            if pixmap.isNull():
                pixmap = False
            cache[entry.thumb] = pixmap
            if len(cache) > 800:
                cache.pop(next(iter(cache)))
        return pixmap or None

    def current_effect(self) -> str:
        """V0.17.3 : effet posé avec le son (« » = aucun)."""

        return str(self.effect_combo.currentData() or "")

    def current_category(self) -> str:
        return str(self.category_combo.currentData() or CATEGORY_ALL)

    def refresh(self) -> None:
        self._favorites = self.library.favorites()
        category = self.current_category()
        results = self.library.search(self.search_edit.text(), category)
        self._entries = {entry.id: entry for entry in results}
        selected = {self._id(item) for item in self.list.selectedItems()}
        self.list.setUpdatesEnabled(False)
        self.list.clear()
        for entry in results:
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, entry.id)
            item.setToolTip(self._tooltip(entry))
            self.list.addItem(item)
            if entry.id in selected:
                item.setSelected(True)
        self.list.setUpdatesEnabled(True)
        total = len(results)
        self.count_label.setText(f"{total} son{'s' if total > 1 else ''}" if total else "")
        self._update_empty(category, total)

    def _tooltip(self, entry: SoundEntry) -> str:
        if entry.kind == "video" and entry.thumb:
            from html import escape

            return (f"<b>{escape(entry.title)}</b><br>{escape(self.category_label(entry))} · "
                    f"{escape(entry.duration_label)}<br><img src='{escape(entry.thumb)}' "
                    "width='240'><br>Clic : écouter · double-clic ou glisser : ajouter à la timeline.")
        lines = [entry.title, f"{self.category_label(entry)} · {entry.duration_label}"]
        if entry.is_pack and entry.id.startswith("pack:meme-"):
            lines.append("Pack Cuvio — mème courant du web")
        elif entry.is_pack:
            lines.append("Pack Cuvio — libre de droits (CC0)")
        else:
            lines.append(str(entry.path))
        lines.append("Clic : écouter · double-clic ou glisser : ajouter à la timeline.")
        return "\n".join(lines)

    def _update_empty(self, category: str, total: int) -> None:
        if total:
            self.empty_label.hide()
            return
        if self.search_edit.text().strip():
            text = ("Aucun son ne correspond. Essaie un autre mot (en français ou en anglais),"
                    "\nou clique sur « 🌐 En ligne » pour chercher sur Freesound et Openverse.")
        elif category == CATEGORY_FAVORITES:
            text = "Pas encore de favoris : clique sur l’étoile ☆ d’un son pour le garder ici."
        elif category.startswith(CATEGORY_USER):
            if self._scanning:
                text = "Lecture de Ma bibliothèque…"
            else:
                text = ("Ma bibliothèque est vide.\n\nGlisse ici tes sons et tes petits clips "
                        "(mp3, wav, mp4…) : ils sont copiés dans\n"
                        f"{self.library.user_folder}.\nLes sous-dossiers servent de catégories.")
        else:
            text = "Aucun son."
        self.empty_label.setText(text)
        self.empty_label.setGeometry(self.list.viewport().rect())
        self.empty_label.show()
        self.empty_label.raise_()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt
        super().resizeEvent(event)
        self.empty_label.setGeometry(self.list.viewport().rect())

    def _category_changed(self) -> None:
        self._settings.setValue(SETTING_CATEGORY, self.current_category())
        self.refresh()

    # -- Ma bibliothèque ---------------------------------------------------------

    def showEvent(self, event) -> None:  # noqa: N802 - Qt
        super().showEvent(event)
        if not self._scanned_once:
            self._scanned_once = True
            QTimer.singleShot(0, self.rescan)

    def rescan(self) -> None:
        """Relit Ma bibliothèque dans un fil de fond."""

        self._scan_generation += 1
        generation = self._scan_generation
        self._scanning = True
        library = self.library

        def work() -> None:
            try:
                entries = library.scan_user(
                    should_stop=lambda: generation != self._scan_generation)
            except Exception:  # noqa: BLE001 - dossier illisible : liste vide
                entries = []
            try:
                self._scanned.emit(generation, entries)
            except RuntimeError:
                pass

        threading.Thread(target=work, name="CuvioSoundScan", daemon=True).start()

    def _on_scanned(self, generation: int, entries) -> None:
        if generation != self._scan_generation:
            return
        self._scanning = False
        self._watch_folders()
        self._update_folder_categories()
        self.refresh()

    def _update_folder_categories(self) -> None:
        """V0.17.1 : les dossiers de Ma bibliothèque deviennent des catégories."""

        combo = self.category_combo
        current = self.current_category()
        wanted = [f"{CATEGORY_USER}:{folder}" for folder in self.library.user_folders()]
        existing = [str(combo.itemData(i)) for i in range(combo.count())
                    if str(combo.itemData(i) or "").startswith(CATEGORY_USER + ":")]
        if existing == wanted:
            return
        combo.blockSignals(True)
        for i in reversed(range(combo.count())):
            if str(combo.itemData(i) or "").startswith(CATEGORY_USER + ":"):
                combo.removeItem(i)
        at = combo.findData(CATEGORY_USER) + 1
        for offset, data in enumerate(wanted):
            combo.insertItem(at + offset, "   › " + data.split(":", 1)[1].replace("/", " › "), data)
        index = combo.findData(current)
        if index < 0:
            index = combo.findData(str(self._settings.value(SETTING_CATEGORY, CATEGORY_ALL)))
        combo.setCurrentIndex(max(0, index))
        combo.blockSignals(False)

    def _watch_folders(self) -> None:
        current = set(self._watcher.directories())
        wanted = set()
        root = self.library.user_folder
        if root.is_dir():
            wanted.add(str(root))
            for entry in self.library.user_entries():
                wanted.add(str(entry.path.parent))
        if current - wanted:
            self._watcher.removePaths(sorted(current - wanted))
        if wanted - current:
            self._watcher.addPaths(sorted(wanted - current))

    def add_files(self, paths: list[str]) -> int:
        try:
            added = self.library.add_files(paths)
        except OSError as exc:
            self.statusMessage.emit(f"Copie impossible : {exc}")
            return 0
        if added:
            self.statusMessage.emit(
                f"{len(added)} fichier(s) ajouté(s) à Ma bibliothèque.")
            index = self.category_combo.findData(CATEGORY_USER)
            if index >= 0 and self.current_category() not in (CATEGORY_USER, CATEGORY_ALL):
                self.category_combo.setCurrentIndex(index)
            self.rescan()
        else:
            self.statusMessage.emit("Aucun fichier son ou vidéo à ajouter.")
        return len(added)

    def add_files_dialog(self) -> None:
        patterns = " ".join(f"*{ext}" for ext in sorted(LIBRARY_EXTENSIONS))
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Ajouter à Ma bibliothèque", "",
            f"Sons et clips ({patterns});;Tous les fichiers (*.*)")
        if paths:
            self.add_files(paths)

    def open_folder(self) -> None:
        try:
            folder = self.library.ensure_user_folder()
        except OSError as exc:
            self.statusMessage.emit(f"Dossier impossible à créer : {exc}")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def choose_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, "Dossier de Ma bibliothèque", str(self.library.user_folder))
        if not folder:
            return
        self.library.set_user_folder(Path(folder))
        self._settings.setValue(SETTING_FOLDER, folder)
        self.statusMessage.emit(f"Ma bibliothèque : {folder}")
        self.rescan()

    # -- glisser des fichiers depuis l'Explorateur --------------------------------

    @staticmethod
    def _dropped_files(mime) -> list[str]:
        if not mime.hasUrls():
            return []
        return [url.toLocalFile() for url in mime.urls()
                if url.isLocalFile() and kind_of(Path(url.toLocalFile())) is not None]

    def dragEnterEvent(self, event) -> None:  # noqa: N802 - Qt
        if self._dropped_files(event.mimeData()) and not event.mimeData().hasFormat(SOUND_MIME_TYPE):
            event.acceptProposedAction()
            return
        event.ignore()

    def dragMoveEvent(self, event) -> None:  # noqa: N802 - Qt
        self.dragEnterEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802 - Qt
        files = self._dropped_files(event.mimeData())
        if not files:
            event.ignore()
            return
        event.acceptProposedAction()
        self.add_files(files)

    # -- écoute -----------------------------------------------------------------

    def play(self, entry: SoundEntry) -> None:
        if self.preview is None:
            return
        if self.preview.current_path == str(entry.path):
            return
        self.preview.play(str(entry.path))

    def _toggle_play_item(self, item) -> None:
        entry = self._entries.get(self._id(item))
        if entry is None or self.preview is None or entry.kind == "image":
            return
        if self.preview.current_path == str(entry.path):
            self.preview.stop()
        else:
            self.preview.play(str(entry.path))

    def _playing_changed(self, path: str) -> None:
        self.playing_path = str(path or "")
        self.list.viewport().update()

    def stop_preview(self) -> None:
        if self.preview is not None:
            self.preview.stop()

    # -- actions ----------------------------------------------------------------

    def selected_ids(self) -> list[str]:
        return [self._id(item) for item in sorted(self.list.selectedItems(), key=self.list.row)]

    def _add_selection(self) -> None:
        ids = self.selected_ids()
        if not ids and self.list.count():
            ids = [self._id(self.list.item(0))]
        self._add_ids(ids)

    def _add_ids(self, ids: list[str]) -> None:
        ids = [i for i in ids if i]
        if ids:
            self.stop_preview()
            self.addRequested.emit(ids)

    def _add_with_effect(self, entry_id: str, effect: str) -> None:
        self.stop_preview()
        self.effectAddRequested.emit(entry_id, effect)

    def _toggle_favorite_item(self, item) -> None:
        entry_id = self._id(item)
        if not entry_id:
            return
        value = entry_id not in self._favorites
        self.library.set_favorite(entry_id, value)
        self._favorites = self.library.favorites()
        if self.current_category() == CATEGORY_FAVORITES and not value:
            self.refresh()
        else:
            self.list.viewport().update()

    def _context_menu(self, point: QPoint) -> None:
        item = self.list.itemAt(point)
        if item is None:
            return
        if not item.isSelected():
            self.list.clearSelection()
            item.setSelected(True)
        entry = self._entries.get(self._id(item))
        if entry is None:
            return
        menu = QMenu(self)
        menu.addAction("Ajouter à la timeline (tête de lecture)",
                       lambda: self._add_ids(self.selected_ids()))
        if entry.kind != "image":
            menu.addAction("Écouter", lambda: self._toggle_play_item(item))
        if entry.kind == "audio":
            from cuvio.core.effect_recipes import RECIPES

            effects = menu.addMenu("Poser avec un effet")
            for key in self.effect_keys:
                action = effects.addAction(RECIPES[key].label,
                                           lambda k=key, i=entry.id: self._add_with_effect(i, k))
                action.setToolTip(RECIPES[key].description)
            effects.setToolTipsVisible(True)
        favorite = entry.id in self._favorites
        menu.addAction("Retirer des favoris" if favorite else "Ajouter aux favoris",
                       lambda: self._toggle_favorite_item(item))
        menu.addSeparator()
        menu.addAction("Afficher dans le dossier", lambda: reveal_in_folder(entry.path))
        if not entry.is_pack:
            menu.addAction("Mettre à la corbeille", lambda: self._trash(entry))
        menu.exec(self.list.viewport().mapToGlobal(point))

    def _trash(self, entry: SoundEntry) -> None:
        self.stop_preview()
        if QFile.moveToTrash(str(entry.path)):
            self.statusMessage.emit(f"{entry.title} : mis à la corbeille.")
        else:
            self.statusMessage.emit(f"{entry.title} : impossible de le mettre à la corbeille.")
        self.rescan()

    def focus_search(self) -> None:
        self.search_edit.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.search_edit.selectAll()


def reveal_in_folder(path: Path) -> None:
    path = Path(path)
    if sys.platform.startswith("win") and path.exists():
        QProcess.startDetached("explorer", ["/select,", str(path)])
        return
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))


__all__ = ["SoundLibraryWidget", "reveal_in_folder"]
