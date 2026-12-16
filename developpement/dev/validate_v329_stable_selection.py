"""Validation de la sélection native stable Cuvio V32.9."""

from __future__ import annotations

import argparse
import ast
import compileall
import json
from pathlib import Path
import subprocess
import sys
import tempfile


PARSER = argparse.ArgumentParser()
PARSER.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
PARSER.add_argument("--skip-export", action="store_true")
PARSER.add_argument("--report", type=Path)
ARGS = PARSER.parse_args()
ROOT = ARGS.root.resolve()
sys.path.insert(0, str(ROOT / "src"))

from cuvio import __version__
from cuvio.core.models import MediaAsset, Project, ProjectSettings, TimelineClip
from cuvio.core.models.transition import (
    ESSENTIAL_TRANSITION_KINDS,
    TRANSITION_KINDS,
    TimelineTransition,
    default_transition_alignment,
)
from cuvio.core.transition_library import library_families, library_items
from cuvio.core.transition_package import TransitionPackageRegistry
from cuvio.engines.export_engine import ExportEngine, ExportSettings
from cuvio.engines.timeline_engine import TimelineEngine
from cuvio.infrastructure.ffmpeg_tools import FFmpegTools


def check(value: bool, message: str) -> None:
    if not value:
        raise AssertionError(message)


def run(command: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command, check=True, text=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )


def longest_identical_run(hashes: list[str]) -> int:
    longest = current = 0
    previous = None
    for value in hashes:
        current = current + 1 if value == previous else 1
        longest = max(longest, current)
        previous = value
    return longest


def project_for(a: Path, b: Path) -> Project:
    project = Project(
        name="V32.9 Stable Selection QA",
        settings=ProjectSettings(
            width=640, height=360, fps_numerator=25, fps_denominator=1,
        ),
    )
    project.media = {
        "a": MediaAsset(
            id="a", source_path=str(a), filename=a.name,
            duration_us=3_000_000, width=320, height=180,
            fps_numerator=25, video_codec="h264", has_audio=False,
        ),
        "b": MediaAsset(
            id="b", source_path=str(b), filename=b.name,
            duration_us=3_000_000, width=640, height=360,
            fps_numerator=30, video_codec="hevc", has_audio=False,
        ),
    }
    project.timeline.clips = [
        TimelineClip(
            id="c1", media_id="a", timeline_start_us=0,
            source_in_us=500_000, source_out_us=2_500_000, track=0,
        ),
        TimelineClip(
            id="c2", media_id="b", timeline_start_us=2_000_000,
            source_in_us=500_000, source_out_us=2_500_000, track=0,
        ),
    ]
    return project


check(__version__ == "0.14.5", f"Version inattendue: {__version__}")
expected = {
    "crossfade", "soft_dissolve", "fade_black", "fade_white",
    "slide_left", "slide_right", "slide_up", "slide_down",
    "push", "cinema_shutter",
}
check(set(ESSENTIAL_TRANSITION_KINDS) == expected, "Sélection stable incorrecte")
check(set(TRANSITION_KINDS) == expected, "Des transitions retirées restent créables")

items = library_items()
families = library_families(items)
check({item.kind for item in items} == expected, "Bibliothèque stable incorrecte")
check(
    {family.key for family in families}
    == {"fades", "directional_slides", "simple_push", "cinema_shutter"},
    "Familles stables incorrectes",
)
check(not any(item.heavy for item in items), "Une transition lourde reste visible")

registry = TransitionPackageRegistry((ROOT / "resources" / "transition_packages",))
check(not registry.packages(), "Des packages créatifs sont encore livrés")

migrated: dict[str, str] = {}
for retired in (
    "horizontal_blur", "vertical_blur", "shake_ii", "whip_pan",
    "zoom_pull", "pixel_stretch", "studio_mouse_bite",
    "package_confetti_burst", "package_balloon_flyby",
    "film_burn", "circle_reveal", "studio_iris", "spiral",
):
    transition = TimelineTransition(
        id="t", kind=retired, outgoing_clip_id="a", incoming_clip_id="b",
    )
    transition.clamp()
    check(transition.kind == "crossfade", f"Migration absente pour {retired}")
    migrated[retired] = transition.kind

for retained in expected:
    transition = TimelineTransition(
        id="t", kind=retained, outgoing_clip_id="a", incoming_clip_id="b",
    )
    transition.clamp()
    check(transition.kind == retained, f"Transition stable migrée par erreur: {retained}")

timeline_source = (ROOT / "src/cuvio/ui/timeline_view.py").read_text(encoding="utf-8")
timeline_tree = ast.parse(timeline_source)
transition_item_class = next(
    node for node in timeline_tree.body
    if isinstance(node, ast.ClassDef) and node.name == "TransitionGraphicsItem"
)
release_method = next(
    node for node in transition_item_class.body
    if isinstance(node, ast.FunctionDef) and node.name == "mouseReleaseEvent"
)
release_text = ast.unparse(release_method)
check(
    release_text.index("self.unsetCursor()")
    < release_text.index("self.duration_callback(transition_id, duration)"),
    "Le callback destructeur précède encore unsetCursor",
)

playback_source = (
    ROOT / "src/cuvio/infrastructure/live_playback_backend.py"
).read_text(encoding="utf-8")
check("PREBUFFER_FRAMES = 1" in playback_source, "Prébuffer vidéo != 1")
check("PREBUFFER_MS = 40" in playback_source, "Prébuffer audio != 40 ms")
check("video_media_ids.issubset(self.source_overrides)" in playback_source, "Décodage proxy CPU absent")
preview_source = (ROOT / "src/cuvio/services/live_preview_service.py").read_text(encoding="utf-8")
check('"-threads",\n            "2"' in preview_source, "Pool de décodage preview non borné")
check('"-filter_complex_threads",\n            "2"' in preview_source, "Pool de filtres preview non borné")

exports: dict[str, object] = {}
tools = FFmpegTools.locate()
if not ARGS.skip_export and tools.available:
    with tempfile.TemporaryDirectory(prefix="cuvio-stable-selection-") as temp:
        root = Path(temp)
        a, b = root / "a.mp4", root / "b.mp4"
        run([
            tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25:duration=3",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(a),
        ])
        run([
            tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30:duration=3,hue=h=95",
            "-c:v", "libx265", "-preset", "ultrafast",
            "-x265-params", "log-level=error", "-pix_fmt", "yuv420p", str(b),
        ])
        settings = ExportSettings(
            key="qa", label="QA", description="", width=640, height=360,
            fps_numerator=25, fps_denominator=1, audio_sample_rate=48_000,
            preset="ultrafast", crf=28,
        )
        for kind in sorted(expected):
            project = project_for(a, b)
            TimelineEngine(project.timeline).add_transition(
                project, kind, "c1", "c2", 400_000,
                alignment=default_transition_alignment(kind),
            )
            output = root / f"{kind}.mp4"
            result = ExportEngine(tools).export(project, output, settings=settings)
            probe = json.loads(run([
                tools.ffprobe, "-v", "error", "-show_entries",
                "stream=codec_name,width,height,r_frame_rate",
                "-of", "json", str(output),
            ]).stdout)
            video = next(stream for stream in probe["streams"] if stream.get("width"))
            check(result.duration_us == 4_000_000, f"Durée invalide pour {kind}")
            check(video.get("codec_name") == "h264", f"Export invalide pour {kind}")
            framehash = run([
                tools.ffmpeg, "-hide_banner", "-loglevel", "error",
                "-i", str(output), "-an",
                "-vf", "trim=start=1.55:end=2.85,setpts=PTS-STARTPTS,scale=64:36,format=gray",
                "-f", "framehash", "-",
            ]).stdout
            hashes = [
                line.rsplit(",", 1)[-1].strip()
                for line in framehash.splitlines()
                if line and not line.startswith("#") and "," in line
            ]
            repeated = longest_identical_run(hashes)
            check(len(hashes) >= 30, f"Fenêtre vidéo trop courte pour {kind}")
            check(repeated <= 3, f"Image figée détectée pour {kind}: {repeated} frames")
            exports[kind] = {
                "duration_us": result.duration_us,
                "video": video,
                "transition_window_frames": len(hashes),
                "max_identical_run": repeated,
            }

check(compileall.compile_dir(str(ROOT / "src"), quiet=1, force=True), "Compilation Python échouée")

report = {
    "version": __version__,
    "status": "PASS_STABLE_SELECTION",
    "library": {"visible": len(items), "families": len(families), "kinds": sorted(expected)},
    "creative_packages": 0,
    "retired_migrations": migrated,
    "deleted_item_crash_guard": True,
    "startup": {"video_prebuffer_frames": 1, "audio_prebuffer_ms": 40, "proxy_decode": "software"},
    "exports": exports if exports else "skipped",
}
text = json.dumps(report, ensure_ascii=False, indent=2)
print(text)
if ARGS.report:
    ARGS.report.write_text(text + "\n", encoding="utf-8")
