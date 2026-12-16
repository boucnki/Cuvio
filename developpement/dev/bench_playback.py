"""Banc de mesure de la lecture Cuvio (image + titre, vidéo + titre).

Usage :  python dev/bench_playback.py PHOTO.jpg VIDEO.mp4

Mesure séparément les deux étages qui limitent les i/s pendant la lecture :

1. le graphe FFmpeg de prévisualisation (images RGBA lues depuis le pipe) ;
2. la peinture du moniteur (image + titres composés par Qt), qui s'exécute
   sur le thread de l'interface et bloque donc tout le reste.

Le script n'a besoin d'aucune fenêtre visible (QT_QPA_PLATFORM=offscreen).
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from PySide6.QtCore import QRect  # noqa: E402
from PySide6.QtGui import QImage, QPainter  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from cuvio.core.models import Project, TitleStyle  # noqa: E402
from cuvio.engines.timeline_engine import TimelineEngine  # noqa: E402
from cuvio.services.live_preview_service import LivePreviewService  # noqa: E402
from cuvio.services.media_library import MediaLibrary  # noqa: E402
from cuvio.ui.video_monitor import FrameCanvas  # noqa: E402


def build_project(media_path: str, *, title: bool = True) -> Project:
    project = Project()
    project.settings.width, project.settings.height = 1920, 1080
    project.settings.fps_numerator, project.settings.fps_denominator = 30, 1
    asset, _ = MediaLibrary().import_file(project, media_path)
    engine = TimelineEngine(project.timeline)
    engine.insert_media(asset, 0, clip_duration_us=5_000_000)
    if title:
        style = TitleStyle(
            font_size_px=120.0,
            font_weight=700,
            outline_rgba=(0.0, 0.0, 0.0, 1.0),
            outline_width_px=6.0,
            shadow_rgba=(0.0, 0.0, 0.0, 0.6),
            shadow_offset_x_px=6.0,
            shadow_offset_y_px=6.0,
            shadow_blur_px=10.0,
        )
        engine.insert_title(
            "Titre de test Cuvio", timeline_start_us=0,
            duration_us=5_000_000, style=style,
        )
    return project


def bench_ffmpeg(project: Project, divisor: int | None, seconds: float = 4.0) -> float:
    service = LivePreviewService()
    service.set_resolution_divisor(divisor)
    prepared = service.build_video_command(
        project, 0, hardware_decode=False, pixel_format="rgba",
        prepare_package_bridges=False, use_cached_package_bridges=False,
    )
    process = subprocess.Popen(
        prepared.command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    assert process.stdout is not None
    frames = 0
    started = time.perf_counter()
    first = None
    while True:
        data = process.stdout.read(prepared.frame_size)
        if len(data) != prepared.frame_size:
            break
        frames += 1
        if first is None:
            first = time.perf_counter()
        if time.perf_counter() - started > seconds:
            break
    process.kill()
    process.wait()
    prepared.filter_script_path.unlink(missing_ok=True)
    elapsed = time.perf_counter() - (first or started)
    return (frames - 1) / max(1e-6, elapsed), (first or started) - started, prepared.width, prepared.height


def bench_paint(project: Project, size=(1280, 720), frames: int = 120) -> float:
    canvas = FrameCanvas()
    canvas.resize(*size)
    canvas.set_context(project, None, 0)
    canvas.set_playing(True)
    w, h = 480, 270
    data = bytes(w * h * 4)
    target = QImage(size[0], size[1], QImage.Format.Format_ARGB32_Premultiplied)
    # Warm-up (texture creation, caches).
    for _ in range(3):
        canvas.set_frame(data, w, h, (1, 0, 0))
        canvas.render(target)
    started = time.perf_counter()
    for index in range(frames):
        position = int(index * 1_000_000 / 30)
        canvas.set_frame(data, w, h, (1, index, position))
        canvas.render(target)
    return (time.perf_counter() - started) * 1000 / frames


def main() -> None:
    app = QApplication.instance() or QApplication(sys.argv)
    del app
    photo, video = sys.argv[1], sys.argv[2]
    for label, path in (("Image + titre", photo), ("Vidéo + titre", video)):
        project = build_project(path)
        for divisor, name in ((None, "Auto"), (2, "1/2"), (1, "Plein")):
            fps, startup, w, h = bench_ffmpeg(project, divisor)
            print(f"{label:15s} FFmpeg {name:6s} {w}x{h}: {fps:6.1f} i/s (1re image {startup*1000:5.0f} ms)")
        for size in ((1280, 720), (1920, 1080)):
            ms = bench_paint(project, size)
            print(f"{label:15s} peinture moniteur {size[0]}x{size[1]}: {ms:6.2f} ms/image (max {1000/ms:5.0f} i/s)")


if __name__ == "__main__":
    main()
