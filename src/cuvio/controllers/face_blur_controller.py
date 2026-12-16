"""Background face analysis for the face-blur tool (V0.8.0)."""
from __future__ import annotations

import threading
import time
from copy import deepcopy

from PySide6.QtCore import QObject, QThread, Signal

from cuvio.core.exceptions import AnalysisCancelled, AnalysisError
from cuvio.core.models import Project
from cuvio.services.diagnostic_service import diagnostic_log
from cuvio.services.face_blur_service import FaceBlurService, shared_service


class FaceAnalysisWorker(QThread):
    progressChanged = Signal(int)
    analysisCompleted = Signal(object)
    analysisFailed = Signal(str)
    analysisCancelled = Signal()

    def __init__(self, media, clip, service: FaceBlurService, parent=None) -> None:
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
                self._media, self._clip,
                progress=self.progressChanged.emit,
                cancel_event=self._cancel_event,
            )
        except AnalysisCancelled:
            self.analysisCancelled.emit()
        except (AnalysisError, OSError, ValueError) as exc:
            diagnostic_log("face_blur_failed", level="ERROR", clip_id=self._clip.id, error=repr(exc))
            self.analysisFailed.emit(str(exc))
        except Exception as exc:  # noqa: BLE001 - worker safety net
            diagnostic_log("face_blur_unexpected_error", level="ERROR", error=repr(exc))
            self.analysisFailed.emit(f"Erreur inattendue pendant l’analyse : {exc}")
        else:
            if self._cancel_event.is_set():
                self.analysisCancelled.emit()
                return
            clip = self._clip
            people = [
                person for person in analysis.persons()
                if person.seconds_between(clip.source_in_us, clip.source_out_us,
                                          analysis.sample_interval_us) > 0
            ]
            sure = [person for person in people if person.confident]
            diagnostic_log(
                "face_blur_ready", clip_id=clip.id, persons=len(sure),
                doubtful=len(people) - len(sure), detector=analysis.detector,
                people=[{"id": p.person_id, "tracks": list(p.track_ids), "samples": p.samples,
                         "score": round(p.score, 3)} for p in people],
                duration_ms=round((time.monotonic() - started) * 1000),
            )
            self.analysisCompleted.emit({
                "clip_id": clip.id,
                "key": key,
                "persons": len(sure),
                "doubtful": len(people) - len(sure),
            })


class FaceBlurController(QObject):
    analysisStarted = Signal(str)
    analysisProgress = Signal(int)
    analysisCompleted = Signal(object)
    analysisFailed = Signal(str)
    analysisCancelled = Signal()

    def __init__(self, parent: QObject | None = None, service: FaceBlurService | None = None) -> None:
        super().__init__(parent)
        self._service = service or shared_service()
        self._worker: FaceAnalysisWorker | None = None

    @property
    def is_running(self) -> bool:
        return self._worker is not None and self._worker.isRunning()

    def start(self, project: Project, clip_id: str) -> None:
        if self.is_running:
            self.analysisFailed.emit("Une analyse de visages est déjà en cours.")
            return
        index = project.timeline.clip_index(clip_id)
        if index < 0:
            self.analysisFailed.emit("Le clip sélectionné n’existe plus.")
            return
        clip = project.timeline.clips[index]
        media = project.media.get(clip.media_id)
        if media is None or not media.has_video or media.is_image or clip.is_freeze_frame:
            self.analysisFailed.emit("La détection de visages demande un clip vidéo.")
            return
        diagnostic_log("face_blur_requested", clip_id=clip.id, media=media.filename,
                       source_in_us=clip.source_in_us, source_out_us=clip.source_out_us)
        worker = FaceAnalysisWorker(media, clip, self._service, self)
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


__all__ = ["FaceAnalysisWorker", "FaceBlurController"]
