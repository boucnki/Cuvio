from __future__ import annotations

import threading
import time
from copy import deepcopy
from typing import Any

from PySide6.QtCore import QObject, QThread, Signal

from cuvio.core.exceptions import AnalysisCancelled, AnalysisError
from cuvio.core.models import Project
from cuvio.engines.ai import SilenceAnalysisConfig
from cuvio.services.diagnostic_service import diagnostic_log
from cuvio.services.silence_analysis_service import SilenceAnalysisService


class SilenceAnalysisWorker(QThread):
    progressChanged = Signal(int)
    analysisCompleted = Signal(object)
    analysisFailed = Signal(str)
    analysisCancelled = Signal()

    def __init__(self, media, clip, config, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._media = deepcopy(media)
        self._clip = deepcopy(clip)
        self._config = config
        self._cancel_event = threading.Event()
        self._service = SilenceAnalysisService()

    def cancel(self) -> None:
        self._cancel_event.set()
        self._service.cancel()

    def run(self) -> None:
        started_at = time.monotonic()
        try:
            result = self._service.analyze(
                self._media,
                self._clip,
                self._config,
                progress=self.progressChanged.emit,
                cancel_event=self._cancel_event,
            )
        except AnalysisCancelled:
            diagnostic_log(
                "silence_analysis_worker_cancelled",
                clip_id=self._clip.id,
                duration_ms=round((time.monotonic() - started_at) * 1_000),
            )
            self.analysisCancelled.emit()
        except (AnalysisError, OSError, ValueError) as exc:
            diagnostic_log(
                "silence_analysis_worker_failed",
                level="ERROR",
                clip_id=self._clip.id,
                error=repr(exc),
                duration_ms=round((time.monotonic() - started_at) * 1_000),
            )
            self.analysisFailed.emit(str(exc))
        except Exception as exc:  # keep a worker failure from terminating Cuvio
            diagnostic_log(
                "silence_analysis_unexpected_error",
                level="ERROR",
                error=repr(exc),
            )
            self.analysisFailed.emit(f"Erreur inattendue pendant l’analyse : {exc}")
        else:
            if self._cancel_event.is_set():
                self.analysisCancelled.emit()
            else:
                self.analysisCompleted.emit(result)


class SilenceAnalysisController(QObject):
    analysisStarted = Signal()
    analysisProgress = Signal(int)
    analysisCompleted = Signal(object)
    analysisFailed = Signal(str)
    analysisCancelled = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._worker: SilenceAnalysisWorker | None = None

    @property
    def is_running(self) -> bool:
        return self._worker is not None and self._worker.isRunning()

    def start(
        self,
        project: Project,
        clip_id: str,
        parameters: dict[str, Any],
    ) -> None:
        if self.is_running:
            self.analysisFailed.emit(
                "Une analyse est déjà en cours. Annulez-la avant d’en lancer une autre."
            )
            return
        index = project.timeline.clip_index(clip_id)
        if index < 0:
            self.analysisFailed.emit("Le clip sélectionné n’existe plus.")
            return
        clip = project.timeline.clips[index]
        if clip.is_freeze_frame:
            self.analysisFailed.emit("Un arrêt sur image ne contient aucun son à analyser.")
            return
        media = project.media.get(clip.media_id)
        if media is None:
            self.analysisFailed.emit("Le média du clip sélectionné n’existe plus.")
            return
        if not media.has_audio:
            self.analysisFailed.emit("Le clip sélectionné ne possède aucun son.")
            return

        config = SilenceAnalysisConfig.from_dict(parameters)
        diagnostic_log(
            "silence_analysis_requested",
            clip_id=clip.id,
            media_id=media.id,
            media=media.filename,
            source_in_us=clip.source_in_us,
            source_out_us=clip.source_out_us,
            timeline_start_us=clip.timeline_start_us,
            parameters=parameters,
        )
        worker = SilenceAnalysisWorker(media, clip, config, self)
        worker.progressChanged.connect(self.analysisProgress)
        worker.analysisCompleted.connect(self.analysisCompleted)
        worker.analysisFailed.connect(self.analysisFailed)
        worker.analysisCancelled.connect(self.analysisCancelled)
        worker.finished.connect(self._worker_finished)
        self._worker = worker
        self.analysisStarted.emit()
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
