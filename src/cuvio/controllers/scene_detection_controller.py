from __future__ import annotations

import threading
import time
from copy import deepcopy
from typing import Any

from PySide6.QtCore import QObject, QThread, Signal

from cuvio.core.exceptions import AnalysisCancelled, AnalysisError
from cuvio.core.models import Project
from cuvio.engines.ai import SceneDetectionConfig
from cuvio.services.diagnostic_service import diagnostic_log
from cuvio.services.scene_detection_service import SceneDetectionService
from cuvio.services.preview_proxy_service import PreviewProxyService


class SceneDetectionWorker(QThread):
    progressChanged = Signal(int)
    analysisCompleted = Signal(object)
    analysisFailed = Signal(str)
    analysisCancelled = Signal()

    def __init__(
        self,
        media,
        clip,
        config,
        fps_numerator: int,
        fps_denominator: int,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._media = deepcopy(media)
        self._clip = deepcopy(clip)
        self._config = config
        self._fps_numerator = max(1, int(fps_numerator))
        self._fps_denominator = max(1, int(fps_denominator))
        self._cancel_event = threading.Event()
        self._service = SceneDetectionService()

    def cancel(self) -> None:
        self._cancel_event.set()
        self._service.cancel()

    def run(self) -> None:
        started_at = time.monotonic()
        try:
            analysis_path = self._preferred_analysis_path()
            result = self._service.analyze(
                self._media,
                self._clip,
                self._config,
                analysis_path=analysis_path,
                hardware_decode=analysis_path is None,
                progress=self.progressChanged.emit,
                cancel_event=self._cancel_event,
            )
        except AnalysisCancelled:
            diagnostic_log(
                "scene_detection_worker_cancelled",
                clip_id=self._clip.id,
                duration_ms=round((time.monotonic() - started_at) * 1_000),
            )
            self.analysisCancelled.emit()
        except (AnalysisError, OSError, ValueError) as exc:
            diagnostic_log(
                "scene_detection_worker_failed",
                level="ERROR",
                clip_id=self._clip.id,
                error=repr(exc),
                duration_ms=round((time.monotonic() - started_at) * 1_000),
            )
            self.analysisFailed.emit(str(exc))
        except Exception as exc:
            diagnostic_log(
                "scene_detection_unexpected_error",
                level="ERROR",
                error=repr(exc),
            )
            self.analysisFailed.emit(f"Erreur inattendue pendant l’analyse : {exc}")
        else:
            if self._cancel_event.is_set():
                self.analysisCancelled.emit()
            else:
                self.analysisCompleted.emit(result)

    def _preferred_analysis_path(self):
        proxy_service = PreviewProxyService()
        proxy = proxy_service.cached_proxy(
            self._media,
            self._fps_numerator,
            self._fps_denominator,
        )
        if proxy is not None:
            return proxy
        if not proxy_service.needs_proxy(self._media):
            return None

        destination = proxy_service.proxy_path(
            self._media,
            self._fps_numerator,
            self._fps_denominator,
        )
        temporary = destination.with_suffix(".tmp.mp4")
        # Adding a heavy clip starts its proxy in the background.  If that job
        # is already active, avoid decoding the 4K/HEVC source a second time.
        if not temporary.is_file():
            return None
        diagnostic_log(
            "scene_detection_waiting_for_proxy",
            clip_id=self._clip.id,
            proxy=str(destination),
        )
        deadline = time.monotonic() + 90.0
        while time.monotonic() < deadline:
            if self._cancel_event.wait(0.25):
                raise AnalysisCancelled()
            proxy = proxy_service.cached_proxy(
                self._media,
                self._fps_numerator,
                self._fps_denominator,
            )
            if proxy is not None:
                diagnostic_log(
                    "scene_detection_proxy_ready",
                    clip_id=self._clip.id,
                    proxy=str(proxy),
                )
                return proxy
            if not temporary.is_file():
                break
        return None


class SceneDetectionController(QObject):
    analysisStarted = Signal()
    analysisProgress = Signal(int)
    analysisCompleted = Signal(object)
    analysisFailed = Signal(str)
    analysisCancelled = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._worker: SceneDetectionWorker | None = None

    @property
    def is_running(self) -> bool:
        return self._worker is not None and self._worker.isRunning()

    def start(self, project: Project, clip_id: str, parameters: dict[str, Any]) -> None:
        if self.is_running:
            self.analysisFailed.emit("Une détection de scènes est déjà en cours.")
            return
        index = project.timeline.clip_index(clip_id)
        if index < 0:
            self.analysisFailed.emit("Le clip sélectionné n’existe plus.")
            return
        clip = project.timeline.clips[index]
        media = project.media.get(clip.media_id)
        if media is None:
            self.analysisFailed.emit("Le média du clip sélectionné n’existe plus.")
            return
        if not media.has_video:
            self.analysisFailed.emit("Le clip sélectionné ne possède aucune vidéo.")
            return

        diagnostic_log(
            "scene_detection_requested",
            clip_id=clip.id,
            media_id=media.id,
            media=media.filename,
            source_in_us=clip.source_in_us,
            source_out_us=clip.source_out_us,
            timeline_start_us=clip.timeline_start_us,
            sequence_fps=[
                project.settings.fps_numerator,
                project.settings.fps_denominator,
            ],
            parameters=parameters,
        )

        worker = SceneDetectionWorker(
            media,
            clip,
            SceneDetectionConfig.from_dict(parameters),
            project.settings.fps_numerator,
            project.settings.fps_denominator,
            self,
        )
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
