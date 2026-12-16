"""Onglets qui passent à la ligne (V0.10.9.1).

La barre d'onglets de l'inspecteur dépassait la largeur du panneau : les
onglets de droite (Sous-titres, Transitions, Calque) étaient cachés et les
flèches de défilement peu visibles. Ici, la barre est remplacée par des
boutons rangés dans une mise en page « en flux » : ils passent à la ligne
quand la place manque, tous restent visibles.

``WrappingTabWidget`` reste un ``QTabWidget`` : ``addTab``,
``setTabEnabled``, ``setCurrentIndex``… continuent de marcher partout.
"""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QLayout,
    QPushButton,
    QSizePolicy,
    QTabWidget,
    QVBoxLayout,
    QWidget,
    QWidgetItem,
)


class FlowLayout(QLayout):
    def __init__(self, parent: QWidget | None = None, spacing: int = 4) -> None:
        super().__init__(parent)
        self._items: list = []
        self.setSpacing(spacing)
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item) -> None:  # noqa: N802 (API Qt)
        self._items.append(item)

    def addWidget(self, widget: QWidget) -> None:  # noqa: N802
        self.addChildWidget(widget)
        self.addItem(QWidgetItem(widget))

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):  # noqa: N802
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int):  # noqa: N802
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):  # noqa: N802
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return self._arrange(QRect(0, 0, width, 0), apply=False)

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802
        super().setGeometry(rect)
        self._arrange(rect, apply=True)

    def sizeHint(self) -> QSize:  # noqa: N802
        return self.minimumSize()

    def minimumSize(self) -> QSize:  # noqa: N802
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        return size

    def _arrange(self, rect: QRect, *, apply: bool) -> int:
        x, y, line = rect.x(), rect.y(), 0
        space = self.spacing()
        for item in self._items:
            if item.isEmpty():
                continue
            hint = item.sizeHint()
            if x + hint.width() > rect.right() + 1 and line > 0:
                x = rect.x()
                y += line + space
                line = 0
            if apply:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x += hint.width() + space
            line = max(line, hint.height())
        return y + line - rect.y()


class _Strip(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.flow = FlowLayout(self)
        policy = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return self.flow.heightForWidth(width)

    def sizeHint(self) -> QSize:  # noqa: N802
        width = max(120, self.width())
        return QSize(width, self.flow.heightForWidth(width))


class WrappingTabWidget(QTabWidget):
    """``QTabWidget`` dont les onglets passent à la ligne."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.tabBar().hide()
        self.strip = _Strip()
        self.strip.setObjectName("wrappingTabStrip")
        self._buttons: list[QPushButton] = []
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self.currentChanged.connect(self._sync_checked)

    def attach_strip(self, layout: QVBoxLayout, index: int | None = None) -> None:
        """Place la rangée de boutons au-dessus des pages."""

        if index is None:
            layout.addWidget(self.strip)
        else:
            layout.insertWidget(index, self.strip)

    def addTab(self, widget: QWidget, label: str) -> int:  # noqa: N802
        index = super().addTab(widget, label)
        button = QPushButton(label)
        button.setObjectName("wrappingTabButton")
        button.setCheckable(True)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.clicked.connect(lambda _=False, w=widget: self.setCurrentWidget(w))
        self._group.addButton(button)
        self._buttons.insert(index, button)
        self.strip.flow.addWidget(button)
        self._sync_checked(self.currentIndex())
        self.strip.updateGeometry()
        return index

    def setTabEnabled(self, index: int, enabled: bool) -> None:  # noqa: N802
        super().setTabEnabled(index, enabled)
        if 0 <= index < len(self._buttons):
            self._buttons[index].setEnabled(bool(enabled))

    def setTabToolTip(self, index: int, tip: str) -> None:  # noqa: N802
        super().setTabToolTip(index, tip)
        if 0 <= index < len(self._buttons):
            self._buttons[index].setToolTip(tip)

    def setTabText(self, index: int, text: str) -> None:  # noqa: N802
        super().setTabText(index, text)
        if 0 <= index < len(self._buttons):
            self._buttons[index].setText(text)

    def set_tab_visible(self, index: int, visible: bool) -> None:
        """Cache un onglet et son bouton (V0.14.2 : onglet Calque en mode Simple)."""

        super().setTabVisible(index, bool(visible))
        if 0 <= index < len(self._buttons):
            self._buttons[index].setVisible(bool(visible))
            self.strip.updateGeometry()

    def tab_button(self, index: int) -> QPushButton | None:
        return self._buttons[index] if 0 <= index < len(self._buttons) else None

    def _sync_checked(self, index: int) -> None:
        for position, button in enumerate(self._buttons):
            button.setChecked(position == index)


__all__ = ["FlowLayout", "WrappingTabWidget"]
