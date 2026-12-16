"""Traduction des sous-titres en arrière-plan (V0.13.0)."""

from __future__ import annotations

import threading

from PySide6.QtCore import QObject, QThread, Signal

from cuvio.core.models import SubtitleCue
from cuvio.services.diagnostic_service import diagnostic_log
from cuvio.services.translation_service import (
    PHRASES,
    TranslationError,
    TranslationService,
    shared_translation_service,
)


class TranslationWorker(QThread):
    progressChanged = Signal(int, str)
    translated = Signal(str, object, str)   # cible, sous-titres, source
    translationFailed = Signal(str)

    def __init__(self, service: TranslationService, cues: list[SubtitleCue], source: str,
                 targets: list[str], mode: str, max_lines: int, parent=None) -> None:
        super().__init__(parent)
        self._service = service
        self._cues = [SubtitleCue.from_dict(cue.to_dict()) for cue in cues]
        self._source = source
        self._targets = list(targets)
        self._mode = mode
        self._max_lines = max_lines
        self.cancel_event = threading.Event()

    def run(self) -> None:
        count = len(self._targets)
        for index, target in enumerate(self._targets):
            def progress(percent: int, message: str, i=index) -> None:
                overall = round((i * 100 + percent) / max(1, count))
                prefix = f"[{i + 1}/{count}] " if count > 1 else ""
                self.progressChanged.emit(overall, prefix + message)

            try:
                cues = self._service.translate_cues(
                    self._cues, self._source, target, mode=self._mode,
                    max_lines=self._max_lines, progress=progress,
                    cancel_event=self.cancel_event,
                )
            except TranslationError as exc:
                self.translationFailed.emit(str(exc))
                return
            except Exception as exc:  # noqa: BLE001 - filet du fil de travail
                diagnostic_log("translation_unexpected_error", level="ERROR", error=repr(exc))
                self.translationFailed.emit(f"Erreur inattendue pendant la traduction : {exc}")
                return
            self.translated.emit(target, cues, self._source)


class TranslationController(QObject):
    started = Signal()
    progress = Signal(int, str)
    translated = Signal(str, object, str)
    failed = Signal(str)
    finished = Signal()

    def __init__(self, service: TranslationService | None = None, parent=None) -> None:
        super().__init__(parent)
        self._service = service
        self._worker: TranslationWorker | None = None

    @property
    def is_running(self) -> bool:
        return self._worker is not None and self._worker.isRunning()

    def start(self, cues: list[SubtitleCue], source: str, targets: list[str], *,
              mode: str = PHRASES, max_lines: int = 2) -> bool:
        if self.is_running:
            self.failed.emit("Une traduction est déjà en cours.")
            return False
        if not cues:
            self.failed.emit("Aucun sous-titre à traduire.")
            return False
        service = self._service or shared_translation_service()
        worker = TranslationWorker(service, cues, source, targets, mode, max_lines, self)
        worker.progressChanged.connect(self.progress)
        worker.translated.connect(self.translated)
        worker.translationFailed.connect(self.failed)
        worker.finished.connect(self._done)
        self._worker = worker
        diagnostic_log("translation_requested", source=source, targets=targets, mode=mode,
                       cues=len(cues))
        self.started.emit()
        worker.start()
        return True

    def cancel(self) -> None:
        if self._worker is not None:
            self._worker.cancel_event.set()

    def wait(self, timeout_ms: int = 10_000) -> None:
        if self._worker is not None:
            self._worker.wait(timeout_ms)

    def _done(self) -> None:
        worker, self._worker = self._worker, None
        if worker is not None:
            worker.deleteLater()
        self.finished.emit()


__all__ = ["TranslationController", "TranslationWorker"]
