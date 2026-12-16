"""Fond vert (V0.10.9) : couleur clé lue dans l'image source du clip.

* ``auto_key_color`` : couleur dominante du fond (vert, sinon bleu) ;
* ``sample_color`` : pipette, moyenne 5x5 autour d'un point.

L'image est lue AVANT incrustation (fichier source, décodé par FFmpeg), au
même instant que la tête de lecture.
"""

from __future__ import annotations

import subprocess

import numpy as np

from cuvio.core.models import MediaAsset, TimelineClip
from cuvio.core.models.media import decoder_arguments
from cuvio.infrastructure.ffmpeg_tools import HIDDEN_PROCESS_FLAGS, FFmpegTools

WIDTH = 480


def source_frame(media: MediaAsset, source_time_us: int, clip: TimelineClip | None = None,
                 tools: FFmpegTools | None = None) -> np.ndarray | None:
    """Image RVB (recadrée comme le clip) à l'instant source donné."""

    ffmpeg = (tools or FFmpegTools.locate()).ffmpeg
    if not ffmpeg or not media.has_video:
        return None
    sw, sh = max(2, int(media.width or 2)), max(2, int(media.height or 2))
    height = max(2, int(round(WIDTH * sh / sw / 2)) * 2)
    filters = []
    if clip is not None:
        left, right = clip.crop_left_percent / 100.0, clip.crop_right_percent / 100.0
        top, bottom = clip.crop_top_percent / 100.0, clip.crop_bottom_percent / 100.0
        if left or right or top or bottom:
            filters.append(
                f"crop=iw*{max(0.01, 1 - left - right):.5f}:ih*{max(0.01, 1 - top - bottom):.5f}:"
                f"iw*{left:.5f}:ih*{top:.5f}"
            )
            height = max(2, int(round(WIDTH * sh * (1 - top - bottom)
                                      / (sw * max(0.01, 1 - left - right)) / 2)) * 2)
    filters.append(f"scale={WIDTH}:{height}:flags=area")
    seek = [] if media.is_image else ["-ss", f"{max(0, int(source_time_us)) / 1e6:.4f}"]
    try:
        result = subprocess.run(
            [ffmpeg, "-v", "error", *decoder_arguments(media), *seek, "-i", media.source_path,
             "-frames:v", "1", "-vf", ",".join(filters), "-f", "rawvideo",
             "-pix_fmt", "rgb24", "-"],
            capture_output=True, timeout=30, check=False, creationflags=HIDDEN_PROCESS_FLAGS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0 or len(result.stdout) < WIDTH * height * 3:
        return None
    return np.frombuffer(result.stdout[: WIDTH * height * 3], np.uint8).reshape(height, WIDTH, 3)


def auto_key_color(frame: np.ndarray) -> str | None:
    """Couleur du fond vert (ou bleu) : médiane des pixels nettement verts."""

    rgb = frame.astype(np.int32)
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    green = (g > r + 25) & (g > b + 25)
    blue = (b > r + 25) & (b > g + 15)
    pick = green if green.sum() >= blue.sum() else blue
    if pick.sum() < 0.05 * pick.size:
        return None
    colour = np.median(frame[pick], axis=0).astype(int)
    return "#%02x%02x%02x" % tuple(int(v) for v in colour)


def sample_color(frame: np.ndarray, fx: float, fy: float) -> str:
    h, w = frame.shape[:2]
    x = int(min(w - 1, max(0, fx * w)))
    y = int(min(h - 1, max(0, fy * h)))
    patch = frame[max(0, y - 2): y + 3, max(0, x - 2): x + 3].reshape(-1, 3)
    colour = patch.mean(axis=0).round().astype(int)
    return "#%02x%02x%02x" % tuple(int(v) for v in colour)


__all__ = ["auto_key_color", "sample_color", "source_frame"]
