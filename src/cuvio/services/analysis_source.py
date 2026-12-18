"""Source vidéo des analyses IA (V0.8.3.1).

Les analyses (visages, suivi de sujet) n'ont besoin que de petites images.
Décoder une vidéo de téléphone 4K HEVC en logiciel pour les obtenir coûte
cher (10 à 20 images/s sur un portable).  On lit donc, dans l'ordre :

1. le proxy d'aperçu déjà créé pour la lecture (960x540, H.264, SDR) quand il
   est assez grand pour l'analyse ;
2. sinon la source, avec décodage matériel (``-hwaccel auto``) — l'appelant
   relance en logiciel si FFmpeg échoue.

Le proxy garde les horodatages de la source : les temps restent identiques.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from cuvio.services.hardware_profile import decode_hwaccel_arguments
from cuvio.core.models import MediaAsset

# Cadences possibles des proxys (cadence de la séquence, plafonnée à 30 i/s).
_PROXY_RATES = ((30, 1), (25, 1), (24, 1), (30000, 1001), (24000, 1001), (20, 1), (15, 1))
_PROXY_MAX = (960, 540)


@dataclass(frozen=True, slots=True)
class AnalysisInput:
    path: str
    hardware: bool      # ajouter « -hwaccel auto » avant « -i »
    proxy: bool
    codec: str = ""

    def input_args(self, hardware: bool | None = None) -> list[str]:
        use = self.hardware if hardware is None else hardware
        return (decode_hwaccel_arguments(self.codec or None) if use else []) + ["-i", self.path]


def _proxy_long_side(media: MediaAsset) -> float:
    factor = min(_PROXY_MAX[0] / max(1, media.width), _PROXY_MAX[1] / max(1, media.height), 1.0)
    return max(media.width, media.height) * factor


def cached_preview_proxy(media: MediaAsset) -> Path | None:
    try:
        from cuvio.services.preview_proxy_service import PreviewProxyService

        root = PreviewProxyService._default_cache_root()  # noqa: SLF001 - même dossier
        service = PreviewProxyService.__new__(PreviewProxyService)
        service.cache_root = root
        for numerator, denominator in _PROXY_RATES:
            path = service.cached_proxy(media, numerator, denominator)
            if path is not None:
                return path
    except Exception:  # noqa: BLE001 - un proxy introuvable n'est jamais bloquant
        return None
    return None


def analysis_input(media: MediaAsset, needed_long_side: int) -> AnalysisInput:
    """Meilleure entrée FFmpeg pour analyser ``media`` en ``needed_long_side`` px."""

    heavy = (
        max(media.width, media.height) > 1920
        or str(media.video_codec or "").casefold() in {"hevc", "h265", "av1", "vp9"}
    )
    if os.environ.get("CUVIO_ANALYSIS_NO_PROXY") != "1" and heavy \
            and _proxy_long_side(media) >= 0.8 * needed_long_side:
        proxy = cached_preview_proxy(media)
        if proxy is not None:
            return AnalysisInput(str(proxy), False, True)
    return AnalysisInput(str(media.source_path), heavy, False, str(media.video_codec or ""))


__all__ = ["AnalysisInput", "analysis_input", "cached_preview_proxy"]
