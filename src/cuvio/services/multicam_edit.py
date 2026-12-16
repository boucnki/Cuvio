"""V0.19.0 : séquence multicam — construction et changement d'angle.

La séquence garde dans ``Timeline.multicam`` la liste des angles (caméras) et
de leurs départs sur la séquence (``start_us``). Un plan de V1 porte son angle
(``TimelineClip.multicam_angle``) ; changer d'angle = même place dans la
timeline, autre média, point d'entrée recalculé : ``source_in = début du plan −
départ de l'angle``. Le son (micro choisi, et chaque micro à part) est posé en
continu sur les pistes audio ; le son des caméras sur V1 est coupé.

Fonctions pures : pas d'interface, pas d'annulation (le contrôleur s'en charge).
"""

from __future__ import annotations

from uuid import uuid4

from cuvio.core.models.clip import TimelineClip
from cuvio.core.models.timeline import AUDIO_TRACK_FIRST, MAX_AUDIO_TRACKS

MIN_SEGMENT_US = 200_000


class MulticamError(ValueError):
    """Changement d'angle impossible (expliqué en français)."""


def angles(timeline) -> list[dict]:
    return list((timeline.multicam or {}).get("angles") or [])


def video_angles(timeline) -> list[int]:
    return [i for i, a in enumerate(angles(timeline)) if a.get("video", True)]


def is_multicam(timeline) -> bool:
    return bool(video_angles(timeline))


def angle_span(angle: dict) -> tuple[int, int]:
    start = int(angle.get("start_us", 0))
    return start, start + int(angle.get("duration_us", 0))


def covers(angle: dict, start_us: int, end_us: int) -> bool:
    lo, hi = angle_span(angle)
    return lo <= start_us + 1 and end_us <= hi + 1


def fill_scale(media, width: int, height: int, max_zoom: float = 1.6) -> float:
    """Agrandissement pour remplir le cadre (sans dépasser ``max_zoom``)."""

    from cuvio.core.transform_geometry import fit_fill_scale_percent

    if media is None or not media.width or not media.height:
        return 100.0
    cover = fit_fill_scale_percent(media.width, media.height, width, height, fill=True)
    return round(cover, 3) if 101.0 < cover <= max_zoom * 100 else 100.0


def plan_segments(angle_list: list[dict], preferred: int, end_us: int) -> list[tuple[int, int, int]]:
    """(début, fin, angle) qui recouvrent [0, end_us] : l'angle préféré là où il
    filme, ailleurs l'angle qui filme le plus longtemps à partir de là."""

    usable = [i for i, a in enumerate(angle_list) if a.get("video", True)]
    if not usable:
        return []
    points = sorted({0, end_us, *[max(0, min(end_us, p)) for i in usable
                                    for p in angle_span(angle_list[i])]})
    segments: list[tuple[int, int, int]] = []
    for a, b in zip(points, points[1:]):
        if b - a <= 0:
            continue
        candidates = [i for i in usable if covers(angle_list[i], a, b)]
        if not candidates:
            continue
        if preferred in candidates:
            choice = preferred
        else:
            choice = max(candidates, key=lambda i: angle_span(angle_list[i])[1])
        if segments and segments[-1][2] == choice and segments[-1][1] == a:
            segments[-1] = (segments[-1][0], b, choice)
        else:
            segments.append((a, b, choice))
    return [s for s in segments if s[1] - s[0] >= MIN_SEGMENT_US]


def build(project, sync_angles: list, *, audio_ids: list[str], preferred: int = 0,
          main_audio_id: str | None = None) -> dict:
    """Remplit la timeline (vide) de la séquence ouverte. ``sync_angles`` :
    ``services.multicam.AngleSync`` déjà normalisés. Renvoie un résumé."""

    timeline = project.timeline
    settings = project.settings
    media = project.media
    angle_list: list[dict] = []
    audio_sources: list[dict] = []
    for sync in sync_angles:
        item = media.get(sync.media_id)
        if item is None:
            continue
        entry = {"media_id": item.id, "name": item.filename, "start_us": int(sync.start_us),
                 "duration_us": int(item.duration_us), "confidence": round(float(sync.confidence), 2),
                 "method": sync.method}
        if item.has_video and not item.is_image:
            entry["video"] = True
            entry["scale_percent"] = fill_scale(item, settings.width, settings.height)
            angle_list.append(entry)
        if item.has_audio and item.id in audio_ids:
            audio_sources.append(entry)
    if not angle_list:
        raise MulticamError("Il faut au moins une vidéo parmi les médias choisis.")
    for index, entry in enumerate(angle_list, 1):
        entry["label"] = f"Angle {index}"
    end_us = max(angle_span(a)[1] for a in angle_list)
    preferred = max(0, min(len(angle_list) - 1, int(preferred)))
    segments = plan_segments(angle_list, preferred, end_us)
    placed = 0
    for start, stop, index in segments:
        angle = angle_list[index]
        source_in = start - int(angle["start_us"])
        timeline.clips.append(TimelineClip(
            id=str(uuid4()), media_id=angle["media_id"], timeline_start_us=start,
            source_in_us=source_in, source_out_us=source_in + (stop - start), track=0,
            muted=True, scale_percent=float(angle.get("scale_percent", 100.0)),
            position_x=float(angle.get("position_x", 0.0)),
            position_y=float(angle.get("position_y", 0.0)),
            multicam_angle=index))
        placed += 1
    # son : le micro principal sur A1, les autres micros sur A2, A3
    ordered = sorted(audio_sources, key=lambda a: (a["media_id"] != main_audio_id,
                                                   media[a["media_id"]].has_video))
    tracks = []
    for number, source in enumerate(ordered[:MAX_AUDIO_TRACKS]):
        track = AUDIO_TRACK_FIRST + number
        if track - AUDIO_TRACK_FIRST + 1 > timeline.audio_track_count:
            timeline.audio_track_count = track - AUDIO_TRACK_FIRST + 1
        timeline.track_state(track)
        start = int(source["start_us"])
        source_in = max(0, -start)
        length = min(int(source["duration_us"]) - source_in, end_us - max(0, start))
        if length <= MIN_SEGMENT_US:
            continue
        timeline.clips.append(TimelineClip(
            id=str(uuid4()), media_id=source["media_id"], timeline_start_us=max(0, start),
            source_in_us=source_in, source_out_us=source_in + length, track=track))
        tracks.append({"piste": f"A{number + 1}", "media": source["name"]})
    sources = []
    for sync in sync_angles:
        item = media.get(sync.media_id)
        if item is None or not item.has_audio:
            continue
        sources.append({"media_id": item.id, "name": item.filename,
                        "start_us": int(sync.start_us), "duration_us": int(item.duration_us),
                        "video": bool(item.has_video and not item.is_image),
                        "audio_score": round(float(getattr(sync, "audio_score", 0.0)), 2)})
    timeline.multicam = {"angles": angle_list, "audio": [t["media"] for t in tracks],
                         "preferred": preferred, "sounds": sources,
                         "main_audio": main_audio_id or (ordered[0]["media_id"] if ordered
                                                         else None)}
    return {"angles": len(angle_list), "plans": placed, "son": tracks,
            "duree_us": end_us}


def build_virtual(project, media, people: list) -> dict:
    """V0.19.6 : faux multicam — une seule prise, des angles qui sont des
    cadrages (large, serré par personne…), le son de la prise sur A1."""

    from cuvio.services.virtual_multicam import virtual_angles

    timeline = project.timeline
    settings = project.settings
    angle_list = virtual_angles(media, people, settings.width, settings.height)
    if len(angle_list) < 2:
        raise MulticamError("Impossible de faire plusieurs cadrages de cette prise (aucun "
                            "visage assez net, ou l'image est déjà très serrée).")
    end_us = int(media.duration_us)
    # au départ : le plan serré principal (le premier serré), le montage
    # automatique fait ensuite le reste
    first = 1 if len(angle_list) > 1 else 0
    angle = angle_list[first]
    timeline.clips.append(TimelineClip(
        id=str(uuid4()), media_id=media.id, timeline_start_us=0, source_in_us=0,
        source_out_us=end_us, track=0, muted=True,
        scale_percent=float(angle["scale_percent"]), position_x=float(angle["position_x"]),
        position_y=float(angle["position_y"]), multicam_angle=first))
    tracks = []
    sources = []
    if media.has_audio:
        if timeline.audio_track_count < 1:
            timeline.audio_track_count = 1
        timeline.track_state(AUDIO_TRACK_FIRST)
        timeline.clips.append(TimelineClip(
            id=str(uuid4()), media_id=media.id, timeline_start_us=0, source_in_us=0,
            source_out_us=end_us, track=AUDIO_TRACK_FIRST))
        tracks.append({"piste": "A1", "media": media.filename})
        sources.append({"media_id": media.id, "name": media.filename, "start_us": 0,
                        "duration_us": end_us, "video": True, "audio_score": 0.0})
    timeline.multicam = {"angles": angle_list, "audio": [t["media"] for t in tracks],
                         "preferred": first, "sounds": sources,
                         "main_audio": media.id if media.has_audio else None,
                         "virtual": True}
    return {"angles": len(angle_list), "plans": 1, "son": tracks, "duree_us": end_us}


def is_virtual(timeline) -> bool:
    return bool((timeline.multicam or {}).get("virtual"))


def sound_sources(timeline) -> list[dict]:
    """V0.19.3 : les sons calés de la séquence multicam (caméras et micros à part)."""

    info = timeline.multicam or {}
    sounds = list(info.get("sounds") or [])
    if not sounds:          # séquence d'avant la V0.19.3 : les caméras seulement
        sounds = [dict(a) for a in angles(timeline)]
    return sounds


def place_main_audio(timeline, source: dict, end_us: int) -> TimelineClip | None:
    """Pose ``source`` en continu sur A1 (remplace le son principal)."""

    track = AUDIO_TRACK_FIRST
    timeline.clips = [c for c in timeline.clips if c.track != track]
    timeline.track_state(track)
    if timeline.audio_track_count < 1:
        timeline.audio_track_count = 1
    start = int(source["start_us"])
    source_in = max(0, -start)
    length = min(int(source["duration_us"]) - source_in, end_us - max(0, start))
    if length <= MIN_SEGMENT_US:
        return None
    clip = TimelineClip(id=str(uuid4()), media_id=source["media_id"],
                        timeline_start_us=max(0, start), source_in_us=source_in,
                        source_out_us=source_in + length, track=track)
    timeline.clips.append(clip)
    info = timeline.multicam
    info["main_audio"] = source["media_id"]
    audio = list(info.get("audio") or [])
    if audio:
        audio[0] = source.get("name", "")
    else:
        audio = [source.get("name", "")]
    info["audio"] = audio
    return clip


def switch_clip(timeline, clip, angle_index: int) -> None:
    """Le plan ``clip`` passe sur l'angle ``angle_index`` (même place)."""

    angle_list = angles(timeline)
    if not 0 <= angle_index < len(angle_list) or not angle_list[angle_index].get("video", True):
        raise MulticamError(f"Angle {angle_index + 1} inconnu (cette séquence a "
                            f"{len(angle_list)} angle(s)).")
    if clip.multicam_angle < 0:
        raise MulticamError("Ce plan ne vient pas de la séquence multicam.")
    angle = angle_list[angle_index]
    start, stop = clip.timeline_start_us, clip.timeline_end_us
    if not covers(angle, start, stop):
        lo, hi = angle_span(angle)
        raise MulticamError(
            f"{angle['label']} ({angle['name']}) ne filme pas tout ce plan : il couvre "
            f"{lo / 1e6:.1f}–{hi / 1e6:.1f} s. Coupe le plan à ces limites d'abord.")
    old = angle_list[clip.multicam_angle] if 0 <= clip.multicam_angle < len(angle_list) else {}
    source_in = start - int(angle["start_us"])
    length = clip.source_out_us - clip.source_in_us
    clip.media_id = angle["media_id"]
    clip.source_in_us = source_in
    clip.source_out_us = source_in + length
    # cadrage : on garde un réglage fait à la main, sinon le remplissage de l'angle
    if (abs(clip.scale_percent - float(old.get("scale_percent", 100.0))) < 0.01
            and abs(clip.position_x - float(old.get("position_x", 0.0))) < 0.5
            and abs(clip.position_y - float(old.get("position_y", 0.0))) < 0.5):
        clip.scale_percent = float(angle.get("scale_percent", 100.0))
        # V0.19.6 : faux multicam : chaque angle est un cadrage de la même caméra
        clip.position_x = float(angle.get("position_x", 0.0))
        clip.position_y = float(angle.get("position_y", 0.0))
    clip.multicam_angle = angle_index


def clip_at(timeline, position_us: int):
    return next((c for c in timeline.clips if c.track == 0 and c.multicam_angle >= 0
                 and c.timeline_start_us <= position_us < c.timeline_end_us), None)


__all__ = ["MulticamError", "angles", "video_angles", "is_multicam", "plan_segments", "build",
           "sound_sources", "place_main_audio",
           "switch_clip", "clip_at", "covers", "angle_span", "fill_scale", "build_virtual",
           "is_virtual"]
