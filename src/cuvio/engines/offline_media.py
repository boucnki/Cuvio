"""Médias hors ligne au rendu (V0.14.3).

Un clip dont le fichier a disparu ne doit pas faire planter FFmpeg ni figer le
lecteur : il est retiré du plan de rendu (image noire, son coupé) et le lecteur
dessine par-dessus une mire « Média hors ligne » qui nomme le fichier. L'export,
lui, refuse de partir tant qu'un média utilisé manque (V0.13.11) : on ne publie
pas une mire par accident.
"""

from __future__ import annotations

from typing import Any

from cuvio.core.models import Project, TimelineClip


def offline_media_ids(project: Project) -> set[str]:
    return {media_id for media_id, media in project.media.items() if not media.is_online}


def offline_clips_at(project: Project, position_us: int, offline: set[str] | None = None) -> list[TimelineClip]:
    """Les clips hors ligne sous la tête de lecture, pistes vidéo d'abord."""

    if offline is None:
        offline = offline_media_ids(project)
    if not offline:
        return []
    position = int(position_us)
    found = [
        clip for clip in project.timeline.clips
        if clip.media_id in offline and clip.timeline_start_us <= position < clip.timeline_end_us
    ]
    timeline = project.timeline
    found.sort(key=lambda c: (0 if timeline.is_video_track(c.track) else 1, c.track))
    return found


def strip_offline_clips(project_dict: dict[str, Any], offline: set[str]) -> dict[str, Any]:
    """Copie du dictionnaire du projet sans les clips (et transitions) des
    médias hors ligne. Les clips restants gardent leur place : la durée et les
    positions ne bougent pas."""

    if not offline:
        return project_dict
    timeline = dict(project_dict.get("timeline") or {})
    clips = list(timeline.get("clips") or [])
    removed = {str(c.get("id")) for c in clips if str(c.get("media_id")) in offline}
    if not removed:
        return project_dict
    timeline["clips"] = [c for c in clips if str(c.get("id")) not in removed]
    timeline["transitions"] = [
        t for t in (timeline.get("transitions") or [])
        if str(t.get("outgoing_clip_id")) not in removed
        and str(t.get("incoming_clip_id")) not in removed
    ]
    result = dict(project_dict)
    result["timeline"] = timeline
    return result


__all__ = ["offline_clips_at", "offline_media_ids", "strip_offline_clips"]
