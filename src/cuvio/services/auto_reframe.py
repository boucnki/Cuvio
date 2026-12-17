"""V0.23 : recadrage automatique de tout le montage (ex. 16:9 → 9:16).

Pour chaque plan vidéo, Cuvio cherche le sujet et le garde dans le cadre,
plan par plan, avec un mouvement de caméra doux (comme « Recadrage
automatique » de Premiere) :

- visages (YuNet, déjà fourni) analysés 4 fois par seconde sur une petite
  image (au plus 160 instants par plan : un rush long n'est pas décodé en
  entier) : le plus grand visage, sans sauter d'une personne à l'autre ;
- sans visage : le centre de ce qui bouge dans l'image ;
- rien de net : le plan reste centré.

V0.23.2 : mode « scène entière » (par défaut) — toutes les personnes et ce qui
bouge restent dans le cadre ; Cuvio zoome juste assez, avec un fond flou du
plan sur les bords vides (``analyze_scene`` / ``frame_scene``).

Le cadrage lui-même (lissage, zone morte, visage placé au tiers haut, jamais
de bord noir) est celui du suivi de sujet (``frame_on_subject``).
"""

from __future__ import annotations

import math
import subprocess
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from cuvio.engines.ai.subject_tracking import SubjectSample, SubjectTrack, frame_on_subject

SAMPLE_FPS = 4.0
ANALYSIS_LONG_SIDE = 320


@dataclass
class ClipFraming:
    clip_id: str
    scale_percent: float
    points: list[tuple[int, float, float]]
    method: str                 # "visage" | "mouvement" | "centre"
    blur: bool = False          # V0.23.2 : bords vides → fond flou du plan


def _frames(ffmpeg: str, path: str, start_s: float, duration_s: float, width: int,
            height: int, cancel: Callable[[], bool] | None):
    command = [ffmpeg, "-v", "error", "-ss", f"{max(0.0, start_s):.3f}", "-t",
               f"{max(0.1, duration_s):.3f}", "-i", str(path), "-an", "-vf",
               f"fps={SAMPLE_FPS},scale={width}:{height}", "-f", "rawvideo",
               "-pix_fmt", "bgr24", "-"]
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    size = width * height * 3
    try:
        assert process.stdout is not None
        while True:
            if cancel is not None and cancel():
                break
            data = process.stdout.read(size)
            if len(data) < size:
                break
            yield np.frombuffer(data, np.uint8).reshape(height, width, 3)
    finally:
        try:
            process.kill()
        except OSError:
            pass
        process.wait()


def _pick_face(faces, previous):
    """Le plus grand visage, mais on reste sur le même si l'autre n'est pas
    nettement plus grand (pas de va-et-vient entre deux personnes)."""

    if not faces:
        return None

    def area(f):
        return f[2] * f[3]

    best = max(faces, key=area)
    if previous is not None:
        px, py = previous[0] + previous[2] / 2, previous[1] + previous[3] / 2
        same = min(faces, key=lambda f: abs(f[0] + f[2] / 2 - px) + abs(f[1] + f[3] / 2 - py))
        if area(same) >= area(best) * 0.6:
            return same
    return best


def _smooth(samples: list[SubjectSample], seconds: float) -> list[SubjectSample]:
    """Centres lissés (médiane sur 3, puis moyenne glissante) : une caméra calme."""

    if len(samples) < 3:
        return samples
    span_s = (samples[-1].time_us - samples[0].time_us) / 1e6
    rate = (len(samples) - 1) / span_s if span_s > 0 else SAMPLE_FPS
    cx = np.array([s.x + s.w / 2 for s in samples], np.float64)
    cy = np.array([s.y + s.h / 2 for s in samples], np.float64)
    for values in (cx, cy):
        padded = np.pad(values, 1, mode="edge")
        values[:] = np.median(np.stack([padded[:-2], padded[1:-1], padded[2:]]), axis=0)
    radius = max(1, int(seconds * rate / 2))
    kernel = np.ones(2 * radius + 1) / (2 * radius + 1)
    cx = np.convolve(np.pad(cx, radius, mode="edge"), kernel, mode="valid")
    cy = np.convolve(np.pad(cy, radius, mode="edge"), kernel, mode="valid")
    return [SubjectSample(s.time_us, float(x - s.w / 2), float(y - s.h / 2), s.w, s.h)
            for s, x, y in zip(samples, cx, cy)]


# V0.23.1 : un plan long (rush de 30 min…) n'est plus décodé en entier. Au-delà de
# MAX_SAMPLES images, Cuvio saute directement à MAX_SAMPLES instants répartis sur le
# plan (deux images rapprochées à chaque fois, pour le mouvement), 4 à la fois.
MAX_SAMPLES = 160
def _grab_workers() -> int:
    from cuvio.services.machine import parallel_jobs

    return parallel_jobs(PARALLEL_GRABS, heavy=True)


PARALLEL_GRABS = 4          # au plus ; V1.3.0 : dosé selon le PC (parallel_jobs)


def sample_plan(duration_s: float) -> tuple[int, bool]:
    """(nombre d'échantillons, lecture continue ?) pour un plan de ``duration_s``."""

    wanted = max(2, int(math.ceil(duration_s * SAMPLE_FPS)))
    if wanted <= MAX_SAMPLES:
        return wanted, True
    return MAX_SAMPLES, False


def _grab_pair(ffmpeg: str, path: str, at_s: float, width: int, height: int):
    """Deux images à 1/4 s d'écart à partir de ``at_s`` (saut direct dans le fichier)."""

    command = [ffmpeg, "-v", "error", "-ss", f"{max(0.0, at_s):.3f}", "-i", str(path),
               "-an", "-vf", f"fps={SAMPLE_FPS},scale={width}:{height}", "-frames:v", "2",
               "-f", "rawvideo", "-pix_fmt", "bgr24", "-"]
    try:
        done = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              timeout=60, check=False,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return []
    size = width * height * 3
    data = done.stdout
    return [np.frombuffer(data[i:i + size], np.uint8).reshape(height, width, 3)
            for i in range(0, len(data) - size + 1, size)][:2]


def _sampled_frames(ffmpeg: str, path: str, start_s: float, duration_s: float, count: int,
                    width: int, height: int, cancel, progress):
    """(temps en s depuis ``start_s``, image, image d'avant ou None), dans l'ordre."""

    from concurrent.futures import ThreadPoolExecutor

    step = duration_s / count
    times = [min(duration_s - 0.3, (i + 0.5) * step) for i in range(count)]
    pool = ThreadPoolExecutor(max_workers=_grab_workers())
    try:
        futures = [pool.submit(_grab_pair, ffmpeg, path, start_s + max(0.0, t), width, height)
                   for t in times]
        for index, (offset, future) in enumerate(zip(times, futures)):
            if cancel is not None and cancel():
                break
            frames = future.result()
            if progress is not None:
                progress((index + 1) / count)
            if not frames:
                continue
            yield offset, frames[0], None
            if len(frames) > 1:
                yield offset + 1 / SAMPLE_FPS, frames[1], frames[0]
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def _streamed_frames(ffmpeg, path, start_s, duration_s, count, width, height, cancel,
                     progress):
    previous = None
    for index, frame in enumerate(_frames(ffmpeg, path, start_s, duration_s, width, height,
                                          cancel)):
        if progress is not None:
            progress(min(1.0, (index + 1) / count))
        yield index / SAMPLE_FPS, frame, previous
        previous = frame


@dataclass
class Scan:
    """Ce que Cuvio a vu dans un plan (temps de la source, coordonnées 0..1)."""

    faces: list[tuple[int, list[tuple[float, float, float, float]]]]
    motion: list[tuple[int, float, float, tuple[float, float, float, float]] | None]


def scan_clip(clip, media, ffmpeg: str, *, cancel: Callable[[], bool] | None = None,
              detector_factory=None, progress: Callable[[float], None] | None = None,
              ) -> Scan | None:
    if media.width <= 0 or media.height <= 0:
        return None
    scale = ANALYSIS_LONG_SIDE / max(media.width, media.height)
    width = max(16, int(media.width * scale) // 2 * 2)
    height = max(16, int(media.height * scale) // 2 * 2)
    detector = None
    try:
        if detector_factory is not None:
            detector = detector_factory(width, height)
        else:
            from cuvio.services.virtual_multicam import _detector

            detector = _detector(width, height)
    except Exception:  # noqa: BLE001 - sans détecteur : mouvement seulement
        detector = None
    from cuvio.services.virtual_multicam import detect_faces

    start_s = clip.source_in_us / 1e6
    duration_s = clip.source_duration_us / 1e6
    count, streamed = sample_plan(duration_s)
    source = _streamed_frames if streamed else _sampled_frames
    scan = Scan(faces=[], motion=[])
    ys = xs = None
    for offset, frame, before in source(ffmpeg, media.source_path, start_s, duration_s, count,
                                        width, height, cancel, progress):
        time_us = int(clip.source_in_us + offset * 1_000_000)
        if before is None or streamed:      # visages : une fois par instant
            faces: list = []
            if detector is not None:
                try:
                    faces = list(detect_faces(frame, detector))
                except Exception:  # noqa: BLE001
                    faces = []
            scan.faces.append((time_us, faces))
        if before is None:
            continue
        diff = np.abs(frame.mean(axis=2) - before.mean(axis=2))
        total = float(diff.sum())
        if total > diff.size * 4.0:
            if ys is None:
                ys, xs = np.mgrid[0:height, 0:width]
            cx = float((diff * xs).sum() / total) / width
            cy = float((diff * ys).sum() / total) / height
            moving = diff > 25
            box = (cx - 0.05, cy - 0.05, cx + 0.05, cy + 0.05)
            if int(moving.sum()) > diff.size * 0.005:
                px, py = xs[moving], ys[moving]
                box = (float(np.percentile(px, 5)) / width, float(np.percentile(py, 5)) / height,
                       float(np.percentile(px, 95)) / width, float(np.percentile(py, 95)) / height)
            scan.motion.append((time_us, cx, cy, box))
        else:
            scan.motion.append(None)
    return scan


def subject_from_scan(scan: Scan | None) -> tuple[SubjectTrack | None, str]:
    """Mode « sujet » (V0.23) : le plus grand visage, sinon le centre du mouvement."""

    if scan is None:
        return None, "centre"
    faces_track: list = []
    previous_face = None
    for time_us, faces in scan.faces:
        face = _pick_face(faces, previous_face)
        if face is not None:
            previous_face = face
        faces_track.append((time_us, face) if face is not None else None)
    found = [item for item in faces_track if item is not None]
    if len(found) >= max(2, len(faces_track) // 4):
        samples = _smooth([SubjectSample(t, f[0], f[1], f[2], f[3]) for t, f in found], 1.0)
        return SubjectTrack(key="auto", ref_time_us=samples[0].time_us, samples=tuple(samples),
                            person=True, focus_x=0.5, focus_y=0.5), "visage"
    moving = [item for item in scan.motion if item is not None]
    if len(moving) >= max(2, len(scan.motion) // 3):
        # centre du mouvement, tenu sur une petite zone (comme un rectangle de suivi)
        samples = _smooth([SubjectSample(t, cx - 0.05, cy - 0.05, 0.1, 0.1)
                           for t, cx, cy, _box in moving], 2.0)
        return SubjectTrack(key="auto", ref_time_us=samples[0].time_us, samples=tuple(samples),
                            person=False), "mouvement"
    return None, "centre"


def analyze_clip(clip, media, ffmpeg: str, *, cancel: Callable[[], bool] | None = None,
                 detector_factory=None,
                 progress: Callable[[float], None] | None = None,
                 ) -> tuple[SubjectTrack | None, str]:
    """Trace du sujet du plan (temps = temps de la source). ``progress(0..1)``."""

    scan = scan_clip(clip, media, ffmpeg, cancel=cancel, detector_factory=detector_factory,
                     progress=progress)
    return subject_from_scan(scan)


# -- V0.23.2 : mode « scène entière » ---------------------------------------------------------
#
# Retour de Clément : du 9:16 vers le 16:9, suivre UN sujet zoome trop. La scène entière
# (toutes les personnes, avec leurs épaules, et ce qui bouge) doit tenir dans le cadre :
# Cuvio zoome juste assez pour la montrer, et les bords vides prennent un fond flou du
# plan lui-même (comme l'auto-format des réseaux sociaux).

SCENE_PAD = 0.06


def _person_box(face) -> tuple[float, float, float, float]:
    x, y, w, h = face
    return (x - 0.8 * w, y - 0.6 * h, x + w + 0.8 * w, y + h + 2.2 * h)


def scene_boxes(scan: Scan | None) -> tuple[list[tuple[int, tuple]], str]:
    """Rectangle de la scène à chaque instant : toutes les personnes (visage élargi aux
    épaules), et ce qui bouge quand personne n'est vu."""

    if scan is None:
        return [], "centre"
    motion_at = {item[0]: item for item in scan.motion if item is not None}
    boxes: list[tuple[int, tuple]] = []
    with_faces = 0
    for time_us, faces in scan.faces:
        parts = [_person_box(f) for f in faces]
        if parts:
            with_faces += 1
        else:
            nearest = motion_at.get(time_us)
            if nearest is None and motion_at:
                key = min(motion_at, key=lambda t: abs(t - time_us))
                if abs(key - time_us) <= 600_000:
                    nearest = motion_at[key]
            if nearest is not None:
                parts = [nearest[3]]
        if not parts:
            continue
        box = (min(p[0] for p in parts), min(p[1] for p in parts),
               max(p[2] for p in parts), max(p[3] for p in parts))
        boxes.append((time_us, tuple(min(1.0, max(0.0, v)) for v in box)))
    if not boxes:
        return [], "centre"
    method = "visage" if with_faces >= max(2, len(scan.faces) // 4) else "mouvement"
    return boxes, method


def frame_scene(clip, media, boxes: list[tuple[int, tuple]], width: int, height: int,
                method: str) -> ClipFraming:
    """Cadrage « scène entière » : une échelle pour tout le plan (entre « tout voir » et
    « remplir le cadre »), et un mouvement doux qui garde la scène au centre."""

    from cuvio.core.transform_geometry import cropped_media_size, fitted_size
    from cuvio.engines.ai.subject_tracking import (
        FRAME_SMOOTH_SECONDS,
        KEYFRAME_STEP_US,
        _gaussian,
        cover_scale_percent,
        source_time,
        thin_points,
    )

    cover = cover_scale_percent(clip, media, width, height)
    crop_w, crop_h = cropped_media_size(
        media.width, media.height, clip.crop_left_percent, clip.crop_right_percent,
        clip.crop_top_percent, clip.crop_bottom_percent)
    fit_w, fit_h = fitted_size(crop_w, crop_h, width, height, 100.0)
    if boxes:
        x0 = float(np.percentile([b[0] for _t, b in boxes], 10))
        y0 = float(np.percentile([b[1] for _t, b in boxes], 10))
        x1 = float(np.percentile([b[2] for _t, b in boxes], 90))
        y1 = float(np.percentile([b[3] for _t, b in boxes], 90))
    else:                                   # rien de net : le gros de l'image
        x0, y0, x1, y1 = 0.2, 0.1, 0.8, 0.9
    box_w = min(1.0, max(0.25, x1 - x0) + 2 * SCENE_PAD)
    box_h = min(1.0, max(0.25, y1 - y0) + 2 * SCENE_PAD)
    needed = 100.0 * min(width / max(1.0, fit_w * box_w), height / max(1.0, fit_h * box_h))
    scale = max(100.0, min(cover, needed))
    if scale >= cover * 0.85:          # de fines bandes floues feraient négligé : on remplit
        scale = cover
    shown_w, shown_h = fit_w * scale / 100.0, fit_h * scale / 100.0
    limit_x = max(0.0, (shown_w - width) / 2.0)
    limit_y = max(0.0, (shown_h - height) / 2.0)
    blur = shown_w < width - 1 or shown_h < height - 1
    centre_x = (x0 + x1) / 2
    centre_y = (y0 + y1) / 2

    def centre_at(time_us: float) -> tuple[float, float]:
        if not boxes:
            return centre_x, centre_y
        before = [item for item in boxes if item[0] <= time_us]
        after = [item for item in boxes if item[0] > time_us]
        if not before:
            b = after[0][1]
        elif not after:
            b = before[-1][1]
        else:
            (t0, b0), (t1, b1) = before[-1], after[0]
            k = (time_us - t0) / max(1, t1 - t0)
            b = tuple(v0 + (v1 - v0) * k for v0, v1 in zip(b0, b1))
        return (b[0] + b[2]) / 2, (b[1] + b[3]) / 2

    cl, cr = clip.crop_left_percent / 100.0, clip.crop_right_percent / 100.0
    ct, cb = clip.crop_top_percent / 100.0, clip.crop_bottom_percent / 100.0
    times: list[int] = []
    xs: list[float] = []
    ys: list[float] = []
    step = KEYFRAME_STEP_US
    duration = int(clip.duration_us)
    time_rel = 0
    while True:
        fx, fy = centre_at(source_time(clip, clip.timeline_start_us + time_rel))
        u = (fx - cl) / max(0.01, 1.0 - cl - cr) - 0.5
        v = (fy - ct) / max(0.01, 1.0 - ct - cb) - 0.5
        times.append(time_rel)
        xs.append(min(limit_x, max(-limit_x, -u * shown_w)))
        ys.append(min(limit_y, max(-limit_y, -v * shown_h)))
        if time_rel >= duration:
            break
        time_rel = min(duration, time_rel + step)
    # une caméra posée : lissage large (la scène bouge peu) et petite zone morte
    sigma = max(FRAME_SMOOTH_SECONDS, 1.5) * 1_000_000 / step
    dead = 0.04 * max(width, height)

    def steady(values: list[float], limit: float) -> list[float]:
        values = [min(limit, max(-limit, v)) for v in _gaussian(values, sigma)]
        held = values[0] if values else 0.0
        out = []
        for value in values:
            if value - held > dead:
                held = value - dead
            elif held - value > dead:
                held = value + dead
            out.append(held)
        return [min(limit, max(-limit, v)) for v in _gaussian(out, sigma)]

    xs, ys = steady(xs, limit_x), steady(ys, limit_y)
    points = thin_points([(t, x, y) for t, x, y in zip(times, xs, ys)])
    return ClipFraming(clip.id, scale, points, method, blur=blur)


def analyze_scene(clip, media, ffmpeg: str, width: int, height: int, *,
                  cancel: Callable[[], bool] | None = None, detector_factory=None,
                  progress: Callable[[float], None] | None = None) -> ClipFraming:
    scan = scan_clip(clip, media, ffmpeg, cancel=cancel, detector_factory=detector_factory,
                     progress=progress)
    boxes, method = scene_boxes(scan)
    return frame_scene(clip, media, boxes, width, height, method)


def frame_clip(clip, media, track: SubjectTrack | None, width: int, height: int,
               method: str) -> ClipFraming | None:
    if track is None:
        return None
    scale, points = frame_on_subject(track, clip, media, width, height, 1.0)
    if not points:
        return None
    return ClipFraming(clip.id, scale, points, method)


def needs_reframe(media, width: int, height: int) -> bool:
    """Le plan n'a pas la forme du cadre (sinon rien à recadrer)."""

    if media is None or not media.has_video or media.width <= 0 or media.height <= 0:
        return False
    return abs(media.width / media.height - width / height) > 0.08


__all__ = ["ClipFraming", "Scan", "analyze_clip", "analyze_scene", "frame_clip", "frame_scene",
           "needs_reframe", "scan_clip", "scene_boxes", "subject_from_scan"]
