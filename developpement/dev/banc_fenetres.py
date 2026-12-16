"""Banc de la lecture par fenêtres (V0.13.2).

Usage :  python dev/banc_fenetres.py DOSSIER_DE_VIDEOS [--max N] [--start S]

Monte toutes les vidéos du dossier bout à bout (une source différente par
clip, comme un vlog) puis lit le montage avec les vrais LiveVideoWorker et
LiveAudioWorker, sans fenêtre ni carte son :

1. « ANCIEN » : une seule fenêtre (toutes les sources ouvertes d'un coup) ;
2. « NOUVEAU » : lecture par fenêtres.

Vérifie que chaque image arrive une fois, dans l'ordre, et compare le son.
"""
from __future__ import annotations

import argparse
import os
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from PySide6.QtWidgets import QApplication  # noqa: E402

from cuvio.core.models import Project  # noqa: E402
from cuvio.core.timecode import frame_index_at, frame_start_us  # noqa: E402
from cuvio.engines.timeline_engine import TimelineEngine  # noqa: E402
from cuvio.services.live_preview_service import LivePreviewService  # noqa: E402
from cuvio.services.media_library import MediaLibrary  # noqa: E402


def build_project(folder: Path, limit: int | None) -> Project:
    project = Project()
    project.settings.width, project.settings.height = 1080, 1920
    project.settings.fps_numerator, project.settings.fps_denominator = 30, 1
    library = MediaLibrary()
    engine = TimelineEngine(project.timeline)
    files = sorted(p for p in folder.iterdir() if p.suffix.lower() in {".mp4", ".mov", ".mkv"})
    for path in files[:limit]:
        asset, _ = library.import_file(project, str(path))
        engine.insert_media(asset, project.timeline.duration_us)
    return project


class _Clock:
    def __init__(self) -> None:
        self.started = threading.Event()
        self.started.set()
        self.position_us = 10**12   # jamais de freinage


class _Frames:
    capacity = 64
    depth = 1

    def __init__(self) -> None:
        self.positions: list[int] = []
        self.first_monotonic: float | None = None

    def put(self, frame, _stop) -> bool:
        if self.first_monotonic is None:
            self.first_monotonic = time.monotonic()
        self.positions.append(int(frame.position_us))
        return True


class _Audio:
    buffered_bytes = 10**9

    def __init__(self) -> None:
        self.data = bytearray()

    def enqueue(self, chunk, _stop) -> bool:
        self.data += chunk
        return True


def _session(start_us: int):
    from cuvio.infrastructure.live_playback_backend import ProcessRegistry

    return SimpleNamespace(
        generation=1, start_us=start_us, stop_event=threading.Event(), clock=_Clock(),
        registry=ProcessRegistry(), frame_buffer=_Frames(), decoded_frames=0,
        frame_duration_us=33_333, audio_device=_Audio(), audio_sample_rate=48_000,
        audio_channel_count=2, audio_bytes_per_sample=2, audio_pcm_format="s16",
        cached_frames=0,
    )


def play(project: Project, start_us: int = 0, *, windows: bool = True,
         timeout: float | None = None) -> dict:
    from cuvio.infrastructure.live_playback_backend import LiveAudioWorker, LiveVideoWorker
    from cuvio.services import playback_windows as pw

    saved = (pw.MAX_VIDEO_SOURCES, pw.MAX_AUDIO_SOURCES, pw.MAX_WINDOW_CLIPS)
    if not windows:   # ancienne lecture : une seule fenêtre
        pw.MAX_VIDEO_SOURCES = pw.MAX_AUDIO_SOURCES = pw.MAX_WINDOW_CLIPS = 10**6
    service = LivePreviewService()
    session = _session(start_us)
    video = LiveVideoWorker(service, project, session, start_us, project.timeline.duration_us)
    audio = LiveAudioWorker(service, project, session)
    errors: list[str] = []
    video.signals.error.connect(lambda _g, m: errors.append("vidéo : " + m))
    audio.signals.error.connect(lambda _g, m: errors.append("son : " + m))
    started = time.monotonic()
    threads = [threading.Thread(target=video.run), threading.Thread(target=audio.run)]
    for thread in threads:
        thread.start()
    deadline = None if timeout is None else started + timeout
    for thread in threads:
        thread.join(None if deadline is None else max(0.1, deadline - time.monotonic()))
    if any(thread.is_alive() for thread in threads):
        session.stop_event.set()
        session.registry.terminate_all()
        for thread in threads:
            thread.join(10)
    pw.MAX_VIDEO_SOURCES, pw.MAX_AUDIO_SOURCES, pw.MAX_WINDOW_CLIPS = saved
    frames = session.frame_buffer
    num, den = project.settings.fps_numerator, project.settings.fps_denominator
    indices = [frame_index_at(p, num, den) for p in frames.positions]
    first = last = frame_index_at(start_us, num, den)
    while frame_start_us(last, num, den) < project.timeline.duration_us:
        last += 1
    expected = list(range(first, last))
    wanted = round(project.timeline.duration_us * 48_000 / 1_000_000) - round(
        start_us * 48_000 / 1_000_000)
    return {
        "first_frame_s": (frames.first_monotonic - started) if frames.first_monotonic else None,
        "total_s": round(time.monotonic() - started, 1),
        "windows": len(video._windows),  # noqa: SLF001
        "frames": len(indices),
        "frames_ok": indices == expected,
        "audio_samples": len(session.audio_device.data) // 4,
        "audio_expected": wanted,
        "errors": errors,
        "_pcm": bytes(session.audio_device.data),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("folder")
    parser.add_argument("--max", type=int, default=None)
    parser.add_argument("--old-timeout", type=float, default=300.0)
    parser.add_argument("--start", type=float, default=0.0)
    args = parser.parse_args()
    QApplication.instance() or QApplication([])
    project = build_project(Path(args.folder), args.max)
    print(f"{len(project.timeline.clips)} clips, {project.timeline.duration_us / 1e6:.1f} s")
    start = int(args.start * 1_000_000)
    old = play(project, start, windows=False, timeout=args.old_timeout)
    print("ANCIEN :", {k: v for k, v in old.items() if not k.startswith("_")})
    new = play(project, start)
    print("NOUVEAU :", {k: v for k, v in new.items() if not k.startswith("_")})
    if len(old["_pcm"]) == len(new["_pcm"]) and old["_pcm"]:
        import numpy as np

        a = np.frombuffer(old["_pcm"], dtype="<i2").astype(np.int32)
        b = np.frombuffer(new["_pcm"], dtype="<i2").astype(np.int32)
        diff = np.abs(a - b)
        print(f"SON : écart max {int(diff.max())}, échantillons différents "
              f"{int(np.count_nonzero(diff > 2))} sur {len(diff)}")


if __name__ == "__main__":
    main()
