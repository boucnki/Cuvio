"""Rotation des vidéos de téléphone (V0.10.8).

Un téléphone tenu droit enregistre une image 3840x2160 marquée « tourner de
90° ». FFmpeg la décode déjà tournée (2160x3840). Avant V0.10.8, Cuvio
gardait la taille 3840x2160 et la voie GPU complète des proxys (V0.10.5) ne
tournait pas l'image : la vidéo apparaissait couchée.

``ensure_media_rotation`` met à jour les médias des projets plus anciens
(rotation inconnue) : une lecture ffprobe rapide par vidéo, une seule fois.
"""

from __future__ import annotations

import json
import subprocess

from cuvio.core.models import MediaAsset, Project
from cuvio.infrastructure.ffmpeg_tools import HIDDEN_PROCESS_FLAGS, FFmpegTools
from cuvio.infrastructure.ffprobe_service import stream_rotation


def probe_rotation(media: MediaAsset, tools: FFmpegTools | None = None) -> int | None:
    ffprobe = (tools or FFmpegTools.locate()).ffprobe
    if not ffprobe:
        return None
    try:
        result = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "v:0", "-print_format", "json",
             "-show_streams", media.source_path],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=20, check=False, creationflags=HIDDEN_PROCESS_FLAGS,
        )
        streams = json.loads(result.stdout or "{}").get("streams") or []
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    if result.returncode != 0 or not streams:
        return None
    return stream_rotation(streams[0])


def ensure_media_rotation(project: Project, tools: FFmpegTools | None = None) -> list[str]:
    """Renseigne la rotation des vidéos qui ne l'ont pas ; renvoie les noms
    des médias redressés (taille échangée)."""

    fixed: list[str] = []
    for media in project.media.values():
        if media.rotation is not None:
            continue
        if not media.has_video or media.is_image or not media.is_online:
            media.rotation = 0 if not media.has_video or media.is_image else None
            continue
        rotation = probe_rotation(media, tools)
        if rotation is None:
            continue
        media.rotation = rotation
        if rotation % 180 == 90 and media.width > media.height:
            media.width, media.height = media.height, media.width
            fixed.append(media.filename)
    return fixed


__all__ = ["ensure_media_rotation", "probe_rotation"]
