"""Prépare le fichier de commandes du recadrage qui suit le visage (V0.8.2)."""

from __future__ import annotations

import hashlib
import os
import threading
from pathlib import Path

from cuvio.services.diagnostic_service import diagnostic_log
from cuvio.core.models import Project
from cuvio.engines.ai.face_follow import crop_fraction, crop_x, raw_centres, smooth_centres
from cuvio.services.face_blur_service import _escape_filter_path, shared_service

MIN_STEP_PX = 0.6


def follow_positions(project: Project, settings, *, cancel_event: threading.Event | None = None) -> list[float]:
    """Position x (pixels) du cadre pour chaque image de la sortie."""

    service = shared_service()
    width, height = settings.width, settings.height
    out_w, out_h = settings.final_width, settings.final_height
    fraction = crop_fraction(width, height, out_w, out_h)
    fps = settings.fps_numerator / max(1, settings.fps_denominator)
    frame_us = 1_000_000 / fps
    total = settings.duration_us(project)
    frames = max(1, int(total / frame_us) + 1)
    origin = settings.range_start_us if settings.has_range else 0
    centres = [0.5] * frames
    clips = sorted(project.timeline.clips, key=lambda c: (c.track, c.timeline_start_us))
    for clip in clips:
        if cancel_event is not None and cancel_event.is_set():
            break
        media = project.media.get(clip.media_id)
        if media is None or not media.has_video or media.is_image or clip.is_freeze_frame:
            continue
        first = max(0, int((clip.timeline_start_us - origin) / frame_us))
        last = min(frames - 1, int((clip.timeline_start_us + clip.duration_us - origin) / frame_us))
        if last < first:
            continue
        analysis = service.load_analysis(clip.face_blur_key) if clip.face_blur_key else None
        if analysis is None:
            try:
                analysis, _key = service.analyze(media, clip, cancel_event=cancel_event)
            except Exception as exc:  # noqa: BLE001
                diagnostic_log("face_follow_clip_skipped", level="WARNING",
                               clip_id=clip.id, error=repr(exc)[-300:])
                continue
        speed = max(0.05, clip.speed_percent / 100.0)
        step = max(1, int(frame_us * speed))
        start = int(clip.source_in_us + (origin + first * frame_us - clip.timeline_start_us) * speed)
        end = start + step * (last - first)
        raw = raw_centres(analysis, start, end, step)
        smooth = smooth_centres(raw, step)
        for offset, value in enumerate(smooth[: last - first + 1]):
            centres[first + offset] = value
    return [crop_x(c, fraction) * width for c in centres]


def prepare_follow(project: Project, settings, *, cancel_event: threading.Event | None = None) -> str:
    """Écrit le fichier sendcmd ; renvoie son chemin (échappé) ou ''."""

    width, out_w = settings.width, settings.final_width
    if width <= out_w + 1:
        return ""   # rien à recadrer horizontalement
    positions = follow_positions(project, settings, cancel_event=cancel_event)
    fps = settings.fps_numerator / max(1, settings.fps_denominator)
    lines, last = [], None
    for index, value in enumerate(positions):
        if last is None or abs(value - last) >= MIN_STEP_PX:
            lines.append(f"{index / fps:.4f} crop@follow x {value:.1f};")
            last = value
    if not lines:
        return ""
    content = "\n".join(lines) + "\n"
    digest = hashlib.sha1(content.encode("utf-8")).hexdigest()[:24]
    folder = shared_service().cache_root / "commandes"
    target = folder / f"{digest}.cmd"
    folder.mkdir(parents=True, exist_ok=True)
    if not target.is_file():
        temporary = target.with_suffix(".tmp")
        temporary.write_text(content, encoding="utf-8")
        os.replace(temporary, target)
    diagnostic_log("face_follow_ready", frames=len(positions), commands=len(lines))
    return _escape_filter_path(str(target))


__all__ = ["follow_positions", "prepare_follow"]
