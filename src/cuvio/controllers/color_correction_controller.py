from __future__ import annotations

from copy import deepcopy

from PySide6.QtCore import QObject, QThread, Signal

from cuvio.core.exceptions import AnalysisError
from cuvio.core.models import Project
from cuvio.services.auto_color_service import AutoColorService
from cuvio.services.diagnostic_service import diagnostic_log


class AutoColorWorker(QThread):
    completed = Signal(object)
    failed = Signal(str)

    def __init__(self, media, clip, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._media = deepcopy(media)
        self._clip = deepcopy(clip)
        self._service = AutoColorService()

    def cancel(self) -> None:
        self.requestInterruption()
        self._service.cancel()

    def run(self) -> None:
        try:
            result = self._service.analyze(self._media, self._clip)
        except (AnalysisError, OSError, ValueError) as exc:
            diagnostic_log(
                "automatic_color_failed",
                level="ERROR",
                clip_id=self._clip.id,
                error=repr(exc),
            )
            self.failed.emit(str(exc))
        except Exception as exc:
            diagnostic_log(
                "automatic_color_unexpected_error",
                level="ERROR",
                clip_id=self._clip.id,
                error=repr(exc),
            )
            self.failed.emit(f"Erreur inattendue pendant l’analyse couleur : {exc}")
        else:
            self.completed.emit((self._clip.id, result))


class ColorCorrectionController(QObject):
    started = Signal(str)
    completed = Signal(str, object)
    failed = Signal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._worker: AutoColorWorker | None = None

    @property
    def is_running(self) -> bool:
        return self._worker is not None and self._worker.isRunning()

    def start(self, project: Project, clip_id: str) -> None:
        if self.is_running:
            self.failed.emit("Une analyse couleur est déjà en cours.")
            return
        index = project.timeline.clip_index(str(clip_id))
        if index < 0:
            self.failed.emit("Le clip sélectionné n’existe plus.")
            return
        clip = project.timeline.clips[index]
        media = project.media.get(clip.media_id)
        if media is None or not media.has_video:
            self.failed.emit("Ce clip ne possède aucune image.")
            return
        worker = AutoColorWorker(media, clip, self)
        worker.completed.connect(self._completed)
        worker.failed.connect(self.failed)
        worker.finished.connect(self._finished)
        self._worker = worker
        diagnostic_log(
            "automatic_color_requested",
            clip_id=clip.id,
            media_id=media.id,
            source_in_us=clip.source_in_us,
            source_out_us=clip.source_out_us,
        )
        self.started.emit(clip.id)
        worker.start()

    def shutdown(self, timeout_ms: int = 4_000) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.cancel()
            self._worker.wait(max(100, int(timeout_ms)))
        self._worker = None

    def _completed(self, payload: object) -> None:
        clip_id, result = payload
        diagnostic_log(
            "automatic_color_completed",
            clip_id=clip_id,
            frames_analyzed=result.frames_analyzed,
            values=result.values(),
        )
        self.completed.emit(str(clip_id), result.values())

    def _finished(self) -> None:
        worker = self.sender()
        if worker is self._worker:
            self._worker = None
        if isinstance(worker, QThread):
            worker.deleteLater()
