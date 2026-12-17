from __future__ import annotations

from math import pi

from PySide6.QtCore import QMimeData, QObject, QPoint, QSettings, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QDrag, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from cuvio.core.transition_library import (
    CATEGORIES,
    TransitionLibraryFamily,
    TransitionLibraryItem,
    library_families,
    library_items,
)
from cuvio.core.transitions import TRANSITION_MIME_TYPE


SPRITE_FRAMES = 12
_SPRITES: dict[str, QPixmap | None] = {}


def transition_sprite(kind: str) -> QPixmap | None:
    """V0.20 : bande de 12 images calculée par FFmpeg (même rendu que la
    timeline), dans resources/transition_previews/<kind>.jpg."""

    kind = str(kind)
    if kind not in _SPRITES:
        from cuvio.services.bundled_fonts import resource_root

        path = resource_root() / "transition_previews" / f"{kind}.jpg"
        pixmap = QPixmap(str(path)) if path.is_file() else QPixmap()
        _SPRITES[kind] = None if pixmap.isNull() else pixmap
    return _SPRITES[kind]


class TransitionPreview(QFrame):
    """Small animated visual hint; it never touches timeline playback state."""

    activated = Signal()

    def __init__(
        self,
        item: TransitionLibraryItem,
        parent=None,
        *,
        preview_height: int = 74,
    ) -> None:
        super().__init__(parent)
        self.item = item
        self._phase = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(42)
        self._timer.timeout.connect(self._tick)
        self.setMinimumHeight(max(70, int(preview_height)))
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def _tick(self) -> None:
        self._phase = (self._phase + 0.045) % 1.0
        self.update()

    def enterEvent(self, event) -> None:
        self._phase = 0.0
        self._timer.start()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._timer.stop()
        self._phase = 0.0
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            if self._timer.isActive():
                self._timer.stop()
            else:
                self._timer.start()
            self.activated.emit()
        super().mousePressEvent(event)

    def play(self) -> None:
        self._timer.start()

    def stop(self) -> None:
        self._timer.stop()

    def paintEvent(self, event) -> None:
        del event
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        r = self.rect().adjusted(1, 1, -1, -1)
        p.fillRect(r, QColor("#13101d"))
        sprite = transition_sprite(self.item.kind)
        if sprite is not None:
            # au repos : l'image du milieu (on voit l'effet) ; au survol : animé
            if self._timer.isActive():
                index = min(SPRITE_FRAMES - 1, int(self._phase * SPRITE_FRAMES * 1.25))
            else:
                index = SPRITE_FRAMES // 2
            frame_w = sprite.width() // SPRITE_FRAMES
            source = sprite.copy(index * frame_w, 0, frame_w, sprite.height())
            scaled = source.scaled(r.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                   Qt.TransformationMode.SmoothTransformation)
            x = r.left() + (r.width() - scaled.width()) // 2
            y = r.top() + (r.height() - scaled.height()) // 2
            p.drawPixmap(x, y, scaled)
            p.setPen(QPen(QColor("#3b3257"), 1))
            p.drawRect(r)
            p.end()
            return
        t = 0.5 - 0.5 * __import__("math").cos(self._phase * pi)
        a, b = QColor("#59319e"), QColor("#b96b35")
        kind, cat = self.item.kind, self.item.category

        if cat == "Mouvement":
            if "zoom" in kind or "punch" in kind:
                p.fillRect(r, a)
                scale = 0.35 + 0.65 * t
                w, h = int(r.width() * scale), int(r.height() * scale)
                dx, dy = (r.width() - w) // 2, (r.height() - h) // 2
                rr = r.adjusted(dx, dy, -(r.width() - w - dx), -(r.height() - h - dy))
                p.fillRect(rr, b)
            elif "spin" in kind or "spiral" in kind or "shake" in kind:
                p.fillRect(r, a)
                p.save()
                p.translate(r.center())
                angle = 360 * t if "shake" not in kind else 4.5 * __import__("math").sin(t * 12 * pi)
                p.rotate(angle)
                p.translate(-r.center())
                rr = r.adjusted(r.width() // 7, r.height() // 7, -r.width() // 7, -r.height() // 7)
                p.fillRect(rr, b)
                p.restore()
            else:
                vertical = "vertical" in kind
                shift = int((r.height() if vertical else r.width()) * t)
                p.fillRect(r.translated(0, -shift) if vertical else r.translated(-shift, 0), a)
                p.fillRect(
                    r.translated(0, r.height() - shift)
                    if vertical
                    else r.translated(r.width() - shift, 0),
                    b,
                )
        elif cat == "Graphiques":
            p.fillRect(r, a)
            if "radial" in kind or "circular" in kind:
                p.setBrush(b)
                p.setPen(Qt.PenStyle.NoPen)
                rad = int(max(r.width(), r.height()) * t)
                p.drawEllipse(r.center(), rad, rad)
            elif "pixel" in kind:
                cols = 8
                for i in range(cols):
                    local = max(0.0, min(1.0, t * 1.6 - i * 0.08))
                    p.setOpacity(local)
                    x = r.left() + i * r.width() // cols
                    p.fillRect(x, r.top(), r.width() // cols + 1, r.height(), b)
                p.setOpacity(1.0)
            else:
                count = 6
                for i in range(count):
                    left = r.left() + int((i / count) * r.width())
                    width = max(1, r.width() // count + 1)
                    local = max(0.0, min(1.0, t * 1.5 - i * 0.08))
                    rr = r.adjusted(left - r.left(), 0, -(r.right() - (left + width)), 0)
                    p.setOpacity(local)
                    p.fillRect(rr, b)
                p.setOpacity(1.0)
        elif cat in {"Lumière", "Cinéma"}:
            if "shutter" in kind:
                p.fillRect(r, b)
                bar = int(r.height() * (1 - t) / 2)
                p.fillRect(r.left(), r.top(), r.width(), bar, QColor("#060509"))
                p.fillRect(r.left(), r.bottom() - bar + 1, r.width(), bar, QColor("#060509"))
            elif "burn" in kind or "leak" in kind or "flare" in kind:
                p.fillRect(r, a if t < 0.55 else b)
                p.setBrush(QColor("#ff9b4a"))
                p.setPen(Qt.PenStyle.NoPen)
                p.setOpacity(max(0.0, 1 - abs(t - 0.5) * 2.8))
                x = r.left() + int(r.width() * t) - 25
                p.drawEllipse(x, r.top() - 10, 65, r.height() + 20)
                p.setOpacity(1)
            else:
                p.fillRect(r, a if t < 0.5 else b)
                p.setOpacity(max(0.0, 1.0 - abs(t - 0.5) * 4.0))
                p.fillRect(r, QColor("#ffffff" if cat == "Lumière" else "#f0b46d"))
                p.setOpacity(1.0)
        elif cat == "Fun":
            p.fillRect(r, a)
            x = r.left() + int((r.width() + 28) * t) - 18
            p.setBrush(QColor("#f3cc4b"))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(x, r.center().y() - 15, 30, 30)
            if t > 0.55:
                p.setOpacity(min(1.0, (t - 0.55) * 3.0))
                p.fillRect(r, b)
                p.setOpacity(1.0)
        elif cat == "Cuvio Studio":
            p.fillRect(r, a)
            p.setPen(QPen(QColor("#dcb6ff"), 5))
            radius = int(8 + t * max(r.width(), r.height()))
            p.drawEllipse(r.center(), radius, radius)
            if t > 0.5:
                p.setOpacity((t - 0.5) * 2)
                p.fillRect(r, b)
                p.setOpacity(1)
        else:
            p.fillRect(r, a)
            p.setOpacity(t)
            p.fillRect(r, b)
            p.setOpacity(1.0)

        if "blur" in kind or self.item.heavy:
            p.setPen(QPen(QColor(255, 255, 255, 60), 1))
            for dx in (-8, 0, 8):
                p.drawLine(r.left() + 8 + dx, r.center().y(), r.right() - 8 + dx, r.center().y())
        p.setPen(QPen(QColor("#3b3257"), 1))
        p.drawRect(r)
        p.end()


class TransitionVariantCard(QFrame):
    """Concrete transition choice shown only after choosing a family."""

    applyRequested = Signal(str, int)
    configureRequested = Signal(str)
    favoriteChanged = Signal()

    def __init__(self, item: TransitionLibraryItem, duration_provider, parent=None) -> None:
        super().__init__(parent)
        self.item = item
        self._duration_provider = duration_provider
        self._press_pos = QPoint()
        self.setObjectName("transitionLibraryCard")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setToolTip("Cliquez pour appliquer • glissez vers une coupe")

        root = QVBoxLayout(self)
        root.setContentsMargins(7, 7, 7, 7)
        root.setSpacing(5)
        self.preview = TransitionPreview(item, self, preview_height=108)
        self.preview.activated.connect(self._apply)
        root.addWidget(self.preview)

        row = QHBoxLayout()
        self.name = QLabel(item.label)
        self.name.setWordWrap(True)
        row.addWidget(self.name, 1)
        self.favorite = QToolButton()
        self.favorite.setCheckable(True)
        self.favorite.setText("☆")
        self.favorite.setToolTip("Ajouter aux favoris")
        self.favorite.toggled.connect(self._favorite_toggled)
        row.addWidget(self.favorite)
        root.addLayout(row)

        meta = QHBoxLayout()
        duration = item.duration_us if item.duration_us else max(1, int(self._duration_provider()))
        seconds = duration / 1_000_000
        label = QLabel(f"{seconds:.2f} s")
        label.setObjectName("transitionMeta")
        meta.addWidget(label)
        if item.heavy:
            badge = QLabel("LOURDE")
            badge.setObjectName("transitionHeavyBadge")
            badge.setToolTip("Transition plus exigeante à préparer")
            meta.addWidget(badge)
        meta.addStretch(1)
        settings = QToolButton()
        settings.setText("⚙")
        settings.setToolTip("Modifier les réglages")
        settings.clicked.connect(lambda: self.configureRequested.emit(self.item.kind))
        meta.addWidget(settings)
        root.addLayout(meta)
        self._load_favorite()

    def _settings(self) -> QSettings:
        return QSettings("Cuvio", "Cuvio")

    def _load_favorite(self) -> None:
        favs = set(self._settings().value("transitionLibrary/favorites", [], type=list) or [])
        self.favorite.blockSignals(True)
        self.favorite.setChecked(self.item.kind in favs)
        self.favorite.setText("★" if self.favorite.isChecked() else "☆")
        self.favorite.blockSignals(False)

    def _favorite_toggled(self, checked: bool) -> None:
        settings = self._settings()
        favs = set(settings.value("transitionLibrary/favorites", [], type=list) or [])
        (favs.add if checked else favs.discard)(self.item.kind)
        settings.setValue("transitionLibrary/favorites", sorted(favs))
        self.favorite.setText("★" if checked else "☆")
        self.favoriteChanged.emit()

    def _duration_us(self) -> int:
        return self.item.duration_us if self.item.duration_us else max(1, int(self._duration_provider()))

    def _apply(self) -> None:
        self.applyRequested.emit(self.item.kind, self._duration_us())

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.configureRequested.emit(self.item.kind)
        super().mouseDoubleClickEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_pos = event.pos()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if (
            event.buttons() & Qt.MouseButton.LeftButton
            and (event.pos() - self._press_pos).manhattanLength() >= QApplication.startDragDistance()
        ):
            mime = QMimeData()
            mime.setData(
                TRANSITION_MIME_TYPE,
                f"{self.item.kind}|{self._duration_us()}".encode(),
            )
            drag = QDrag(self)
            drag.setMimeData(mime)
            drag.setPixmap(self.grab())
            drag.exec(Qt.DropAction.CopyAction)
            return
        super().mouseMoveEvent(event)


class TransitionFamilyCard(QFrame):
    openRequested = Signal(str)
    doubleRequested = Signal(str)

    def __init__(self, family: TransitionLibraryFamily, parent=None, *, large: bool = False) -> None:
        super().__init__(parent)
        self.family = family
        self.setObjectName("transitionLibraryCard")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Cliquez pour choisir une variante • double-cliquez pour agrandir")
        self._single_click_timer = QTimer(self)
        self._single_click_timer.setSingleShot(True)
        self._single_click_timer.setInterval(180)
        self._single_click_timer.timeout.connect(
            lambda: self.openRequested.emit(self.family.key)
        )
        self._suppress_release = False
        root = QHBoxLayout(self) if not large else QVBoxLayout(self)
        root.setContentsMargins(7, 7, 7, 7)
        root.setSpacing(8)
        preview = TransitionPreview(
            family.representative,
            self,
            preview_height=92 if large else 72,
        )
        if not large:
            preview.setFixedWidth(116)
        preview.activated.connect(lambda: self.openRequested.emit(self.family.key))
        root.addWidget(preview)

        text = QVBoxLayout()
        name = QLabel(family.label)
        name.setWordWrap(True)
        font = name.font()
        font.setBold(True)
        name.setFont(font)
        text.addWidget(name)
        count = QLabel(f"{len(family.items)} variante{'s' if len(family.items) > 1 else ''}")
        count.setObjectName("transitionMeta")
        text.addWidget(count)
        if family.heavy:
            heavy = QLabel("contient des transitions lourdes")
            heavy.setObjectName("inspectorHint")
            heavy.setWordWrap(True)
            text.addWidget(heavy)
        text.addStretch(1)
        root.addLayout(text)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            if self._suppress_release:
                self._suppress_release = False
            else:
                self._single_click_timer.start()
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._single_click_timer.stop()
            self._suppress_release = True
            self.doubleRequested.emit(self.family.key)
        super().mouseDoubleClickEvent(event)


class TransitionCategoryCard(QFrame):
    """V0.22.1 : une grande case par catégorie (Fondus, Lumière…) — 12 cases au
    lieu de 33 familles : beaucoup moins de défilement."""

    openRequested = Signal(str)

    def __init__(self, category: str, families: list, parent=None, *, preview_height: int = 64) -> None:
        super().__init__(parent)
        self.category = category
        self.families = families
        self.setObjectName("transitionLibraryCard")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        count = sum(len(f.items) for f in families)
        names = ", ".join(f.label for f in families[:4]) + ("…" if len(families) > 4 else "")
        self.setToolTip(f"{category} : {count} transitions\n{names}")
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(4)
        preview = TransitionPreview(families[0].representative, self, preview_height=preview_height)
        preview.activated.connect(lambda: self.openRequested.emit(self.category))
        root.addWidget(preview)
        name = QLabel(category)
        font = name.font()
        font.setBold(True)
        name.setFont(font)
        root.addWidget(name)
        meta = QLabel(f"{count} transition{'s' if count > 1 else ''}")
        meta.setObjectName("transitionMeta")
        root.addWidget(meta)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.openRequested.emit(self.category)
        super().mouseReleaseEvent(event)


class TransitionCategoryDialog(QDialog):
    """Toutes les transitions d'une catégorie, rangées par famille, sur 4 colonnes."""

    applyRequested = Signal(str, int)
    configureRequested = Signal(str)

    def __init__(self, category: str, families: list, duration_provider, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Transitions — {category}")
        from cuvio.ui.screen_fit import fit_window

        fit_window(self, 1180, 720, 760, 480)
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)
        title = QLabel(category)
        font = title.font()
        font.setPointSize(max(13, font.pointSize() + 3))
        font.setBold(True)
        title.setFont(font)
        root.addWidget(title)
        hint = QLabel("Cliquez sur une transition pour la poser sur la coupe • ⚙ pour la régler")
        hint.setObjectName("inspectorHint")
        root.addWidget(hint)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        column = QVBoxLayout(content)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(8)
        self.cards = []
        for family in families:
            if len(families) > 1:
                label = QLabel(family.label.upper())
                label.setObjectName("inspectorSectionTitle")
                column.addWidget(label)
            holder = QWidget()
            grid = QGridLayout(holder)
            grid.setContentsMargins(0, 0, 0, 0)
            grid.setSpacing(10)
            for index, item in enumerate(family.items):
                card = TransitionVariantCard(item, duration_provider, holder)
                card.applyRequested.connect(self._apply)
                card.configureRequested.connect(self._configure)
                grid.addWidget(card, index // 4, index % 4)
                self.cards.append(card)
            for col in range(4):
                grid.setColumnStretch(col, 1)
            column.addWidget(holder)
        column.addStretch(1)
        scroll.setWidget(content)
        root.addWidget(scroll, 1)
        close = QPushButton("Fermer")
        close.clicked.connect(self.reject)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(close)
        root.addLayout(row)

    def _apply(self, kind: str, duration_us: int) -> None:
        self.applyRequested.emit(kind, duration_us)
        self.accept()

    def _configure(self, kind: str) -> None:
        self.configureRequested.emit(kind)
        self.accept()


CATEGORY_PREFIX = "cat:"


def _open_category(owner, category: str) -> None:
    families = dict(owner.browser.categories()).get(category)
    if not families:
        return
    dialog = TransitionCategoryDialog(category, families, owner._duration_provider, owner)
    dialog.applyRequested.connect(owner.applyRequested.emit)
    dialog.configureRequested.connect(owner.configureRequested.emit)
    owner._family_dialog = dialog
    dialog.exec()
    owner._family_dialog = None
    owner.browser.rebuild()


class TransitionFamilyBrowser(QWidget):
    familyRequested = Signal(str)
    expandRequested = Signal()

    def __init__(self, parent=None, *, expanded: bool = False) -> None:
        super().__init__(parent)
        self.expanded = bool(expanded)
        self._items = library_items()
        self._families = library_families(self._items)
        self._cards: list[TransitionFamilyCard] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(7)
        top = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Rechercher une famille ou une transition…")
        self.search.setClearButtonEnabled(True)
        top.addWidget(self.search, 1)
        self.only_favorites = QToolButton()
        self.only_favorites.setText("★ Favoris")
        self.only_favorites.setCheckable(True)
        top.addWidget(self.only_favorites)
        if not self.expanded:
            self.expand = QToolButton()
            self.expand.setText("⛶")
            self.expand.setToolTip("Agrandir toute la bibliothèque de transitions")
            self.expand.clicked.connect(self.expandRequested.emit)
            top.addWidget(self.expand)
        root.addLayout(top)

        if not self.expanded:
            hint = QLabel("Une case par catégorie • tapez un nom pour chercher une transition")
            hint.setObjectName("inspectorHint")
            hint.setWordWrap(True)
            root.addWidget(hint)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.content = QWidget()
        self.layout = QVBoxLayout(self.content)
        self.layout.setContentsMargins(0, 0, 0, 0)
        self.layout.setSpacing(10)
        self.scroll.setWidget(self.content)
        root.addWidget(self.scroll, 1)

        self.search.textChanged.connect(self.rebuild)
        self.only_favorites.toggled.connect(self.rebuild)
        self.rebuild()

    def _favorite_ids(self) -> set[str]:
        return set(QSettings("Cuvio", "Cuvio").value("transitionLibrary/favorites", [], type=list) or [])

    def matching_items(self, family: TransitionLibraryFamily) -> tuple[TransitionLibraryItem, ...]:
        query = self.search.text().strip().casefold()
        favorites = self._favorite_ids()
        values = family.items
        if self.only_favorites.isChecked():
            values = tuple(item for item in values if item.kind in favorites)
        if query:
            family_match = query in family.label.casefold() or query in family.category.casefold()
            if not family_match:
                values = tuple(item for item in values if query in item.label.casefold())
        return values

    def categories(self) -> list[tuple[str, list]]:
        out = []
        for category in CATEGORIES:
            families = [f for f in self._families if f.category == category and f.items]
            if families:
                out.append((category, families))
        return out

    def _rebuild_categories(self) -> None:
        columns = 4 if self.expanded else 2
        holder = QWidget()
        grid = QGridLayout(holder)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(8)
        self._category_cards = []
        for index, (category, families) in enumerate(self.categories()):
            card = TransitionCategoryCard(category, families, holder,
                                          preview_height=96 if self.expanded else 58)
            card.openRequested.connect(
                lambda name: self.familyRequested.emit(CATEGORY_PREFIX + name))
            grid.addWidget(card, index // columns, index % columns)
            self._category_cards.append(card)
        for col in range(columns):
            grid.setColumnStretch(col, 1)
        self.layout.addWidget(holder)
        self.layout.addStretch(1)

    def rebuild(self) -> None:
        while self.layout.count():
            item = self.layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._cards = []
        if not self.search.text().strip() and not self.only_favorites.isChecked():
            self._rebuild_categories()
            return
        columns = 3 if self.expanded else 1
        found = False
        for category in CATEGORIES:
            families: list[TransitionLibraryFamily] = []
            for family in self._families:
                if family.category != category:
                    continue
                matches = self.matching_items(family)
                if not matches:
                    continue
                families.append(
                    TransitionLibraryFamily(family.key, family.label, family.category, matches)
                )
            if not families:
                continue
            found = True
            title = QLabel(category.upper())
            title.setObjectName("inspectorSectionTitle")
            self.layout.addWidget(title)
            holder = QWidget()
            grid = QGridLayout(holder)
            grid.setContentsMargins(0, 0, 0, 0)
            grid.setSpacing(9)
            for index, family in enumerate(families):
                card = TransitionFamilyCard(family, holder, large=self.expanded)
                card.openRequested.connect(self.familyRequested.emit)
                if self.expanded:
                    card.doubleRequested.connect(self.familyRequested.emit)
                else:
                    card.doubleRequested.connect(lambda _key: self.expandRequested.emit())
                grid.addWidget(card, index // columns, index % columns)
                self._cards.append(card)
            self.layout.addWidget(holder)
        if not found:
            empty = QLabel("Aucune transition ne correspond à cette recherche.")
            empty.setObjectName("inspectorHint")
            empty.setWordWrap(True)
            self.layout.addWidget(empty)
        self.layout.addStretch(1)


class TransitionFamilyDialog(QDialog):
    applyRequested = Signal(str, int)
    configureRequested = Signal(str)

    def __init__(
        self,
        family: TransitionLibraryFamily,
        duration_provider,
        parent=None,
        *,
        visible_kinds: set[str] | None = None,
    ) -> None:
        super().__init__(parent)
        self.family = family
        self._duration_provider = duration_provider
        self.setWindowTitle(f"Transitions — {family.label}")
        __import__("cuvio.ui.screen_fit", fromlist=["x"]).fit_window(self, 820, 650)
        self.setMinimumSize(640, 480)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)
        title = QLabel(family.label)
        font = title.font()
        font.setPointSize(max(13, font.pointSize() + 3))
        font.setBold(True)
        title.setFont(font)
        root.addWidget(title)
        subtitle = QLabel(f"{family.category} • choisissez la variante à appliquer")
        subtitle.setObjectName("inspectorHint")
        root.addWidget(subtitle)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        grid = QGridLayout(content)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(10)
        items = tuple(
            item for item in family.items
            if visible_kinds is None or item.kind in visible_kinds
        )
        for index, item in enumerate(items):
            card = TransitionVariantCard(item, duration_provider, content)
            card.applyRequested.connect(self._apply)
            card.configureRequested.connect(self._configure)
            card.favoriteChanged.connect(lambda: None)
            grid.addWidget(card, index // 2, index % 2)
        grid.setRowStretch((len(items) + 1) // 2, 1)
        scroll.setWidget(content)
        root.addWidget(scroll, 1)
        close = QPushButton("Fermer")
        close.clicked.connect(self.reject)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(close)
        root.addLayout(row)

    def _apply(self, kind: str, duration_us: int) -> None:
        self.applyRequested.emit(kind, duration_us)
        self.accept()

    def _configure(self, kind: str) -> None:
        self.configureRequested.emit(kind)
        self.accept()


class TransitionLibraryDialog(QDialog):
    """Large version of the *whole* library, not a single transition preview."""

    applyRequested = Signal(str, int)
    configureRequested = Signal(str)

    def __init__(self, duration_provider, parent=None) -> None:
        super().__init__(parent)
        self._duration_provider = duration_provider
        self._families = {family.key: family for family in library_families()}
        self._family_dialog: TransitionFamilyDialog | None = None
        self.setWindowTitle("Bibliothèque de transitions — Cuvio")
        from cuvio.ui.screen_fit import fit_window

        fit_window(self, 1120, 780, 850, 600)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        title = QLabel("Bibliothèque de transitions")
        font = title.font()
        font.setPointSize(max(14, font.pointSize() + 4))
        font.setBold(True)
        title.setFont(font)
        root.addWidget(title)
        text = QLabel("Bibliothèque complète par familles. Cliquez sur une famille pour voir ses variantes.")
        text.setObjectName("inspectorHint")
        root.addWidget(text)

        self.browser = TransitionFamilyBrowser(self, expanded=True)
        self.browser.familyRequested.connect(self._open_family)
        root.addWidget(self.browser, 1)
        close = QPushButton("Fermer")
        close.clicked.connect(self.accept)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(close)
        root.addLayout(row)

    def _open_family(self, key: str) -> None:
        if str(key).startswith(CATEGORY_PREFIX):
            _open_category(self, str(key)[len(CATEGORY_PREFIX):])
            return
        family = self._families.get(str(key))
        if family is None:
            return
        visible = {item.kind for item in self.browser.matching_items(family)}
        if not visible:
            return
        dialog = TransitionFamilyDialog(
            family,
            self._duration_provider,
            self,
            visible_kinds=visible,
        )
        dialog.applyRequested.connect(self.applyRequested.emit)
        dialog.configureRequested.connect(self.configureRequested.emit)
        self._family_dialog = dialog
        dialog.exec()
        self._family_dialog = None
        self.browser.rebuild()


class _TransitionSoundSettings(QObject):
    """V0.22.1 : réglage « son des transitions » partagé entre les panneaux de
    transitions et la fenêtre (qui le transmet au contrôleur)."""

    changed = Signal(bool)
    removeRequested = Signal()

    KEY = "montage/son_transitions_auto"

    def enabled(self) -> bool:
        try:
            return bool(QSettings().value(self.KEY, True, type=bool))
        except Exception:  # noqa: BLE001
            return True

    def set_enabled(self, value: bool) -> None:
        value = bool(value)
        if value == self.enabled():
            self.changed.emit(value)
            return
        QSettings().setValue(self.KEY, value)
        self.changed.emit(value)


SOUND_SETTINGS = _TransitionSoundSettings()


class TransitionLibraryWidget(QWidget):
    applyRequested = Signal(str, int)
    configureRequested = Signal(str)
    expandRequested = Signal()

    def __init__(
        self,
        duration_provider,
        parent=None,
        *,
        expanded: bool = False,
    ) -> None:
        super().__init__(parent)
        self._duration_provider = duration_provider
        self._families = {family.key: family for family in library_families()}
        self._family_dialog: TransitionFamilyDialog | None = None
        self.expanded = bool(expanded)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        # V0.22.1 : son des transitions, réglable ici
        sound_row = QHBoxLayout()
        self.sound_toggle = QCheckBox("🔊 Son automatique (whoosh…)")
        self.sound_toggle.setToolTip(
            "Pose un son (whoosh, flash, glitch) sur la coupe avec chaque nouvelle transition.")
        self.sound_toggle.setChecked(SOUND_SETTINGS.enabled())
        self.sound_toggle.toggled.connect(SOUND_SETTINGS.set_enabled)
        SOUND_SETTINGS.changed.connect(self._sound_changed)
        self.remove_sounds = QToolButton()
        self.remove_sounds.setText("Retirer les sons")
        self.remove_sounds.setToolTip("Enlève les sons déjà posés par les transitions de la séquence.")
        self.remove_sounds.clicked.connect(SOUND_SETTINGS.removeRequested.emit)
        sound_row.addWidget(self.sound_toggle, 1)
        sound_row.addWidget(self.remove_sounds)
        root.addLayout(sound_row)
        self.browser = TransitionFamilyBrowser(self, expanded=self.expanded)
        self.browser.familyRequested.connect(self._open_family)
        if not self.expanded:
            self.browser.expandRequested.connect(self.expandRequested.emit)
        root.addWidget(self.browser)

    def _sound_changed(self, value: bool) -> None:
        try:
            if self.sound_toggle.isChecked() != bool(value):
                self.sound_toggle.blockSignals(True)
                self.sound_toggle.setChecked(bool(value))
                self.sound_toggle.blockSignals(False)
        except RuntimeError:     # panneau détruit
            pass

    def _open_family(self, key: str) -> None:
        if str(key).startswith(CATEGORY_PREFIX):
            _open_category(self, str(key)[len(CATEGORY_PREFIX):])
            return
        family = self._families.get(str(key))
        if family is None:
            return
        visible = {item.kind for item in self.browser.matching_items(family)}
        if not visible:
            return
        dialog = TransitionFamilyDialog(
            family,
            self._duration_provider,
            self,
            visible_kinds=visible,
        )
        dialog.applyRequested.connect(self.applyRequested.emit)
        dialog.configureRequested.connect(self.configureRequested.emit)
        self._family_dialog = dialog
        dialog.exec()
        self._family_dialog = None
        self.browser.rebuild()

