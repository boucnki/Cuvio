"""Chronométrage local reproductible, sans rush utilisateur ni réseau.

python developpement/dev/banc_v0210.py
python developpement/dev/banc_v0210.py --racine D:/CutDeck-V0.20.1-Windows

Utiliser le même environnement Python et le même FFmpeg pour les deux versions.
"""
import argparse
import hashlib
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
import tempfile
from time import perf_counter


def measure(caption, times):
    print(caption, "ms", times, "médiane", median(times), flush=True)


def run(root, folder):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    sys.path.insert(0, str(root / "src"))
    from PySide6.QtWidgets import QApplication
    from cuvio import __version__
    from cuvio.core.models import Project, MediaAsset, SubtitleCue, TimelineClip, TimelineTransition
    from cuvio.services.live_preview_service import LivePreviewService
    from cuvio.services.render_cache import segment_signature, segment_at
    from cuvio.ui.timeline_view import TimelineView

    app = QApplication([])
    print("Cuvio", __version__, flush=True)
    service = LivePreviewService()
    project = Project()
    project.subtitles = [
        SubtitleCue(i * 1_000_000, (i + 1) * 1_000_000, "Sous-titre " + str(i))
        for i in range(2000)
    ]
    view = TimelineView()
    view.set_project(project)
    app.processEvents()
    times = []
    for i in range(9):
        project.subtitles[-1].text = "Fin " + str(i)
        start = perf_counter()
        view.set_project(project)
        times.append(round((perf_counter() - start) * 1000, 2))
        app.processEvents()
    measure("Mise à jour de la timeline", times)
    project.media["x"] = MediaAsset("x", "clip.mp4", "clip.mp4", 2_000_000_000, 160, 90, 30)
    project.timeline.clips = [TimelineClip("c", "x", 0, 0, 2_000_000_000)]
    times = []
    for i in range(7):
        segment = segment_at(425 + i, project.timeline.duration_us, 30, 1)
        start = perf_counter()
        segment_signature(service, project, segment, {})
        times.append(round((perf_counter() - start) * 1000, 3))
    measure("Signature d’un segment", times)

    path = folder / "source.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=160x90:r=30:d=916",
                    "-c:v", "libx264", "-preset", "ultrafast", "-threads", "3", "-crf", "29",
                    "-g", "60", str(path)], check=True)
    project = Project()
    project.settings.fps_numerator = 30
    cut = 907_833_333
    end = 916_000_000
    project.media["m"] = MediaAsset("m", str(path), path.name, end, 160, 90, 30)
    project.timeline.clips = [TimelineClip("a", "m", 0, 0, cut), TimelineClip("b", "m", cut, cut, end)]
    project.timeline.transitions = [TimelineTransition("t", "crossfade", "a", "b", 800_000, "center")]
    for pos in (cut, cut + 100_000, cut - 100_000):
        times = []
        digests = []
        for _ in range(3):
            start = perf_counter()
            prepared = service.build_video_command(project, pos, hardware_decode=False,
                                                    pixel_format="rgba", prepare_package_bridges=False)
            try:
                cmd = prepared.command
                result = subprocess.run(cmd[:-1] + ["-frames:v", "1", cmd[-1]],
                                        capture_output=True, timeout=120)
                times.append(round((perf_counter() - start) * 1000, 1))
                if result.returncode or len(result.stdout) != prepared.frame_size:
                    raise RuntimeError(result.stderr.decode("utf-8", "replace")[-1200:])
                digests.append(hashlib.sha256(result.stdout).hexdigest()[:12])
            finally:
                prepared.filter_script_path.unlink(missing_ok=True)
        measure(f"Première image à {pos} us", times)
        print("SHA-256 tronqués", digests, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--racine", type=Path, default=Path(__file__).resolve().parents[2])
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="cutdeck_v0210_") as tmp:
        run(args.racine.resolve(), Path(tmp))
