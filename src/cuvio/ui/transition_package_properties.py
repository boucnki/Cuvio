from __future__ import annotations

"""Automatic Qt property editor generated from a .cuttransition manifest."""

from typing import Any, Mapping

from PySide6.QtWidgets import (
    QCheckBox, QColorDialog, QComboBox, QDoubleSpinBox, QFormLayout,
    QPushButton, QSpinBox, QWidget,
)

from cuvio.core.transition_package import PackageParameter, TransitionPackage


class TransitionPackagePropertiesPanel(QWidget):
    """Render declared controls without knowing the transition identifier."""

    def __init__(
        self, package: TransitionPackage, values: Mapping[str, Any] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.package = package
        self._widgets: dict[str, QWidget] = {}
        normalized = package.normalize_parameters(values)
        form = QFormLayout(self)
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(8)
        for parameter in package.parameters:
            widget = self._make_widget(parameter, normalized[parameter.name])
            self._widgets[parameter.name] = widget
            form.addRow(parameter.label, widget)

    def _make_widget(self, parameter: PackageParameter, value: Any) -> QWidget:
        if parameter.type == "boolean":
            widget = QCheckBox("Activer")
            widget.setChecked(bool(value))
            return widget
        if parameter.type == "choice":
            widget = QComboBox()
            for stored, label in parameter.choices:
                widget.addItem(label, stored)
            widget.setCurrentIndex(max(0, widget.findData(str(value))))
            return widget
        if parameter.type == "color":
            widget = QPushButton(str(value))
            widget.setProperty("cuvioColor", str(value))
            widget.clicked.connect(lambda: self._choose_color(widget))
            return widget
        if parameter.type == "integer":
            widget = QSpinBox()
            widget.setRange(
                int(parameter.minimum if parameter.minimum is not None else -1_000_000),
                int(parameter.maximum if parameter.maximum is not None else 1_000_000),
            )
            widget.setSingleStep(max(1, int(parameter.step or 1)))
            widget.setValue(int(value))
        else:
            widget = QDoubleSpinBox()
            widget.setRange(
                float(parameter.minimum if parameter.minimum is not None else -1_000_000.0),
                float(parameter.maximum if parameter.maximum is not None else 1_000_000.0),
            )
            widget.setDecimals(3)
            widget.setSingleStep(float(parameter.step or 0.01))
            widget.setValue(float(value))
        widget.setSuffix(parameter.unit)
        return widget

    @staticmethod
    def _choose_color(widget: QPushButton) -> None:
        selected = QColorDialog.getColor()
        if selected.isValid():
            value = selected.name()
            widget.setText(value)
            widget.setProperty("cuvioColor", value)

    def values(self) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for parameter in self.package.parameters:
            widget = self._widgets[parameter.name]
            if parameter.type == "boolean":
                result[parameter.name] = bool(widget.isChecked())
            elif parameter.type == "choice":
                result[parameter.name] = str(widget.currentData())
            elif parameter.type == "color":
                result[parameter.name] = str(widget.property("cuvioColor"))
            else:
                result[parameter.name] = widget.value()
        return self.package.normalize_parameters(result)
