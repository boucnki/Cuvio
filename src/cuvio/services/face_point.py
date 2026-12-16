"""Visage principal d'une image (V0.10.4).

Utilisé par « Zoom sur le visage » et « Censure » : une seule image, lue à un
instant de la source, analysée par le même détecteur que le floutage des
visages (YuNet si disponible, sinon Haar).
"""

from __future__ import annotations

from dataclasses import dataclass

from cuvio.core.models.media import MediaAsset


@dataclass(frozen=True)
class FaceBox:
    """Boîte du visage, en fraction de l'image (0..1)."""

    x: float
    y: float
    w: float
    h: float

    @property
    def centre(self) -> tuple[float, float]:
        return self.x + self.w / 2.0, self.y + self.h / 2.0

    def grown(self, factor_w: float, factor_h: float) -> "FaceBox":
        cx, cy = self.centre
        w = min(1.0, self.w * factor_w)
        h = min(1.0, self.h * factor_h)
        x = max(0.0, min(1.0 - w, cx - w / 2.0))
        y = max(0.0, min(1.0 - h, cy - h / 2.0))
        return FaceBox(x, y, w, h)


def largest_face(media: MediaAsset, source_time_us: int, *, width: int = 640) -> FaceBox | None:
    import cv2
    import numpy as np

    from cuvio.services.face_blur_service import _Detector, shared_service

    src_w = max(2, int(media.width or 1920))
    src_h = max(2, int(media.height or 1080))
    height = max(2, int(round(width * src_h / src_w / 2)) * 2)
    service = shared_service()
    frame = service._grab_frame(np, media, int(source_time_us), width, height)
    if frame is None:
        return None
    detector = _Detector(cv2, width, height)
    found = detector.detect(frame, width, height, signatures=False)
    if not found:
        return None
    sample = max((item[0] for item in found), key=lambda s: s.w * s.h)
    return FaceBox(float(sample.x), float(sample.y), float(sample.w), float(sample.h))


__all__ = ["FaceBox", "largest_face"]
