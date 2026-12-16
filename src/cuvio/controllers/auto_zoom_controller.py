from __future__ import annotations

import threading
import time
from collections import deque
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import QObject, QThread, Signal

from cuvio.core.exceptions import AnalysisCancelled, AnalysisError
from cuvio.core.models import Project
from cuvio.engines.ai import AutoZoomConfig
from cuvio.services.auto_zoom_service import AutoZoomService
from cuvio.services.diagnostic_service import diagnostic_log


class AutoZoomWorker(QThread):
    progressChanged = Signal(int)
    completed = Signal(object, object)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(
        self,
        media,
        clip,
        config,
        sequence_width: int,
        sequence_height: int,
        replace_existing: bool,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._media = deepcopy(media)
        self._clip = deepcopy(clip)
        self._config = config
        self._sequence_width = int(sequence_width)
        self._sequence_height = int(sequence_height)
        self._replace_existing = bool(replace_existing)
        self._cancel_event = threading.Event()
        self._service = AutoZoomService()

    def cancel(self) -> None:
        self._cancel_event.set()
        self._service.cancel()

    def run(self) -> None:
        started_at = time.monotonic()
        try:
            keyframes, result = self._service.generate(
                self._media,
                self._clip,
                self._config,
                sequence_width=self._sequence_width,
                sequence_height=self._sequence_height,
                progress=self.progressChanged.emit,
                cancel_event=self._cancel_event,
                replace_existing=self._replace_existing,
            )
        except AnalysisCancelled:
            diagnostic_log(
                "autozoom_worker_cancelled",
                clip_id=self._clip.id,
                duration_ms=round((time.monotonic() - started_at) * 1_000),
            )
            self.cancelled.emit()
        except (AnalysisError, OSError, ValueError) as exc:
            diagnostic_log(
                "autozoom_worker_failed",
                level="ERROR",
                clip_id=self._clip.id,
                error=repr(exc),
                duration_ms=round((time.monotonic() - started_at) * 1_000),
            )
            self.failed.emit(str(exc))
        except Exception as exc:
            diagnostic_log("autozoom_unexpected_error", level="ERROR", error=repr(exc))
            self.failed.emit(f"Erreur inattendue pendant l’autozoom : {exc}")
        else:
            if self._cancel_event.is_set():
                self.cancelled.emit()
            else:
                diagnostic_log(
                    "autozoom_complete",
                    clip_id=self._clip.id,
                    keyframes=len(keyframes),
                    face_detected=result.face_tracking.detected_frames,
                    duration_ms=round((time.monotonic() - started_at) * 1_000),
                    keyframes_detail=[item.to_dict() for item in keyframes],
                )
                self.completed.emit(keyframes, result)


@dataclass(frozen=True, slots=True)
class AutoZoomJob:
    clip_id: str
    media: object
    clip: object
    config: AutoZoomConfig
    sequence_width: int
    sequence_height: int
    replace_existing: bool


class AutoZoomController(QObject):
    """Serial autozoom queue that leaves the editor available."""

    started = Signal(str)
    progress = Signal(str, int)
    completed = Signal(str, object, object, bool)
    failed = Signal(str, str)
    cancelled = Signal(str)
    queued = Signal(str, int)
    queueChanged = Signal(object, object)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._worker: AutoZoomWorker | None = None
        self._active_job: AutoZoomJob | None = None
        self._pending: deque[AutoZoomJob] = deque()
        self._shutting_down = False

    @property
    def is_running(self) -> bool:
        return self._worker is not None and self._worker.isRunning()

    @property
    def active_clip_id(self) -> str:
        return self._active_job.clip_id if self._active_job is not None else ""

    @property
    def queued_clip_ids(self) -> tuple[str, ...]:
        return tuple(job.clip_id for job in self._pending)

    def start(self, project: Project, clip_id: str, parameters: dict[str, Any]) -> None:
        clip_id = str(clip_id)
        if self._shutting_down:
            return
        if clip_id == self.active_clip_id or clip_id in self.queued_clip_ids:
            self.failed.emit(clip_id, "Ce clip est déjà dans la file d’attente autozoom.")
            return
        index = project.timeline.clip_index(clip_id)
        if index < 0:
            self.failed.emit(clip_id, "Le clip sélectionné n’existe plus.")
            return
        clip = project.timeline.clips[index]
        media = project.media.get(clip.media_id)
        if media is None:
            self.failed.emit(clip_id, "Le média du clip sélectionné n’existe plus.")
            return
        config = AutoZoomConfig(
            intensity_percent=float(parameters.get("intensity_percent", 12.0)),
            minimum_speech_ms=int(parameters.get("minimum_speech_ms", 700)),
            transition_ms=int(parameters.get("transition_ms", 650)),
            face_tracking_enabled=bool(parameters.get("face_tracking_enabled", True)),
        ).normalized()
        job = AutoZoomJob(
            clip_id=clip_id,
            media=deepcopy(media),
            clip=deepcopy(clip),
            config=config,
            sequence_width=project.settings.width,
            sequence_height=project.settings.height,
            replace_existing=bool(parameters.get("replace_existing", True)),
        )
        self._pending.append(job)
        diagnostic_log(
            "autozoom_requested",
            clip_id=clip_id,
            media_id=media.id,
            media=media.filename,
            source_in_us=clip.source_in_us,
            source_out_us=clip.source_out_us,
            timeline_start_us=clip.timeline_start_us,
            parameters=parameters,
            normalized_config={
                "intensity_percent": config.intensity_percent,
                "minimum_speech_ms": config.minimum_speech_ms,
                "transition_ms": config.transition_ms,
                "face_tracking_enabled": config.face_tracking_enabled,
            },
            queue_depth=len(self._pending),
        )
        if self._active_job is None:
            self._start_next()
        else:
            self.queued.emit(clip_id, len(self._pending))
            self._emit_queue_changed()
            diagnostic_log(
                "autozoom_queued",
                clip_id=clip_id,
                position=len(self._pending),
                active_clip_id=self.active_clip_id,
            )

    def cancel(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.cancel()

    def shutdown(self, timeout_ms: int = 4_000) -> None:
        self._shutting_down = True
        self._pending.clear()
        worker = self._worker
        if worker is not None and worker.isRunning():
            worker.cancel()
            worker.wait(max(100, int(timeout_ms)))
        self._worker = None
        self._active_job = None
        self._emit_queue_changed()

    def _start_next(self) -> None:
        if self._shutting_down or self._active_job is not None or not self._pending:
            self._emit_queue_changed()
            return
        job = self._pending.popleft()
        worker = AutoZoomWorker(
            job.media,
            job.clip,
            job.config,
            job.sequence_width,
            job.sequence_height,
            job.replace_existing,
            self,
        )
        worker.progressChanged.connect(
            lambda value, clip_id=job.clip_id: self.progress.emit(clip_id, int(value))
        )
        worker.completed.connect(self._worker_completed)
        worker.failed.connect(self._worker_failed)
        worker.cancelled.connect(self._worker_cancelled)
        worker.finished.connect(self._worker_finished)
        self._active_job = job
        self._worker = worker
        self.started.emit(job.clip_id)
        self._emit_queue_changed()
        diagnostic_log(
            "autozoom_job_started",
            clip_id=job.clip_id,
            queued_remaining=len(self._pending),
            replace_existing=job.replace_existing,
            sequence_size=[job.sequence_width, job.sequence_height],
        )
        worker.start()

    def _worker_completed(self, keyframes, analysis) -> None:
        job = self._active_job
        if job is not None:
            self.completed.emit(
                job.clip_id,
                keyframes,
                analysis,
                job.replace_existing,
            )

    def _worker_failed(self, message: str) -> None:
        job = self._active_job
        if job is not None:
            diagnostic_log(
                "autozoom_job_failed",
                level="ERROR",
                clip_id=job.clip_id,
                message=str(message),
                queued_remaining=len(self._pending),
            )
            self.failed.emit(job.clip_id, str(message))

    def _worker_cancelled(self) -> None:
        job = self._active_job
        if job is not None:
            diagnostic_log(
                "autozoom_job_cancelled",
                clip_id=job.clip_id,
                queued_remaining=len(self._pending),
            )
            self.cancelled.emit(job.clip_id)

    def _worker_finished(self) -> None:
        worker = self.sender()
        if worker is not self._worker:
            return
        self._worker = None
        self._active_job = None
        if isinstance(worker, QThread):
            worker.deleteLater()
        self._start_next()

    def _emit_queue_changed(self) -> None:
        self.queueChanged.emit(self.active_clip_id, self.queued_clip_ids)


__all__ = ["AutoZoomController", "AutoZoomJob"]
