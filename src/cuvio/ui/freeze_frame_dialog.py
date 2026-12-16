from __future__ import annotations

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QLabel,
    QVBoxLayout,
)


class FreezeFrameDialog(QDialog):
    """Small creation dialog for V0.4.3.1 freeze frames."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Arrêt sur image")
        self.setModal(True)
        self.setMinimumWidth(390)

        intro = QLabel(
            "L’image située sous la tête de lecture sera maintenue pendant la durée choisie."
        )
        intro.setWordWrap(True)

        self.duration_input = QDoubleSpinBox()
        self.duration_input.setRange(0.10, 120.0)
        self.duration_input.setDecimals(2)
        self.duration_input.setSingleStep(0.25)
        self.duration_input.setValue(2.0)
        self.duration_input.setSuffix(" s")

        self.mode_combo = QComboBox()
        self.mode_combo.addItem("Insérer et décaler la suite", "insert")
        self.mode_combo.addItem("Remplacer la suite du clip", "replace")
        self.mode_combo.setToolTip(
            "Insérer allonge le montage. Remplacer conserve sa durée en substituant "
            "une portion du clip par l’image figée."
        )

        self.help_label = QLabel()
        self.help_label.setWordWrap(True)
        self.help_label.setObjectName("secondaryText")
        self.mode_combo.currentIndexChanged.connect(self._update_help)
        self._update_help()

        form = QFormLayout()
        form.addRow("Durée", self.duration_input)
        form.addRow("Comportement", self.mode_combo)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Créer l’arrêt")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(intro)
        layout.addLayout(form)
        layout.addWidget(self.help_label)
        layout.addWidget(buttons)

    @property
    def duration_us(self) -> int:
        return round(self.duration_input.value() * 1_000_000)

    @property
    def replace_following(self) -> bool:
        return self.mode_combo.currentData() == "replace"

    def _update_help(self) -> None:
        if self.replace_following:
            self.help_label.setText(
                "La durée totale du montage reste inchangée : la partie suivante "
                "du clip est remplacée par l’arrêt sur image."
            )
        else:
            self.help_label.setText(
                "L’arrêt est ajouté à cet endroit et tous les clips suivants de "
                "la même piste sont décalés automatiquement."
            )
