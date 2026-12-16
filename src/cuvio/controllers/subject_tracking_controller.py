"""Suivi de sujet en arrière-plan (V0.8.3)."""
from __future__ import annotations

import threading
import time
from copy import deepcopy

from PySide6.QtCore import QObject, QThread, Signal

from cuvio.core.exceptions import AnalysisCancelled, AnalysisError
from cuvio.services.diagnostic_service import diagnostic_log
from cuvio.services.subject_tracking_service import SubjectTrackingService, shared_service


class SubjectTrackingWorker(QThread):
    progressChanged = Signal(int)
    trackingCompleted = Signal(object)
    trackingFailed = Signal(str)
    trackingCancelled = Signal()

    def __init__(self, media, clip, ref_source_us, rect, service, parent=None,
                 object_mode=False) -> None:
        super().__init__(parent)
        self._media = deepcopy(media)
        self._clip = deepcopy(clip)
        self._ref = int(ref_source_us)
        self._rect = tuple(rect)
        self._object_mode = object_mode  # V0.12.4 : True, « auto », « person » ou « object »
        self._service = service
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()
        self._service.cancel()

    def run(self) -> None:
        try:
            track = self._service.track(
                self._media, self._clip, self._ref, self._rect,
                progress=self.progressChanged.emit, cancel_event=self._cancel_event,
                object_mode=self._object_mode,
            )
        except AnalysisCancelled:
            self.trackingCancelled.emit()
        except (AnalysisError, OSError, ValueError) as exc:
            diagnostic_log("subject_track_failed", level="ERROR", clip_id=self._clip.id, error=repr(exc))
            self.trackingFailed.emit(str(exc))
        except Exception as exc:  # noqa: BLE001 - garde-fou du thread
            diagnostic_log("subject_track_unexpected_error", level="ERROR", error=repr(exc))
            self.trackingFailed.emit(f"Erreur inattendue pendant le suivi : {exc}")
        else:
            if self._cancel_event.is_set():
                self.trackingCancelled.emit()
            else:
                self.trackingCompleted.emit(track)


class SubjectTrackingController(QObject):
    trackingStarted = Signal(str)
    trackingProgress = Signal(int)
    trackingCompleted = Signal(object)
    trackingFailed = Signal(str)
    trackingCancelled = Signal()

    def __init__(self, parent: QObject | None = None, service: SubjectTrackingService | None = None) -> None:
        super().__init__(parent)
        self._service = service or shared_service()
        self._worker: SubjectTrackingWorker | None = None

    @property
    def is_running(self) -> bool:
        return self._worker is not None and self._worker.isRunning()

    def start(self, project, clip_id: str, ref_source_us: int, rect,
              object_mode=False) -> None:
        if self.is_running:
            self.trackingFailed.emit("Un suivi est déjà en cours.")
            return
        index = project.timeline.clip_index(clip_id)
        if index < 0:
            self.trackingFailed.emit("Le clip du sujet n’existe plus.")
            return
        clip = project.timeline.clips[index]
        media = project.media.get(clip.media_id)
        if media is None or not media.has_video or media.is_image or clip.is_freeze_frame:
            self.trackingFailed.emit("Le suivi demande un clip vidéo.")
            return
        worker = SubjectTrackingWorker(media, clip, ref_source_us, rect, self._service, self,
                                       object_mode)
        worker.progressChanged.connect(self.trackingProgress)
        worker.trackingCompleted.connect(self.trackingCompleted)
        worker.trackingFailed.connect(self.trackingFailed)
        worker.trackingCancelled.connect(self.trackingCancelled)
        worker.finished.connect(self._worker_finished)
        self._worker = worker
        self.trackingStarted.emit(clip.id)
        worker.start()

    def cancel(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.cancel()

    def shutdown(self, timeout_ms: int = 4_000) -> None:
        worker = self._worker
        if worker is None:
            return
        if worker.isRunning():
            worker.cancel()
            worker.wait(max(100, int(timeout_ms)))
        self._worker = None

    def _worker_finished(self) -> None:
        worker = self.sender()
        if worker is self._worker:
            self._worker = None
        if isinstance(worker, QThread):
            worker.deleteLater()


__all__ = ["SubjectTrackingController", "SubjectTrackingWorker"]
