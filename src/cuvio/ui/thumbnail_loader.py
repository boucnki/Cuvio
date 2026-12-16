"""Small QRunnable adapter around :mod:`cuvio.services.thumbnail_service`."""
from __future__ import annotations

from PySide6.QtCore import QObject, QRunnable, Signal

from cuvio.core.models import MediaAsset
from cuvio.services.thumbnail_service import ThumbnailService


class ThumbnailTaskSignals(QObject):
    finished = Signal(object, str)


class ThumbnailTask(QRunnable):
    def __init__(
        self,
        service: ThumbnailService,
        request_id: object,
        media: MediaAsset,
        position_us: int | None = None,
    ) -> None:
        super().__init__()
        self.service = service
        self.request_id = request_id
        self.media = media
        self.position_us = position_us
        self.signals = ThumbnailTaskSignals()

    def run(self) -> None:
        try:
            path = self.service.load_or_generate(self.media, self.position_us)
        except Exception:
            path = ""
        self.signals.finished.emit(self.request_id, path)
