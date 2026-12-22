from __future__ import annotations

from PySide6.QtCore import QEvent, QItemSelectionModel, QMimeData, QPoint, QPointF, QSize, Qt, QThreadPool, Signal
from PySide6.QtGui import QColor, QCursor, QDrag, QIcon, QMouseEvent, QPainter, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDoubleSpinBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from cuvio.core.models import MediaAsset
from cuvio.core.timecode import format_time
from cuvio.services.thumbnail_service import ThumbnailService
from cuvio.ui.thumbnail_loader import ThumbnailTask

MEDIA_MIME_TYPE = "application/x-cuvio-media-id"


def media_ids_from_mime(payload: bytes) -> list[str]:
    """V0.13.2 : un ou plusieurs médias glissés (un identifiant par ligne)."""

    text = bytes(payload).decode("utf-8")
    return [line.strip() for line in text.splitlines() if line.strip()]


class MediaListWidget(QListWidget):
    """Compact media bin with an explicit, reliable drag-to-timeline gesture."""

    # V0.13.11 : Suppr retire les médias choisis de la bibliothèque.
    deleteRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._drag_start_position: QPoint | None = None
        # V0.14.1 : menu clic droit lu depuis le registre de commandes.
        self.command_center = None

    def contextMenuEvent(self, event) -> None:  # noqa: D401 - Qt
        center = self.command_center
        if center is None:
            super().contextMenuEvent(event)
            return
        item = self.itemAt(event.pos())
        if item is not None and not item.isSelected():
            self.clearSelection()
            item.setSelected(True)
            self.setCurrentItem(item, QItemSelectionModel.SelectionFlag.NoUpdate)
        menu = center.context_menu("media", self)
        if menu is None:
            return
        center.show_menu(menu, event.globalPos())

    def event(self, event) -> bool:  # noqa: D401 - Qt
        if (
            event.type() == QEvent.Type.ShortcutOverride
            and event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace)
            and self.selectedItems()
        ):
            # Suppr appartient à la liste, pas au raccourci « supprimer le clip ».
            event.accept()
            return True
        return super().event(event)

    def keyPressEvent(self, event) -> None:  # noqa: D401 - Qt
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) and self.selectedItems():
            event.accept()
            self.deleteRequested.emit()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            item = self.itemAt(event.position().toPoint())
            if item is not None:
                # V0.13.2 : plus de setCurrentItem ici (il annulait la
                # sélection multiple : Ctrl/Maj + clic, Ctrl+A).
                self._drag_start_position = event.position().toPoint()
            else:
                self._drag_start_position = None
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pressed = bool(event.buttons() & Qt.MouseButton.LeftButton) and bool(
            QApplication.mouseButtons() & Qt.MouseButton.LeftButton)
        if not pressed and self.state() in (
            QAbstractItemView.State.DragSelectingState,
            QAbstractItemView.State.DraggingState,
        ):
            # V0.13.6 : bouton relâché hors de la liste (glisser vers la
            # timeline) : le rectangle de sélection suivait la souris.
            self._end_rubber_band(event.position())
        if (
            self._drag_start_position is not None
            and event.buttons() & Qt.MouseButton.LeftButton
            and (event.position().toPoint() - self._drag_start_position).manhattanLength()
            >= QApplication.startDragDistance()
        ):
            # Reset first so Qt cannot start the same drag twice while the native
            # drag loop is running. This makes click-hold-drag work even in IconMode.
            self._drag_start_position = None
            self.startDrag(Qt.DropAction.CopyAction)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_start_position = None
        super().mouseReleaseEvent(event)

    def ordered_selection(self) -> list[QListWidgetItem]:
        """Médias sélectionnés, dans l'ordre de la liste."""

        return sorted(self.selectedItems(), key=self.row)

    def startDrag(self, supported_actions: Qt.DropAction) -> None:
        item = self.currentItem()
        if item is None:
            return
        selected = self.ordered_selection()
        if item not in selected:
            selected = [item]
        media_ids = [str(entry.data(Qt.ItemDataRole.UserRole)) for entry in selected]
        mime_data = QMimeData()
        mime_data.setData(MEDIA_MIME_TYPE, "\n".join(media_ids).encode("utf-8"))
        drag = QDrag(self)
        drag.setMimeData(mime_data)
        icon = item.icon()
        if not icon.isNull():
            preview = icon.pixmap(self.iconSize())
            drag.setPixmap(preview)
            drag.setHotSpot(QPoint(preview.width() // 2, preview.height() // 2))
        drag.exec(Qt.DropAction.CopyAction)
        # V0.13.6 : le relâchement est parti à la timeline ; la liste croyait
        # le bouton toujours enfoncé et dessinait un rectangle de sélection
        # derrière la souris.
        self._end_rubber_band(self.viewport().mapFromGlobal(QCursor.pos()).toPointF())

    def _end_rubber_band(self, position) -> None:
        self._drag_start_position = None
        release = QMouseEvent(
            QEvent.Type.MouseButtonRelease, QPointF(position),
            QPointF(self.viewport().mapToGlobal(QPointF(position).toPoint())),
            Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
        selection = list(self.selectedItems())
        current = self.currentItem()
        super().mouseReleaseEvent(release)
        self.setState(QAbstractItemView.State.NoState)
        # Le relâchement simulé ne doit pas changer la sélection.
        if set(map(id, self.selectedItems())) != set(map(id, selection)):
            self.clearSelection()
            for item in selection:
                item.setSelected(True)
            if current is not None:
                self.setCurrentItem(current, QItemSelectionModel.SelectionFlag.NoUpdate)
        self.viewport().update()


class MediaLibraryWidget(QWidget):
    importRequested = Signal()
    addRequested = Signal(str)
    # V0.13.2 : plusieurs médias sélectionnés ajoutés d'un coup.
    addManyRequested = Signal(list)
    imageDurationChanged = Signal(float)
    # V0.13.11 : médias choisis, à retirer de la bibliothèque (Suppr).
    removeRequested = Signal(list)
    # V0.14.3 : bandeau « N média(s) manquant(s) — Retrouver… ».
    relinkRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumWidth(150)
        self.thumbnail_service = ThumbnailService()
        self._thumbnail_pool = QThreadPool(self)
        self._thumbnail_pool.setMaxThreadCount(2)
        self._thumbnail_tasks: dict[tuple[str, str], ThumbnailTask] = {}
        self._thumbnail_keys: dict[str, str] = {}
        self._assets: dict[str, MediaAsset] = {}
        self._items_by_id = {}
        self._placeholder_icons = {}
        self.search = QLineEdit()
        self.search.setObjectName("mediaSearch")
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("Rechercher un média…")
        self.search.setAccessibleName("Rechercher un média")
        self.search.textChanged.connect(self._filter_media)
        self.search.hide()

        title = QLabel("Médias")
        title.setStyleSheet("font-size: 9pt; font-weight: 650;")
        self.import_button = QPushButton("Importer")
        self.import_button.setProperty("accent", True)
        self.import_button.clicked.connect(self.importRequested)

        header = QHBoxLayout()
        header.addWidget(title)
        header.addStretch(1)
        header.addWidget(self.import_button)

        self.list_widget = MediaListWidget()
        # V0.13.2 : Ctrl + clic, Maj + clic, Ctrl+A ou cadre de sélection.
        self.list_widget.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        self.list_widget.setDragEnabled(True)
        self.list_widget.setDragDropMode(QListWidget.DragDropMode.DragOnly)
        self.list_widget.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.list_widget.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_widget.setMinimumWidth(0)
        self.list_widget.setViewMode(QListView.ViewMode.IconMode)
        self.list_widget.setMovement(QListView.Movement.Static)
        self.list_widget.setResizeMode(QListView.ResizeMode.Adjust)
        self.list_widget.setWrapping(True)
        self.list_widget.setWordWrap(True)
        self.list_widget.setSpacing(6)
        self.list_widget.setUniformItemSizes(True)
        self.list_widget.setStyleSheet(
            "QListWidget{background:#13101b;border:1px solid #2d283b;border-radius:6px;}"
            "QListWidget::item{border:1px solid #2d283c;border-radius:7px;padding:4px;"
            "background:#1a1725;color:#d9e1ef;}"
            "QListWidget::item:selected{background:#50249b;border-color:#935eef;color:white;}"
        )
        self.list_widget.itemDoubleClicked.connect(self._add_item)
        self.list_widget.deleteRequested.connect(
            lambda: self.removeRequested.emit(self.selected_media_ids))

        self.empty_label = QLabel("Importez une vidéo, une image ou un son pour commencer.")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setWordWrap(True)
        self.empty_label.setStyleSheet("color: #7f899b; padding: 18px;")

        self.add_button = QPushButton("+ Ajouter au montage")
        self.add_button.setEnabled(False)
        self.add_button.setToolTip(
            "Plusieurs médias : Ctrl + clic, Maj + clic ou Ctrl+A, puis Ajouter "
            "ou glisser la sélection dans la timeline (posés à la suite). "
            "Suppr retire les médias choisis de la bibliothèque."
        )
        self.add_button.clicked.connect(self._add_selected)
        self.list_widget.itemSelectionChanged.connect(self._selection_changed)

        self.image_duration_label = QLabel("Durée des images")
        self.image_duration_input = QDoubleSpinBox()
        self.image_duration_input.setRange(0.04, 3600.0)
        self.image_duration_input.setDecimals(2)
        self.image_duration_input.setSingleStep(0.5)
        self.image_duration_input.setValue(5.0)
        self.image_duration_input.setSuffix(" s")
        self.image_duration_input.setToolTip(
            "Durée initiale des images ajoutées ensuite à la timeline"
        )
        self.image_duration_input.valueChanged.connect(self.imageDurationChanged)
        duration_row = QHBoxLayout()
        duration_row.addWidget(self.image_duration_label)
        duration_row.addWidget(self.image_duration_input, 1)
        self._duration_row = duration_row

        self.missing_banner = QPushButton("")
        self.missing_banner.setObjectName("missingMediaBanner")
        self.missing_banner.setCursor(Qt.CursorShape.PointingHandCursor)
        self.missing_banner.setToolTip(
            "Des fichiers ont été déplacés ou renommés. Choisis le dossier où ils sont "
            "maintenant : Cuvio les retrouve d’un coup (nom + empreinte du fichier)."
        )
        self.missing_banner.setStyleSheet(
            "QPushButton#missingMediaBanner{text-align:left;padding:6px 9px;border-radius:6px;"
            "background:#3a2f12;border:1px solid #8a6a1f;color:#f5c76b;font-weight:650;}"
            "QPushButton#missingMediaBanner:hover{background:#4a3c16;}"
        )
        self.missing_banner.clicked.connect(self.relinkRequested)
        self.missing_banner.setVisible(False)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 5, 6, 5)
        layout.addLayout(header)
        layout.addWidget(self.search)
        layout.addWidget(self.missing_banner)
        layout.addWidget(self.empty_label)
        layout.addWidget(self.list_widget, 1)
        layout.addLayout(duration_row)
        layout.addWidget(self.add_button)
        self._show_image_duration(False)
        self._update_thumbnail_geometry()

    @property
    def selected_media_id(self) -> str | None:
        ids = self.selected_media_ids
        if ids:
            return ids[0]
        item = self.list_widget.currentItem()
        return str(item.data(Qt.ItemDataRole.UserRole)) if item and not item.isHidden() else None

    def set_command_center(self, center) -> None:
        self.list_widget.command_center = center

    @property
    def selected_media_ids(self) -> list[str]:
        return [
            str(item.data(Qt.ItemDataRole.UserRole))
            for item in self.list_widget.ordered_selection()
        ]

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_thumbnail_geometry()

    def _update_thumbnail_geometry(self) -> None:
        # Premiere-like compact cards: use two columns as soon as the media bin
        # is wide enough instead of stretching one giant thumbnail per row.
        viewport_width = max(120, self.list_widget.viewport().width())
        spacing = max(4, self.list_widget.spacing())
        target_card_width = 86
        columns = max(1, int((viewport_width + spacing) // (target_card_width + spacing)))
        columns = min(columns, 4)
        card_width = max(76, int((viewport_width - spacing * (columns - 1) - 4) / columns))
        icon_width = max(66, card_width - 10)
        icon_height = max(38, round(icon_width * 9 / 16))
        self.list_widget.setIconSize(QSize(icon_width, icon_height))
        self.list_widget.setGridSize(QSize(card_width, icon_height + 48))

    def set_media(self, media: dict[str, MediaAsset]) -> None:
        selected = self.selected_media_id
        # V1.13.0 : la liste est reconstruite à chaque changement du projet (aperçus
        # 4K prêts, médias retrouvés…) ; avant, seule UNE sélection survivait et
        # glisser « les 4 médias » n'en posait qu'un.
        selected_all = set(self.selected_media_ids)
        self._assets = dict(media)
        self._items_by_id.clear()
        self.list_widget.clear()
        online = {asset.id: asset.is_online for asset in media.values()}
        missing = len(online) - sum(online.values())
        self.missing_banner.setVisible(missing > 0)
        if missing:
            self.missing_banner.setText(
                f"⚠ {missing} média(s) manquant(s) — Retrouver…")
        for asset in media.values():
            state = "" if online[asset.id] else "  • MANQUANT"
            if asset.is_image:
                details = f"IMAGE • {asset.width}×{asset.height}"
            elif asset.has_video:
                details = f"{format_time(asset.duration_us)} • {asset.width}×{asset.height}"
            else:
                details = f"{format_time(asset.duration_us)} • AUDIO"
            text = f"{asset.filename}{state}\n{details}"
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, asset.id)
            item.setData(Qt.ItemDataRole.UserRole + 1, asset.is_image)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsDragEnabled)
            tooltip = [asset.source_path]
            if asset.has_video:
                tooltip.append(f"{asset.width} × {asset.height}")
            if asset.is_image and (
                max(asset.width, asset.height) >= 3840
                or asset.width * asset.height >= 8_000_000
            ):
                tooltip.append(
                    "Grande image : Cuvio optimise automatiquement sa taille de travail "
                    "pour limiter la mémoire sans modifier le fichier source."
                )
            item.setToolTip("\n".join(tooltip))
            item.setTextAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
            self._items_by_id[asset.id] = item
            item.setIcon(self._placeholder_icon(asset, online[asset.id]))
            if asset.is_image:
                item.setBackground(QColor("#332b18"))
                item.setForeground(QColor("#ffe0a3"))
            if not online[asset.id]:
                item.setForeground(Qt.GlobalColor.red)
            self.list_widget.addItem(item)
            if asset.id == selected:
                self.list_widget.setCurrentItem(item)
        if len(selected_all) > 1:
            for media_id in selected_all:
                kept = self._items_by_id.get(media_id)
                if kept is not None:
                    kept.setSelected(True)
        self.search.setVisible(len(media) > 1)
        if len(media) <= 1:
            self.search.clear()
        self._filter_media(self.search.text())
        self.add_button.setEnabled(self.selected_media_id is not None)
        self._selection_changed()
        self._update_thumbnail_geometry()
        self._request_thumbnails(online)

    def _filter_media(self, text: str) -> None:
        query = text.casefold().strip()
        visible = 0
        for key, item in self._items_by_id.items():
            hide = query not in self._assets[key].filename.casefold()
            if hide and item.isSelected():
                item.setSelected(False)
            item.setHidden(hide)
            visible += int(not hide)
        self.empty_label.setText("Aucun média trouvé." if query else
                                 "Importez une vidéo, une image ou un son pour commencer.")
        self.empty_label.setVisible(not visible)
        self.list_widget.setVisible(bool(visible))

    def _request_thumbnails(self, online=None) -> None:
        active_ids = set(self._assets)
        for media_id in list(self._thumbnail_keys):
            if media_id not in active_ids:
                self._thumbnail_keys.pop(media_id, None)
        for asset in self._assets.values():
            if not asset.has_video or not (online[asset.id] if online is not None else asset.is_online):
                continue
            cache_key = self.thumbnail_service.cache_key(asset, None)
            self._thumbnail_keys[asset.id] = cache_key
            cached = self.thumbnail_service.cached_key_path(cache_key)
            if cached is not None:
                self._apply_thumbnail(asset.id, cache_key, str(cached))
                continue
            request_id = (asset.id, cache_key)
            if request_id in self._thumbnail_tasks:
                continue
            task = ThumbnailTask(self.thumbnail_service, request_id, asset, None)
            task.signals.finished.connect(self._thumbnail_ready)
            self._thumbnail_tasks[request_id] = task
            self._thumbnail_pool.start(task)

    def _thumbnail_ready(self, request_id: object, path: str) -> None:
        try:
            media_id, cache_key = request_id  # type: ignore[misc]
        except (TypeError, ValueError):
            return
        self._thumbnail_tasks.pop((str(media_id), str(cache_key)), None)
        self._apply_thumbnail(str(media_id), str(cache_key), path)

    def _apply_thumbnail(self, media_id: str, cache_key: str, path: str) -> None:
        if self._thumbnail_keys.get(media_id) != cache_key or not path:
            return
        pixmap = QPixmap(path)
        if pixmap.isNull():
            return
        item = self._items_by_id.get(media_id)
        if item is not None:
            item.setIcon(QIcon(pixmap))

    def _placeholder_icon(self, asset: MediaAsset, online=None) -> QIcon:
        if online is None:
            online = asset.is_online
        key = (online, asset.is_image, asset.has_video)
        if key in self._placeholder_icons:
            return self._placeholder_icons[key]
        pixmap = QPixmap(QSize(320, 180))
        if not online:
            background = QColor("#341b21")
            label = "MANQUANT"
        elif asset.is_image:
            background = QColor("#49371b")
            label = "IMAGE"
        elif asset.has_video:
            background = QColor("#1a2b49")
            label = "VIDÉO"
        else:
            background = QColor("#17362f")
            label = "AUDIO"
        pixmap.fill(background)
        painter = QPainter(pixmap)
        painter.setPen(QColor("#d6dfef"))
        font = painter.font()
        font.setBold(True)
        font.setPointSize(13)
        painter.setFont(font)
        painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, label)
        painter.end()
        self._placeholder_icons[key] = QIcon(pixmap)
        return self._placeholder_icons[key]

    def _selection_changed(self) -> None:
        selected = self.list_widget.ordered_selection()
        self.add_button.setEnabled(bool(selected))
        self.add_button.setText(
            f"+ Ajouter les {len(selected)} médias au montage"
            if len(selected) > 1 else "+ Ajouter au montage"
        )
        self._show_image_duration(
            any(item.data(Qt.ItemDataRole.UserRole + 1) for item in selected)
        )

    def _show_image_duration(self, visible: bool) -> None:
        self.image_duration_label.setVisible(visible)
        self.image_duration_input.setVisible(visible)

    def _add_selected(self) -> None:
        media_ids = self.selected_media_ids
        if len(media_ids) > 1:
            self.addManyRequested.emit(media_ids)
        elif media_ids:
            self.addRequested.emit(media_ids[0])

    def _add_item(self, item: QListWidgetItem) -> None:
        self.addRequested.emit(str(item.data(Qt.ItemDataRole.UserRole)))
