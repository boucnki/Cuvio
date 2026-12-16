"""Lecture des métadonnées hors interface. Le projet reste dans le fil Qt."""
from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, Signal

from cuvio.core.exceptions import CuvioError
from cuvio.core.models import Project
from cuvio.services.media_library import MediaLibrary


class _Signals(QObject):
    progress = Signal(int)
    completed = Signal(object, object, int, object)


class ImportJob(QRunnable):
    def __init__(self, project: Project, paths: list[str]):
        super().__init__()
        self.signals = _Signals()
        # Ne jamais lire ou écrire ce projet depuis run(). Le fil Qt vérifie
        # l'identité à la livraison, même si le même projet a été rouvert.
        self.destination = project
        self.known = {m.source_path.casefold() for m in project.media.values()}
        self.paths = tuple(paths)
        self.cancelled = threading.Event()

    def run(self):
        assets, errors = [], []
        duplicates = 0
        try:
            library = MediaLibrary()
            scratch = Project()
            for index, path in enumerate(self.paths):
                if self.cancelled.is_set():
                    break
                try:
                    resolved = str(Path(path).expanduser().resolve())
                    key = resolved.casefold()
                    if key in self.known:
                        duplicates += 1
                    else:
                        asset, _ = library.import_file(scratch, resolved)
                        scratch.media.clear()
                        assets.append(asset)
                        self.known.add(key)
                except (CuvioError, OSError, ValueError, RuntimeError) as exc:
                    errors.append(f"{Path(path).name} — {exc}")
                self.signals.progress.emit(index + 1)
        except Exception as exc:  # Ne pas laisser un dialogue en attente sur une erreur du lecteur.
            errors.append(str(exc))
        finally:
            self.signals.completed.emit(self, assets, duplicates, errors)
