from __future__ import annotations

from PySide6.QtCore import QThread, QSize, Qt, Signal
from PySide6.QtGui import QCloseEvent, QIcon, QImage, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from cuvio.core.models import MediaAsset, TimelineClip
from cuvio.services.diagnostic_service import diagnostic_log
from cuvio.services.lut_preview_service import LutPreviewError, LutPreviewService


class LutPreviewWorker(QThread):
    completed = Signal(object)
    failed = Signal(str)

    def __init__(
        self,
        media: MediaAsset,
        clip: TimelineClip,
        luts: list[dict[str, str]],
        timeline_position_us: int,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._media = media
        self._clip = clip
        self._luts = list(luts)
        self._timeline_position_us = int(timeline_position_us)
        self._service = LutPreviewService()

    def cancel(self) -> None:
        self.requestInterruption()
        self._service.cancel()

    def run(self) -> None:
        try:
            previews = self._service.generate(
                self._media,
                self._clip,
                self._luts,
                self._timeline_position_us,
            )
        except (LutPreviewError, OSError, ValueError) as exc:
            self.failed.emit(str(exc))
        except Exception as exc:
            self.failed.emit(f"Erreur inattendue pendant l’aperçu LUT : {exc}")
        else:
            self.completed.emit(previews)


class LutBrowserDialog(QDialog):
    lutSelected = Signal(str)

    def __init__(
        self,
        media: MediaAsset,
        clip: TimelineClip,
        luts: list[dict[str, str]],
        timeline_position_us: int,
        current_lut_path: str = "",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Galerie visuelle des LUTs")
        __import__("cuvio.ui.screen_fit", fromlist=["x"]).fit_window(self, 760, 590)
        self.setMinimumSize(520, 420)
        self._current_lut_path = str(current_lut_path or "")
        self._worker: LutPreviewWorker | None = None

        title = QLabel("Galerie visuelle des LUTs")
        title.setObjectName("lutGalleryTitle")
        description = QLabel(
            "Aperçus calculés sur l’image actuelle du clip, à 100 % d’intensité. "
            "Clique sur une vignette pour l’appliquer."
        )
        description.setObjectName("lutGalleryHint")
        description.setWordWrap(True)

        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(8)
        self.loading_label = QLabel("Génération des aperçus…")
        self.loading_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.loading_label.setObjectName("lutGalleryHint")

        self.grid_widget = QWidget()
        self.grid = QGridLayout(self.grid_widget)
        self.grid.setContentsMargins(8, 8, 8, 8)
        self.grid.setHorizontalSpacing(10)
        self.grid.setVerticalSpacing(10)
        self.grid.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setWidget(self.grid_widget)
        self.scroll.hide()

        close_button = QPushButton("Fermer")
        close_button.clicked.connect(self.reject)
        footer = QHBoxLayout()
        footer.addStretch(1)
        footer.addWidget(close_button)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 12)
        layout.setSpacing(9)
        layout.addWidget(title)
        layout.addWidget(description)
        layout.addWidget(self.loading_label)
        layout.addWidget(self.progress)
        layout.addWidget(self.scroll, 1)
        layout.addLayout(footer)

        diagnostic_log(
            "lut_gallery_requested",
            clip_id=clip.id,
            media_id=media.id,
            lut_count=len(luts),
            timeline_position_us=int(timeline_position_us),
        )
        worker = LutPreviewWorker(media, clip, luts, timeline_position_us, self)
        worker.completed.connect(self._populate)
        worker.failed.connect(self._failed)
        worker.finished.connect(self._worker_finished)
        self._worker = worker
        worker.start()

    def _populate(self, previews: object) -> None:
        values = list(previews or [])
        self.loading_label.hide()
        self.progress.hide()
        if not values:
            self.loading_label.setText("Aucune LUT importée à prévisualiser.")
            self.loading_label.show()
            return
        columns = 3
        for index, preview in enumerate(values):
            image = QImage(
                preview.rgb,
                preview.width,
                preview.height,
                preview.width * 3,
                QImage.Format.Format_RGB888,
            ).copy()
            button = QToolButton()
            button.setObjectName("lutPreviewCard")
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            button.setIcon(QIcon(QPixmap.fromImage(image)))
            button.setIconSize(QSize(preview.width, preview.height))
            button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            button.setFixedSize(214, 148)
            selected = preview.path == self._current_lut_path
            button.setProperty("lutSelected", selected)
            name = preview.name
            button.setText(("✓ " if selected else "") + name)
            button.setToolTip(
                "Image originale, sans LUT"
                if not preview.path
                else f"Appliquer « {name} »"
            )
            button.clicked.connect(
                lambda _checked=False, path=preview.path: self._choose(path)
            )
            self.grid.addWidget(button, index // columns, index % columns)
        self.scroll.show()
        diagnostic_log("lut_gallery_ready", preview_count=len(values))

    def _failed(self, message: str) -> None:
        self.progress.hide()
        self.loading_label.setText(
            "Impossible de créer les vignettes. Les LUT restent utilisables "
            f"normalement.\n{message}"
        )
        self.loading_label.show()
        diagnostic_log("lut_gallery_failed", level="ERROR", error=message)

    def _choose(self, path: str) -> None:
        self.lutSelected.emit(str(path or ""))
        self.accept()

    def reject(self) -> None:
        self._stop_worker()
        super().reject()

    def closeEvent(self, event: QCloseEvent) -> None:
        self._stop_worker()
        super().closeEvent(event)

    def _stop_worker(self) -> None:
        worker = self._worker
        if worker is not None and worker.isRunning():
            worker.cancel()
            worker.wait(2500)

    def _worker_finished(self) -> None:
        worker = self.sender()
        if worker is self._worker:
            self._worker = None
        if isinstance(worker, QThread):
            worker.deleteLater()
