from __future__ import annotations

"""V32.7 regression: lossless transition bridges inside the real live FFmpeg graph.

The historical Windows bug did not come from two equal creative frames: CutDeck
computed correct package output, then switched to a Python side path at the edit
and the presenter stalled/skipped. V32.7 removes that switch. Every package is
rendered first to a lossless RGBA/NUT carrier and FFmpeg consumes that carrier in
one continuous preview stream.

This test uses animated ~30.05 fps HEVC sources, deliberately off the 30 fps
sequence grid. It checks the frames *after the complete live filter graph*, not
just the transition compositor, so edge quantisation/overlay mistakes are caught.
"""

import argparse
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

PARSER = argparse.ArgumentParser()
PARSER.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
PARSER.add_argument("--library", type=Path, default=None)
PARSER.add_argument("--report", type=Path, default=None)
ARGS = PARSER.parse_args()
ROOT = ARGS.root.resolve()
if ARGS.library:
    os.environ["CUTDECK_TRANSITION_NATIVE_LIBRARY"] = str(ARGS.library.resolve())
os.environ["CUTDECK_TRANSITION_PACKAGES"] = str(ROOT / "resources" / "transition_packages")
sys.path.insert(0, str(ROOT / "src"))

from cutdeck import __version__
from cutdeck.core.models import Project, ProjectSettings, MediaAsset, TimelineClip
from cutdeck.core.transition_package import package_transition_ids, transition_package
from cutdeck.core.transitions import transition_render_window_us
from cutdeck.engines.package_transition_renderer import PackageTransitionVideoRenderer
from cutdeck.engines.timeline_engine import TimelineEngine
from cutdeck.infrastructure.ffmpeg_tools import FFmpegTools
from cutdeck.services.live_preview_service import LivePreviewService

PROBLEM_KINDS = (
    "blur_dissolve",
    "horizontal_blur",
    "vertical_blur",
    "film_burn",
    "shake_ii",
    "smooth_push",
    "cross_zoom",
)


def _run(command: list[str]) -> bytes:
    result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode:
        raise RuntimeError(result.stderr.decode("utf-8", "replace")[-4000:])
    return result.stdout


def _make_fixture(root: Path, ffmpeg: str) -> tuple[Path, Path]:
    a = root / "phone-a-hevc.mp4"
    b = root / "phone-b-hevc.mp4"
    sources = (
        (a, "testsrc2=size=320x180:rate=30050/1000:duration=10"),
        (b, "testsrc2=size=320x180:rate=30050/1000:duration=10,hue=h=95"),
    )
    for output, source in sources:
        _run([
            ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", source,
            "-c:v", "libx265", "-preset", "ultrafast",
            "-x265-params", "log-level=error", "-pix_fmt", "yuv420p",
            str(output),
        ])
    return a, b


def _project(a: Path, b: Path, kind: str, *, incoming_at_zero: bool) -> tuple[Project, object]:
    project = Project(
        name="v325-live-bridge-regression",
        settings=ProjectSettings(width=320, height=180, fps_numerator=30, fps_denominator=1),
    )
    project.media = {
        "a": MediaAsset(
            id="a", source_path=str(a), filename=a.name, duration_us=10_000_000,
            width=320, height=180, fps_numerator=30050, fps_denominator=1000,
            video_codec="hevc", has_audio=False, has_video=True,
        ),
        "b": MediaAsset(
            id="b", source_path=str(b), filename=b.name, duration_us=10_000_000,
            width=320, height=180, fps_numerator=30050, fps_denominator=1000,
            video_codec="hevc", has_audio=False, has_video=True,
        ),
    }
    cut_us = 5_024_875
    incoming_source_in = 0 if incoming_at_zero else 2_000_000
    project.timeline.clips = [
        TimelineClip(
            id="a1", media_id="a", timeline_start_us=0,
            source_in_us=1_000_000, source_out_us=6_024_875, track=0,
        ),
        TimelineClip(
            id="b1", media_id="b", timeline_start_us=cut_us,
            source_in_us=incoming_source_in,
            source_out_us=incoming_source_in + 4_000_000,
            track=0,
        ),
    ]
    package = transition_package(kind)
    if package is None:
        raise AssertionError(f"Package manquant: {kind}")
    transition = TimelineEngine(project.timeline).add_transition(
        project,
        kind,
        "a1",
        "b1",
        package.default_duration_us,
        alignment=package.default_alignment,
    )
    return project, transition


def _is_fully_black(frame: bytes) -> bool:
    # Exact RGB black; alpha is irrelevant for the final flattened monitor.
    return (
        max(frame[0::4], default=0) == 0
        and max(frame[1::4], default=0) == 0
        and max(frame[2::4], default=0) == 0
    )


def _check_case(
    service: LivePreviewService,
    project: Project,
    transition,
    *,
    margin_us: int = 400_000,
) -> dict[str, object]:
    window = transition_render_window_us(project, transition)
    if window is None:
        raise AssertionError(f"Fenêtre absente: {transition.kind}")
    start_us = max(0, int(window[0]) - int(margin_us))
    end_us = min(project.timeline.duration_us, int(window[1]) + int(margin_us))
    prepared = service.build_video_command(
        project,
        start_us,
        hardware_decode=False,
        end_us=end_us,
        pixel_format="rgba",
        prepare_package_bridges=True,
    )
    # A hard-cut fallback can also contain no black/duplicate frames. The old
    # test therefore reported PASS when bridge generation had silently failed.
    # Require the package input and its overlay to be present before examining
    # pixels.
    filter_graph = prepared.filter_script_path.read_text(encoding="utf-8")
    if prepared.command.count("-i") < 3 or "pkgmix" not in filter_graph:
        prepared.filter_script_path.unlink(missing_ok=True)
        raise AssertionError(
            f"{transition.kind}: carrier absent du vrai flux live (repli hard-cut)"
        )
    try:
        raw = _run(prepared.command)
    finally:
        prepared.filter_script_path.unlink(missing_ok=True)
    baseline = deepcopy(project)
    baseline.timeline.transitions = []
    baseline_prepared = service.build_video_command(
        baseline,
        start_us,
        hardware_decode=False,
        end_us=end_us,
        pixel_format="rgba",
        prepare_package_bridges=False,
    )
    try:
        baseline_raw = _run(baseline_prepared.command)
    finally:
        baseline_prepared.filter_script_path.unlink(missing_ok=True)
    frame_bytes = prepared.width * prepared.height * 4
    frames = [
        raw[offset:offset + frame_bytes]
        for offset in range(0, len(raw), frame_bytes)
        if len(raw[offset:offset + frame_bytes]) == frame_bytes
    ]
    baseline_frames = [
        baseline_raw[offset:offset + frame_bytes]
        for offset in range(0, len(baseline_raw), frame_bytes)
        if len(baseline_raw[offset:offset + frame_bytes]) == frame_bytes
    ]
    if len(frames) != len(baseline_frames):
        raise AssertionError(
            f"{transition.kind}: le carrier modifie la longueur du flux "
            f"({len(frames)}/{len(baseline_frames)} frames)"
        )
    selected: list[bytes] = []
    outside_mismatches = 0
    for index, frame in enumerate(frames):
        # First integer microsecond belonging to the canonical 30 fps bucket.
        global_us = start_us + (index * 1_000_000 + 29) // 30
        if window[0] <= global_us < window[1]:
            selected.append(frame)
        elif frame != baseline_frames[index]:
            outside_mismatches += 1
    if not selected:
        raise AssertionError(f"Aucune frame de transition: {transition.kind}")
    digests = [hashlib.sha256(frame).digest() for frame in selected]
    duplicate_indices = [
        index for index, (a, b) in enumerate(zip(digests, digests[1:]), start=1)
        if a == b
    ]
    # A few authored effects deliberately settle on exact B one frame before
    # their strict endpoint. That is a 33 ms endpoint hold, not a return to an
    # older source image. Any duplicate earlier in the window remains a hard
    # failure.
    endpoint_hold_indices = [
        index for index in duplicate_indices if index == len(selected) - 1
    ]
    internal_duplicate_indices = [
        index for index in duplicate_indices if index != len(selected) - 1
    ]
    black_indices = [
        index for index, frame in enumerate(selected) if _is_fully_black(frame)
    ]
    baseline_black_indices: list[int] = []
    selected_cursor = 0
    for index, frame in enumerate(frames):
        global_us = start_us + (index * 1_000_000 + 29) // 30
        if window[0] <= global_us < window[1]:
            if _is_fully_black(baseline_frames[index]):
                baseline_black_indices.append(selected_cursor)
            selected_cursor += 1
    duplicates = len(internal_duplicate_indices)
    black = len(black_indices)
    if duplicates:
        raise AssertionError(
            f"{transition.kind}: {duplicates} frame(s) consécutive(s) identique(s) "
            f"dans le flux live, indices={internal_duplicate_indices}"
        )
    if black:
        raise AssertionError(
            f"{transition.kind}: {black} écran(s) noir(s) dans la fenêtre de "
            f"transition, indices={black_indices}, "
            f"baseline_noir={baseline_black_indices}"
        )
    if outside_mismatches:
        raise AssertionError(
            f"{transition.kind}: {outside_mismatches} frame(s) altérée(s) hors de la "
            "fenêtre de transition (fuite ou retour d'une ancienne image)"
        )
    return {
        "kind": transition.kind,
        "alignment": transition.alignment,
        "duration_us": transition.duration_us,
        "frames_checked": len(selected),
        "duplicates": duplicates,
        "endpoint_holds": len(endpoint_hold_indices),
        "black_frames": black,
        "outside_window_mismatches": outside_mismatches,
    }


def main() -> int:
    if __version__ != "0.4.5.32.7":
        raise AssertionError(f"Version inattendue: {__version__}")
    tools = FFmpegTools.locate()
    if not tools.available:
        raise RuntimeError("FFmpeg/FFprobe requis pour la recette V32.7")

    rows: list[dict[str, object]] = []
    phone_rows: list[dict[str, object]] = []
    failures: list[str] = []
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="cutdeck-v325-bridges-") as directory:
        root = Path(directory)
        a, b = _make_fixture(root, tools.ffmpeg)
        service = LivePreviewService(tools)
        service.package_transition_renderer = PackageTransitionVideoRenderer(
            tools,
            service.transition_runtime,
            root / "bridge-cache",
        )
        # Full package sweep with physical handles on both rushes.
        for kind in package_transition_ids():
            project, transition = _project(a, b, kind, incoming_at_zero=False)
            try:
                rows.append(_check_case(service, project, transition))
            except AssertionError as exc:
                failures.append(str(exc))
        # Exact Pixel-like shape from the Windows reports: incoming rush begins
        # at source frame zero, so centered effects are resolved safely instead
        # of fabricating preroll.
        for kind in PROBLEM_KINDS:
            project, transition = _project(a, b, kind, incoming_at_zero=True)
            try:
                phone_rows.append(_check_case(service, project, transition))
            except AssertionError as exc:
                failures.append("source-in-zero: " + str(exc))

    report = {
        "version": __version__,
        "status": "PASS_LIVE_LOSSLESS_BRIDGES" if not failures else "FAIL",
        "backend": service.transition_runtime.backend_name,
        "fixture": "animated HEVC 320x180 30.05 fps -> 30 fps sequence",
        "all_packages": rows,
        "phone_source_in_zero": phone_rows,
        "failures": failures,
        "elapsed_seconds": round(time.monotonic() - started, 3),
    }
    text = json.dumps(report, ensure_ascii=False, indent=2)
    print(text)
    if ARGS.report:
        ARGS.report.write_text(text + "\n", encoding="utf-8")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
