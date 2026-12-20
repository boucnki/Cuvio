"""Reconnaissance des personnes qui parlent, en arrière-plan (V0.13.3)."""

from __future__ import annotations

import tempfile
import threading
from pathlib import Path

from PySide6.QtCore import QObject, QThread, Signal

from cuvio.core.models import Project
from cuvio.services.diagnostic_service import diagnostic_log


class SpeakerWorker(QThread):
    progressChanged = Signal(int, str)
    detected = Signal(object)          # dict : résultat
    detectionFailed = Signal(str)

    def __init__(self, project: Project, num_speakers: int | None, tools=None,
                 parent=None) -> None:
        super().__init__(parent)
        self._project = Project.from_dict(project.to_dict(include_sequences=False))
        self._num_speakers = num_speakers
        self._tools = tools
        self.cancel_event = threading.Event()
        self._engine = None

    def cancel(self) -> None:
        self.cancel_event.set()
        if self._engine is not None:
            self._engine.cancel()

    def run(self) -> None:
        import time

        from cuvio.engines.export_engine import ExportEngine
        from cuvio.services.speaker_assign import detection_units
        from cuvio.services.speaker_service import (
            SpeakerError,
            diarize,
            load_wav_mono16k,
            sentence_breaks,
        )

        started = time.monotonic()
        project = self._project
        cues = sorted(project.subtitles, key=lambda cue: (cue.start_us, cue.end_us))
        units, texts, owners = detection_units(cues)
        try:
            if not units:
                raise SpeakerError("Transcrivez d’abord le montage.")
            self._engine = ExportEngine(self._tools) if self._tools else ExportEngine()
            with tempfile.TemporaryDirectory(prefix="cutdeck_voix_", ignore_cleanup_errors=True) as folder:
                path = Path(folder) / "voix.wav"
                self._engine.render_audio_mix(
                    project, path,
                    progress_callback=lambda percent, _m: self.progressChanged.emit(
                        round(percent * 0.05), "Préparation du son…"),
                    cancel_event=self.cancel_event,
                )
                samples = load_wav_mono16k(path)
            if self.cancel_event.is_set():
                raise SpeakerError("Reconnaissance annulée.")
            result = diarize(
                samples, units, num_speakers=self._num_speakers,
                breaks=sentence_breaks(texts),
                progress=lambda percent, message: self.progressChanged.emit(percent, message),
                cancel_event=self.cancel_event,
            )
        except SpeakerError as exc:
            self.detectionFailed.emit(str(exc))
            return
        except Exception as exc:  # noqa: BLE001 - filet du fil de travail
            diagnostic_log("speaker_detection_error", level="ERROR", error=repr(exc)[-1500:])
            self.detectionFailed.emit(f"Reconnaissance impossible : {exc}")
            return
        diagnostic_log(
            "speaker_detection_done", units=len(units), pieces=result.pieces,
            speakers=result.count, requested=self._num_speakers,
            refined_words=result.refined, overlap_words=sum(result.unit_overlap),
            elapsed_s=round(time.monotonic() - started, 1),
        )
        self.detected.emit({
            "cues": cues,
            "units": units,
            "owners": owners,
            "labels": result.unit_speakers,
            "count": result.count,
            "overlap": list(result.unit_overlap),
        })


class SpeakerController(QObject):
    started = Signal()
    progress = Signal(int, str)
    detected = Signal(object)
    failed = Signal(str)
    finished = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._worker: SpeakerWorker | None = None

    @property
    def is_running(self) -> bool:
        return self._worker is not None and self._worker.isRunning()

    def start(self, project: Project, num_speakers: int | None = None, tools=None) -> bool:
        if self.is_running:
            self.failed.emit("Une reconnaissance est déjà en cours.")
            return False
        if not project.subtitles:
            self.failed.emit("Transcrivez d’abord le montage.")
            return False
        worker = SpeakerWorker(project, num_speakers, tools, self)
        worker.progressChanged.connect(self.progress)
        worker.detected.connect(self.detected)
        worker.detectionFailed.connect(self.failed)
        worker.finished.connect(self._done)
        self._worker = worker
        diagnostic_log("speaker_detection_requested", requested=num_speakers,
                       cues=len(project.subtitles))
        self.started.emit()
        worker.start()
        return True

    def cancel(self) -> None:
        if self._worker is not None:
            self._worker.cancel()

    def wait(self, timeout_ms: int = 10_000) -> None:
        if self._worker is not None:
            self._worker.wait(timeout_ms)

    def _done(self) -> None:
        worker, self._worker = self._worker, None
        if worker is not None:
            worker.deleteLater()
        self.finished.emit()


__all__ = ["SpeakerController", "SpeakerWorker"]
