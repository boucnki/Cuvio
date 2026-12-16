"""Export queue (V0.6.1).

Exports run one after the other in the background while editing goes on.
Each job carries a frozen copy of the project taken when it was added, so a
later edit never changes a file already waiting in the queue.
"""
from __future__ import annotations

import threading
import time
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable
from uuid import uuid4

from PySide6.QtCore import QObject, QThread, Signal

from cuvio.core.exceptions import ExportError
from cuvio.services.diagnostic_service import diagnostic_log

WAITING, RUNNING, DONE, FAILED, CANCELLED = "waiting", "running", "done", "failed", "cancelled"
STATUS_LABELS = {
    WAITING: "En attente",
    RUNNING: "En cours",
    DONE: "Terminé",
    FAILED: "Échec",
    CANCELLED: "Annulé",
}


@dataclass
class ExportJob:
    label: str
    output: Path
    settings: object  # ExportSettings
    project: object   # frozen Project copy
    sidecar_path: Path | None = None
    sidecar_cues: list = field(default_factory=list)
    # V0.13.0 : fichiers de sous-titres des autres langues [(chemin, sous-titres)].
    extra_sidecars: list = field(default_factory=list)
    id: str = field(default_factory=lambda: uuid4().hex[:10])
    status: str = WAITING
    progress: int = 0
    message: str = ""
    error: str = ""
    remaining_s: float | None = None   # V0.12.4 : temps restant estimé
    _ref: tuple[float, int] | None = field(default=None, repr=False)

    @property
    def finished(self) -> bool:
        return self.status in (DONE, FAILED, CANCELLED)


def remaining_text(seconds: float) -> str:
    """« ~45 s », « ~3 min 10 s », « ~1 h 05 »."""

    seconds = max(1, int(round(seconds)))
    if seconds < 60:
        return f"~{seconds} s"
    if seconds < 3600:
        minutes, rest = divmod(seconds, 60)
        rest = int(rest / 10.0 + 0.5) * 10
        if rest == 60:
            minutes, rest = minutes + 1, 0
        return f"~{minutes} min {rest:02d} s" if rest else f"~{minutes} min"
    hours, rest = divmod(seconds, 3600)
    return f"~{hours} h {rest // 60:02d}"


class _JobThread(QThread):
    progress = Signal(int, str)
    succeeded = Signal(str)
    failed = Signal(str)

    def __init__(self, engine, job: ExportJob) -> None:
        super().__init__()
        self.engine = engine
        self.job = job
        self.cancel_event = threading.Event()

    def run(self) -> None:
        try:
            result = self.engine.export(
                self.job.project,
                self.job.output,
                progress_callback=lambda value, message: self.progress.emit(value, message),
                cancel_event=self.cancel_event,
                settings=self.job.settings,
            )
            self.succeeded.emit(str(result.output_path))
        except ExportError as exc:
            self.failed.emit(str(exc))
        except Exception as exc:  # noqa: BLE001 - final safety net for the worker thread
            import traceback

            from cuvio.services.diagnostic_service import diagnostic_log

            diagnostic_log("export_unexpected_error", level="ERROR", error=repr(exc),
                           traceback=traceback.format_exc()[-6000:])
            self.failed.emit(f"Erreur inattendue pendant l’export : "
                             f"{type(exc).__name__} {exc}".rstrip())

    def request_cancel(self) -> None:
        self.cancel_event.set()
        self.engine.cancel()


class ExportQueue(QObject):
    """Runs :class:`ExportJob` one at a time."""

    jobAdded = Signal(str)
    jobChanged = Signal(str)
    jobRemoved = Signal(str)
    jobFinished = Signal(str)
    queueIdle = Signal(list)  # ids of the jobs of the finished batch

    def __init__(self, engine_factory: Callable[[], object], parent=None) -> None:
        super().__init__(parent)
        self._engine_factory = engine_factory
        self._engine = None
        self.jobs: list[ExportJob] = []
        self._thread: _JobThread | None = None
        self._finished_since_idle: list[str] = []

    # ------------------------------------------------------------------ queries
    def job(self, job_id: str) -> ExportJob | None:
        return next((job for job in self.jobs if job.id == job_id), None)

    @property
    def running(self) -> ExportJob | None:
        return next((job for job in self.jobs if job.status == RUNNING), None)

    @property
    def busy(self) -> bool:
        return any(job.status in (WAITING, RUNNING) for job in self.jobs)

    def pending_outputs(self) -> set[str]:
        return {
            str(job.output).lower() for job in self.jobs if job.status in (WAITING, RUNNING)
        }

    def overall_progress(self) -> tuple[int, int, int]:
        """(finished, total, percent of the running job) of the current batch."""

        active = [job for job in self.jobs if job.status in (WAITING, RUNNING)]
        batch = active + [self.job(job_id) for job_id in self._finished_since_idle
                          if self.job(job_id) is not None]
        running = self.running
        return (len(batch) - len(active), len(batch), running.progress if running else 0)

    # ---------------------------------------------------------------- actions
    def add(self, job: ExportJob, *, copy_project: bool = True) -> ExportJob:
        if copy_project:
            job.project = deepcopy(job.project)
        self.jobs.append(job)
        diagnostic_log(
            "export_queue_add", job=job.id, label=job.label, output=str(job.output),
            waiting=sum(1 for item in self.jobs if item.status == WAITING),
        )
        self.jobAdded.emit(job.id)
        self._start_next()
        return job

    def cancel(self, job_id: str) -> None:
        job = self.job(job_id)
        if job is None or job.finished:
            return
        if job.status == WAITING:
            job.status = CANCELLED
            job.message = STATUS_LABELS[CANCELLED]
            self._finished_since_idle.append(job.id)
            self.jobChanged.emit(job.id)
            self._check_idle()
            return
        if self._thread is not None and self._thread.job is job:
            job.message = "Annulation en cours…"
            self.jobChanged.emit(job.id)
            self._thread.request_cancel()

    def cancel_all(self) -> None:
        for job in list(self.jobs):
            if job.status == WAITING:
                self.cancel(job.id)
        running = self.running
        if running is not None:
            self.cancel(running.id)

    def remove(self, job_id: str) -> None:
        job = self.job(job_id)
        if job is None or not job.finished:
            return
        self.jobs.remove(job)
        if job_id in self._finished_since_idle:
            self._finished_since_idle.remove(job_id)
        self.jobRemoved.emit(job_id)

    def clear_finished(self) -> None:
        for job in [job for job in self.jobs if job.finished]:
            self.remove(job.id)

    def retry(self, job_id: str) -> None:
        job = self.job(job_id)
        if job is None or job.status not in (FAILED, CANCELLED):
            return
        job.status, job.progress, job.message, job.error = WAITING, 0, "", ""
        self.jobChanged.emit(job.id)
        self._start_next()

    def wait(self, timeout_ms: int = 5000) -> None:
        if self._thread is not None:
            self._thread.wait(timeout_ms)

    # ------------------------------------------------------------- internals
    def _engine_instance(self):
        if self._engine is None:
            self._engine = self._engine_factory()
        return self._engine

    def _start_next(self) -> None:
        if self._thread is not None:
            return
        job = next((item for item in self.jobs if item.status == WAITING), None)
        if job is None:
            return
        job.status = RUNNING
        job.progress = 0
        job.message = "Préparation…"
        job._ref, job.remaining_s = None, None
        thread = _JobThread(self._engine_instance(), job)
        thread.progress.connect(lambda value, message, j=job: self._progress(j, value, message))
        thread.succeeded.connect(lambda output, j=job: self._succeeded(j, output))
        thread.failed.connect(lambda message, j=job: self._failed(j, message))
        thread.finished.connect(self._thread_finished)
        self._thread = thread
        self.jobChanged.emit(job.id)
        thread.start()

    def _progress(self, job: ExportJob, value: int, message: str) -> None:
        value = int(value)
        now = time.monotonic()
        # V0.12.4 : temps restant d'après l'avancement réel (une étape qui
        # repart de 0 — repli processeur, préparation — relance l'estimation).
        if job._ref is None or value < job._ref[1]:
            job._ref = (now, value)
            job.remaining_s = None
        else:
            started, first = job._ref
            elapsed, done = now - started, value - first
            if done >= 2 and elapsed >= 2.0 and value < 100:
                job.remaining_s = elapsed * (100 - value) / done
        job.progress = value
        job.message = message
        if job.remaining_s is not None and value < 100:
            job.message = f"{message} — encore {remaining_text(job.remaining_s)}"
        self.jobChanged.emit(job.id)

    def _succeeded(self, job: ExportJob, output: str) -> None:
        job.status = DONE
        job.progress = 100
        job.message = STATUS_LABELS[DONE]
        job.output = Path(output)
        self._write_sidecar(job)
        self._finish(job)

    def _failed(self, job: ExportJob, message: str) -> None:
        if message == "Export annulé.":
            job.status = CANCELLED
            job.message = STATUS_LABELS[CANCELLED]
        else:
            job.status = FAILED
            job.message = STATUS_LABELS[FAILED]
            job.error = message
        self._finish(job)

    def _finish(self, job: ExportJob) -> None:
        self._finished_since_idle.append(job.id)
        diagnostic_log("export_queue_job_end", job=job.id, status=job.status,
                       output=str(job.output))
        self.jobChanged.emit(job.id)
        self.jobFinished.emit(job.id)

    def _write_sidecar(self, job: ExportJob) -> None:
        from cuvio.services.subtitle_service import SubtitleFormatError, save_subtitles

        files = ([(job.sidecar_path, job.sidecar_cues)] if job.sidecar_path is not None else [])
        files += list(job.extra_sidecars or [])
        for path, cues in files:
            try:
                save_subtitles(Path(path), cues)
                diagnostic_log("subtitle_sidecar_written", path=str(path), count=len(cues))
            except (SubtitleFormatError, OSError) as exc:
                job.error = f"Vidéo exportée, mais fichier de sous-titres impossible : {exc}"

    def _thread_finished(self) -> None:
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.deleteLater()
        self._start_next()
        self._check_idle()

    def _check_idle(self) -> None:
        if self._thread is None and not self.busy:
            batch, self._finished_since_idle = list(self._finished_since_idle), []
            self.queueIdle.emit(batch)


__all__ = [
    "CANCELLED", "DONE", "ExportJob", "ExportQueue", "FAILED", "RUNNING",
    "STATUS_LABELS", "WAITING",
]
