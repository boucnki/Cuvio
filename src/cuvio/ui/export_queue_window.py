"""« Exports » window (V0.6.1): the queue, its progress and its results."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QUrl, Qt
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from cuvio.services.export_queue import (
    CANCELLED,
    DONE,
    FAILED,
    RUNNING,
    STATUS_LABELS,
    WAITING,
    ExportQueue,
)

_STATUS_COLORS = {
    WAITING: "#9aa5b7", RUNNING: "#af84fa", DONE: "#6fd08c",
    FAILED: "#ff7b7b", CANCELLED: "#9aa5b7",
}


def open_folder(path: Path) -> None:
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(path).parent)))


class _JobRow(QWidget):
    def __init__(self, window: "ExportQueueWindow", job_id: str) -> None:
        super().__init__()
        self.owner = window
        self.job_id = job_id
        self.title = QLabel()
        self.title.setStyleSheet("font-weight: 600;")
        self.file = QLabel()
        self.file.setStyleSheet("color: #9aa5b7;")
        self.file.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.status = QLabel()
        self.status.setMinimumWidth(150)
        self.status.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(6)
        self.cancel_button = QPushButton("Annuler")
        self.folder_button = QPushButton("Ouvrir le dossier")
        self.retry_button = QPushButton("Réessayer")
        self.details_button = QPushButton("Détails")
        self.remove_button = QPushButton("Retirer")
        self.cancel_button.clicked.connect(lambda: window.queue.cancel(job_id))
        self.folder_button.clicked.connect(self._open_folder)
        self.retry_button.clicked.connect(lambda: window.queue.retry(job_id))
        self.details_button.clicked.connect(self._details)
        self.remove_button.clicked.connect(lambda: window.queue.remove(job_id))

        head = QHBoxLayout()
        names = QVBoxLayout()
        names.setSpacing(0)
        names.addWidget(self.title)
        names.addWidget(self.file)
        head.addLayout(names, 1)
        head.addWidget(self.status)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        for button in (self.details_button, self.retry_button, self.remove_button,
                       self.folder_button, self.cancel_button):
            buttons.addWidget(button)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(4)
        layout.addLayout(head)
        layout.addWidget(self.bar)
        layout.addLayout(buttons)
        self.refresh()

    def refresh(self) -> None:
        job = self.owner.queue.job(self.job_id)
        if job is None:
            return
        self.title.setText(job.label)
        self.file.setText(Path(job.output).name)
        self.file.setToolTip(str(job.output))
        text = job.message if job.status == RUNNING and job.message else STATUS_LABELS[job.status]
        if job.status == RUNNING and job.progress:
            text = f"{text}" if "%" in text else f"{text} {job.progress} %"
        self.status.setText(text)
        self.status.setStyleSheet(f"color: {_STATUS_COLORS[job.status]};")
        self.bar.setValue(job.progress if job.status in (RUNNING, DONE) else 0)
        self.bar.setVisible(job.status in (RUNNING, WAITING))
        self.cancel_button.setVisible(job.status in (WAITING, RUNNING))
        self.folder_button.setVisible(job.status == DONE)
        self.retry_button.setVisible(job.status in (FAILED, CANCELLED))
        self.details_button.setVisible(bool(job.error))
        self.remove_button.setVisible(job.finished)

    def _open_folder(self) -> None:
        job = self.owner.queue.job(self.job_id)
        if job is not None:
            open_folder(job.output)

    def _details(self) -> None:
        job = self.owner.queue.job(self.job_id)
        if job is not None and job.error:
            QMessageBox.warning(self, job.label, job.error)


class ExportQueueWindow(QDialog):
    """Bloquante pendant un export (V0.16.2), simple liste ensuite."""

    def __init__(self, queue: ExportQueue, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Exports")
        self.setModal(False)
        self.resize(620, 420)
        self.queue = queue
        self.rows: dict[str, _JobRow] = {}

        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.empty = QLabel("Aucun export. Fichier ▸ Exporter… (Ctrl+E) en ajoute un.")
        self.empty.setStyleSheet("color: #9aa5b7;")
        self.list_widget = QWidget()
        self.list_layout = QVBoxLayout(self.list_widget)
        self.list_layout.setContentsMargins(0, 0, 0, 0)
        self.list_layout.setSpacing(2)
        self.list_layout.addWidget(self.empty)
        self.list_layout.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.list_widget)

        self.cancel_all = QPushButton("Tout annuler")
        self.cancel_all.clicked.connect(self._cancel_all)
        self.clear_button = QPushButton("Effacer les terminés")
        self.clear_button.clicked.connect(queue.clear_finished)
        close = QPushButton("Fermer")
        close.clicked.connect(self.hide)
        self.close_button = close
        buttons = QHBoxLayout()
        buttons.addWidget(self.cancel_all)
        buttons.addWidget(self.clear_button)
        buttons.addStretch(1)
        buttons.addWidget(close)

        layout = QVBoxLayout(self)
        layout.addWidget(self.summary)
        layout.addWidget(scroll, 1)
        layout.addLayout(buttons)

        queue.jobAdded.connect(self._added)
        queue.jobChanged.connect(self._changed)
        queue.jobRemoved.connect(self._removed)
        for job in queue.jobs:
            self._added(job.id)
        self._update_summary()

    def _added(self, job_id: str) -> None:
        if job_id in self.rows:
            return
        row = _JobRow(self, job_id)
        self.rows[job_id] = row
        self.list_layout.insertWidget(self.list_layout.count() - 1, row)
        self._update_summary()

    def _changed(self, job_id: str) -> None:
        row = self.rows.get(job_id)
        if row is not None:
            row.refresh()
        self._update_summary()

    def _removed(self, job_id: str) -> None:
        row = self.rows.pop(job_id, None)
        if row is not None:
            row.setParent(None)
            row.deleteLater()
        self._update_summary()

    # V0.16.2 : fenêtre bloquante tant qu'un export tourne (demande de Clément :
    # tout pour l'export, pas de montage en même temps).
    def set_exclusive(self, exclusive: bool) -> None:
        from PySide6.QtCore import Qt

        wanted = (Qt.WindowModality.ApplicationModal if exclusive
                  else Qt.WindowModality.NonModal)
        if self.windowModality() != wanted:
            visible = self.isVisible()
            self.hide()
            self.setWindowModality(wanted)
            if visible or exclusive:
                self.show()
        elif exclusive and not self.isVisible():
            self.show()
        self._update_summary()

    def reject(self) -> None:  # noqa: D401 - Qt (Échap, croix)
        if self.queue.busy:
            return
        super().reject()

    def closeEvent(self, event) -> None:  # noqa: D401 - Qt
        if self.queue.busy:
            event.ignore()
            return
        super().closeEvent(event)

    def _cancel_all(self) -> None:
        if self.queue.busy:
            answer = QMessageBox.question(self, "Exports", "Annuler tous les exports en cours ?")
            if answer == QMessageBox.StandardButton.Yes:
                self.queue.cancel_all()

    def _update_summary(self) -> None:
        jobs = self.queue.jobs
        self.empty.setVisible(not jobs)
        waiting = sum(1 for job in jobs if job.status == WAITING)
        running = self.queue.running
        done = sum(1 for job in jobs if job.status == DONE)
        failed = sum(1 for job in jobs if job.status == FAILED)
        if running is not None:
            text = f"Export en cours : {running.label} — {running.progress} %"
            if running.remaining_s is not None:
                from cuvio.services.export_queue import remaining_text

                text += f" — encore {remaining_text(running.remaining_s)}"
            if waiting:
                text += f" • {waiting} en attente"
        elif jobs:
            text = f"{done} terminé(s)" + (f", {failed} en échec" if failed else "")
        else:
            text = ""
        if running is not None or waiting:
            text += "\nLe montage est en pause pendant l’export : toute la machine travaille " \
                    "pour lui. « Tout annuler » rend la main."
        self.summary.setText(text)
        self.cancel_all.setEnabled(self.queue.busy)
        self.close_button.setEnabled(not self.queue.busy)
        self.clear_button.setEnabled(any(job.finished for job in jobs))


__all__ = ["ExportQueueWindow", "open_folder"]
