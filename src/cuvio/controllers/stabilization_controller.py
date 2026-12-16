"""Background motion analysis for the stabilisation tool (V0.7.0)."""
from __future__ import annotations

import threading
import time
from copy import deepcopy

from PySide6.QtCore import QObject, QThread, Signal

from cuvio.core.exceptions import AnalysisCancelled, AnalysisError
from cuvio.core.models import Project
from cuvio.engines.ai.stabilization import (
    STABILIZE_MODES,
    automatic_zoom,
    estimated_reduction,
)
from cuvio.services.diagnostic_service import diagnostic_log
from cuvio.services.stabilization_service import StabilizationService, shared_service


class StabilizationWorker(QThread):
    progressChanged = Signal(int)
    analysisCompleted = Signal(object)
    analysisFailed = Signal(str)
    analysisCancelled = Signal()

    def __init__(self, media, clip, service: StabilizationService, parent=None) -> None:
        super().__init__(parent)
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
            analysis, key = self._service.analyze(
                self._media,
                self._clip,
                progress=self.progressChanged.emit,
                cancel_event=self._cancel_event,
            )
            zooms = {
                mode: automatic_zoom(
                    analysis, mode, self._clip.source_in_us, self._clip.source_out_us
                )
                for mode in STABILIZE_MODES
            }
            reductions = {
                mode: estimated_reduction(analysis, mode, zooms[mode])
                for mode in STABILIZE_MODES
            }
        except AnalysisCancelled:
            self.analysisCancelled.emit()
        except (AnalysisError, OSError, ValueError) as exc:
            diagnostic_log("stabilization_failed", level="ERROR", clip_id=self._clip.id,
                           error=repr(exc))
            self.analysisFailed.emit(str(exc))
        except Exception as exc:  # noqa: BLE001 - worker safety net
            diagnostic_log("stabilization_unexpected_error", level="ERROR", error=repr(exc))
            self.analysisFailed.emit(f"Erreur inattendue pendant l’analyse : {exc}")
        else:
            if self._cancel_event.is_set():
                self.analysisCancelled.emit()
                return
            diagnostic_log(
                "stabilization_ready", clip_id=self._clip.id, zooms=zooms,
                reductions={k: round(v, 3) for k, v in reductions.items()},
                shake_percent=round(analysis.shake_score(), 3),
                duration_ms=round((time.monotonic() - started) * 1000),
            )
            self.analysisCompleted.emit(
                {
                    "clip_id": self._clip.id,
                    "key": key,
                    "zooms": zooms,
                    "reductions": reductions,
                    "shake_percent": analysis.shake_score(),
                }
            )


class StabilizationController(QObject):
    analysisStarted = Signal(str)
    analysisProgress = Signal(int)
    analysisCompleted = Signal(object)
    analysisFailed = Signal(str)
    analysisCancelled = Signal()

    def __init__(self, parent: QObject | None = None, service: StabilizationService | None = None) -> None:
        super().__init__(parent)
        self._service = service or shared_service()
        self._worker: StabilizationWorker | None = None

    @property
    def is_running(self) -> bool:
        return self._worker is not None and self._worker.isRunning()

    def start(self, project: Project, clip_id: str) -> None:
        if self.is_running:
            self.analysisFailed.emit("Une analyse de stabilisation est déjà en cours.")
            return
        index = project.timeline.clip_index(clip_id)
        if index < 0:
            self.analysisFailed.emit("Le clip sélectionné n’existe plus.")
            return
        clip = project.timeline.clips[index]
        media = project.media.get(clip.media_id)
        if media is None or not media.has_video or media.is_image or clip.is_freeze_frame:
            self.analysisFailed.emit("La stabilisation demande un clip vidéo.")
            return
        diagnostic_log("stabilization_requested", clip_id=clip.id, media=media.filename,
                       source_in_us=clip.source_in_us, source_out_us=clip.source_out_us)
        worker = StabilizationWorker(media, clip, self._service, self)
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


__all__ = ["StabilizationController", "StabilizationWorker"]
