"""Inversion d'un passage en arrière-plan (V0.10.10)."""

from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal, Slot

from cuvio.core.models import MediaAsset
from cuvio.services.reverse_service import render_reversed


class ReverseJob(QObject):
    """Fabrique un fichier inversé dans un fil séparé.

    ``finished(chemin, erreur)`` arrive dans le fil de l'interface (connexion
    Qt en file d'attente), ``progress(pourcentage)`` pendant le travail.
    """

    finished = Signal(str, str)
    progress = Signal(float)
    # Émis depuis le fil de travail ; reçus par cet objet (fil de
    # l'interface) puis relayés : les modifications du projet et les messages
    # se font toujours dans le fil de l'interface (V0.10.10.1).
    _worker_done = Signal(str, str)
    _worker_progress = Signal(float)

    def __init__(self, media: MediaAsset, start_us: int, end_us: int, destination: Path) -> None:
        super().__init__()
        self.media = media
        self.start_us = int(start_us)
        self.end_us = int(end_us)
        self.destination = Path(destination)
        self.stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._worker_done.connect(self._relay_done, Qt.ConnectionType.QueuedConnection)
        self._worker_progress.connect(self._relay_progress, Qt.ConnectionType.QueuedConnection)

    @Slot(str, str)
    def _relay_done(self, path: str, error: str) -> None:
        self.finished.emit(path, error)

    @Slot(float)
    def _relay_progress(self, value: float) -> None:
        self.progress.emit(value)

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        try:
            path = render_reversed(
                self.media, self.start_us, self.end_us, self.destination,
                progress=self._worker_progress.emit, stop=self.stop,
            )
            self._worker_done.emit(str(path), "")
        except Exception as exc:  # noqa: BLE001 - message montré à l'utilisateur
            self._worker_done.emit("", str(exc))


__all__ = ["ReverseJob"]
