"""Zone visible d'un clip détouré au fond vert (V0.13.7).

Sur un clip incrusté, la boîte de sélection du lecteur entourait toute la
vidéo : pour agrandir le sujet il fallait attraper l'image autour. Ici, FFmpeg
applique la même clé que l'export à quelques images du clip ; la boîte qui
entoure tout ce qui reste visible sert de boîte de sélection.

Le résultat est une boîte en fraction de la **vidéo entière** (avant rognage),
mise en cache en mémoire pour ne pas recalculer à chaque image.
"""

from __future__ import annotations

import subprocess
import threading

from cuvio.infrastructure.ffmpeg_tools import FFmpegTools, spawn_ffmpeg_process

SAMPLES = 7
WIDTH = 256
ALPHA_VISIBLE = 40          # opacité (0-255) à partir de laquelle un pixel compte
MIN_PIXELS_PER_LINE = 2     # ignore le bruit isolé (un pixel mal clé)

_CACHE: dict[tuple, tuple[float, float, float, float] | None] = {}
_PENDING: set[tuple] = set()
_LOCK = threading.Lock()


def bounds_key(clip, media) -> tuple:
    return (
        str(media.source_path), int(clip.source_in_us), int(clip.source_out_us),
        clip.chroma_color, round(float(clip.chroma_tolerance), 2),
        round(float(clip.chroma_softness), 2), round(float(clip.chroma_spill), 2),
    )


def cached_bounds(clip, media):
    """Boîte déjà calculée : (gauche, haut, droite, bas) ou ``None``."""

    with _LOCK:
        return _CACHE.get(bounds_key(clip, media))


def request_bounds(clip, media, done=None, tools: FFmpegTools | None = None) -> bool:
    """Lance le calcul en arrière-plan s'il n'est pas déjà fait ou en cours.

    ``done`` est appelé (depuis le fil de travail) quand le résultat est prêt.
    """

    key = bounds_key(clip, media)
    with _LOCK:
        if key in _CACHE or key in _PENDING:
            return False
        _PENDING.add(key)

    snapshot = _snapshot(clip)
    path = str(media.source_path)

    def work() -> None:
        try:
            result = compute_bounds(snapshot, path, int(media.width), int(media.height), tools)
        except Exception:  # noqa: BLE001 - la boîte n'est qu'une aide à la sélection
            result = None
        with _LOCK:
            _PENDING.discard(key)
            if len(_CACHE) > 64:
                _CACHE.clear()
            _CACHE[key] = result
        if done is not None:
            try:
                done()
            except Exception:  # noqa: BLE001
                pass

    threading.Thread(target=work, name="subject-bounds", daemon=True).start()
    return True


class _Snapshot:
    """Les réglages du clip dont la clé dépend (le clip peut changer entre-temps)."""

    def __init__(self, clip) -> None:
        self.chroma_enabled = True
        self.chroma_color = clip.chroma_color
        self.chroma_tolerance = clip.chroma_tolerance
        self.chroma_softness = clip.chroma_softness
        self.chroma_spill = clip.chroma_spill
        self.source_in_us = int(clip.source_in_us)
        self.source_out_us = int(clip.source_out_us)


def _snapshot(clip) -> _Snapshot:
    return _Snapshot(clip)


def compute_bounds(clip, source_path: str, width: int, height: int,
                   tools: FFmpegTools | None = None):
    import numpy as np

    from cuvio.engines.layer_filters import chroma_key_filters

    tools = tools or FFmpegTools.locate()
    if not tools.ffmpeg or width <= 0 or height <= 0:
        return None
    out_w = max(16, min(WIDTH, width)) // 2 * 2
    out_h = max(16, round(out_w * height / width)) // 2 * 2
    span = max(1, clip.source_out_us - clip.source_in_us)
    left, top, right, bottom = 1.0, 1.0, 0.0, 0.0
    found = False
    for index in range(SAMPLES):
        moment = clip.source_in_us + span * (index + 0.5) / SAMPLES
        command = [
            tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
            "-ss", f"{max(0.0, moment) / 1_000_000:.6f}", "-i", source_path,
            "-an", "-sn", "-frames:v", "1",
            "-vf", ",".join([f"scale={out_w}:{out_h}:flags=area", *chroma_key_filters(clip)]),
            "-pix_fmt", "rgba", "-f", "rawvideo", "pipe:1",
        ]
        try:
            process = spawn_ffmpeg_process(command)
            data, _err = process.communicate(timeout=20)
        except (OSError, subprocess.SubprocessError):
            continue
        if len(data) < out_w * out_h * 4:
            continue
        alpha = np.frombuffer(data[: out_w * out_h * 4], np.uint8).reshape(out_h, out_w, 4)[:, :, 3]
        visible = alpha >= ALPHA_VISIBLE
        rows = np.nonzero(visible.sum(axis=1) >= MIN_PIXELS_PER_LINE)[0]
        columns = np.nonzero(visible.sum(axis=0) >= MIN_PIXELS_PER_LINE)[0]
        if not len(rows) or not len(columns):
            continue
        found = True
        left = min(left, columns[0] / out_w)
        right = max(right, (columns[-1] + 1) / out_w)
        top = min(top, rows[0] / out_h)
        bottom = max(bottom, (rows[-1] + 1) / out_h)
    if not found or right - left < 0.02 or bottom - top < 0.02:
        return None
    return (left, top, right, bottom)


def crop_to_clip(bounds, clip):
    """Boîte de la vidéo entière → boîte de la vidéo rognée (0 à 1), ou ``None``
    si le sujet est entièrement rogné."""

    left, top, right, bottom = bounds
    crop_l = clip.crop_left_percent / 100.0
    crop_r = clip.crop_right_percent / 100.0
    crop_t = clip.crop_top_percent / 100.0
    crop_b = clip.crop_bottom_percent / 100.0
    width = max(1e-6, 1.0 - crop_l - crop_r)
    height = max(1e-6, 1.0 - crop_t - crop_b)
    new = (
        max(0.0, (left - crop_l) / width), max(0.0, (top - crop_t) / height),
        min(1.0, (right - crop_l) / width), min(1.0, (bottom - crop_t) / height),
    )
    if new[2] - new[0] < 0.02 or new[3] - new[1] < 0.02:
        return None
    return new


__all__ = ["cached_bounds", "compute_bounds", "crop_to_clip", "request_bounds"]
