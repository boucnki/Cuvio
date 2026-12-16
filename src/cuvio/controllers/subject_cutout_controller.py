"""Analyse de détourage en arrière-plan (V0.12.0)."""
from __future__ import annotations

import threading
import time
from copy import deepcopy

from PySide6.QtCore import QObject, QThread, Signal

from cuvio.core.exceptions import AnalysisCancelled, AnalysisError
from cuvio.core.models import Project
from cuvio.services.diagnostic_service import diagnostic_log
from cuvio.services.subject_cutout_service import SubjectCutoutService, shared_service


class SubjectCutoutWorker(QThread):
    progressChanged = Signal(int)
    analysisCompleted = Signal(object)
    analysisFailed = Signal(str)
    analysisCancelled = Signal()

    def __init__(self, media, clip, service: SubjectCutoutService, parent=None,
                 fast: bool = False, target: dict | None = None) -> None:
        super().__init__(parent)
        self._fast = bool(fast)
        self._target = dict(target) if target else None
        self._media = deepcopy(media)
        self._clip = deepcopy(clip)
        self._service = service
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()
        self._service.cancel()

    def run(self) -> None:
        started = time.monotonic()
        try:
            key, meta = self._service.analyze(
                self._media, self._clip,
                progress=self.progressChanged.emit,
                cancel_event=self._cancel_event,
                fast=self._fast,
                target=self._target,
            )
        except AnalysisCancelled:
            self.analysisCancelled.emit()
        except (AnalysisError, OSError, ValueError) as exc:
            diagnostic_log("subject_cutout_failed", level="ERROR", clip_id=self._clip.id,
                           error=repr(exc))
            self.analysisFailed.emit(str(exc))
        except Exception as exc:  # noqa: BLE001 - filet de sécurité du fil
            diagnostic_log("subject_cutout_unexpected_error", level="ERROR", error=repr(exc))
            self.analysisFailed.emit(f"Erreur inattendue pendant le détourage : {exc}")
        else:
            if self._cancel_event.is_set():
                self.analysisCancelled.emit()
                return
            self.analysisCompleted.emit({
                "clip_id": self._clip.id,
                "key": key,
                "subject_percent": float(meta.get("subject_percent", 0.0)),
                "device": str(meta.get("device", "")),
                "model": str(meta.get("model", "")),
                "duration_ms": round((time.monotonic() - started) * 1000),
            })


class SubjectCutoutController(QObject):
    analysisStarted = Signal(str)
    analysisProgress = Signal(int)
    analysisCompleted = Signal(object)
    analysisFailed = Signal(str)
    analysisCancelled = Signal()

    def __init__(self, parent: QObject | None = None,
                 service: SubjectCutoutService | None = None) -> None:
        super().__init__(parent)
        self._service = service or shared_service()
        self._worker: SubjectCutoutWorker | None = None

    @property
    def is_running(self) -> bool:
        return self._worker is not None and self._worker.isRunning()

    def start(self, project: Project, clip_id: str, *, fast: bool = False,
              target: dict | None = None) -> None:
        if self.is_running:
            self.analysisFailed.emit("Un détourage est déjà en cours.")
            return
        index = project.timeline.clip_index(clip_id)
        if index < 0:
            self.analysisFailed.emit("Le clip sélectionné n’existe plus.")
            return
        clip = project.timeline.clips[index]
        media = project.media.get(clip.media_id)
        if media is None or not media.has_video or media.is_image or clip.is_freeze_frame:
            self.analysisFailed.emit("Le détourage demande un clip vidéo.")
            return
        diagnostic_log("subject_cutout_requested", clip_id=clip.id, media=media.filename,
                       source_in_us=clip.source_in_us, source_out_us=clip.source_out_us)
        worker = SubjectCutoutWorker(media, clip, self._service, self, fast=fast, target=target)
        worker.progressChanged.connect(self.analysisProgress)
        worker.analysisCompleted.connect(self.analysisCompleted)
        worker.analysisFailed.connect(self.analysisFailed)
        worker.analysisCancelled.connect(self.analysisCancelled)
        worker.finished.connect(self._worker_finished)
        self._worker = worker
        self.analysisStarted.emit(clip.id)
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


__all__ = ["SubjectCutoutController", "SubjectCutoutWorker"]
