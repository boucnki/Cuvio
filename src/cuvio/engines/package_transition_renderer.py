from __future__ import annotations

"""Lossless RGBA transport for V2 transitions in the final FFmpeg export.

Live playback is direct raw-frame composition. Final export still needs a short
video input that can be attached to its monolithic FFmpeg graph, but since the
pre-V31 architecture pass that carrier is a raw RGBA NUT stream: no H.264, no
YUV420 chroma loss and no second creative implementation. Preview and export
therefore consume frames produced by the same runtime and canonical clock.
"""

from collections.abc import Callable, Collection, Mapping
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
from typing import TYPE_CHECKING
from uuid import uuid4

from cuvio.core.keyframes import ANIMATABLE_PROPERTY_LIMITS
from cuvio.core.models import Project, TimelineClip
from cuvio.core.models.timeline import Timeline
from cuvio.core.transitions import resolved_transition_alignment
from cuvio.core.transition_contract import (
    SourceTimePolicy,
    canonical_transition_frame_count,
    transition_temporal_contract,
)
from cuvio.core.transition_package import transition_package
from cuvio.infrastructure.ffmpeg_tools import HIDDEN_PROCESS_FLAGS, FFmpegTools
from cuvio.services.diagnostic_service import diagnostic_log

if TYPE_CHECKING:
    from cuvio.core.models import TimelineTransition
    from cuvio.engines.export_engine import ExportSettings
    from cuvio.engines.transition_runtime import TransitionRuntime


RenderProject = Callable[[Project, Path, "ExportSettings", threading.Event | None], None]
_RENDER_LOCK = threading.RLock()
# Schema 10 invalidates V32.5 preview carriers: despite their .nut suffix,
# LivePreviewService produced those side inputs through the H.264/YUV420 export
# path. Reusing them would preserve the very temporal/chroma artefacts fixed by
# the dedicated RGBA renderer below.
_BRIDGE_SCHEMA = 10
_BRIDGE_CODEC = "rawvideo"
_BRIDGE_PIXEL_FORMAT = "rgba"
_BRIDGE_CONTAINER = "nut"


class PackageTransitionVideoRenderer:
    def __init__(
        self, tools: FFmpegTools, runtime: "TransitionRuntime", cache_root: Path,
        *, max_bytes: int = 1024 * 1024 * 1024,
    ) -> None:
        self.tools = tools
        self.runtime = runtime
        self.root = Path(cache_root)
        self.max_bytes = max(32 * 1024 * 1024, int(max_bytes))
        self.root.mkdir(parents=True, exist_ok=True)

    def cached(
        self, project: Project, settings: "ExportSettings",
        *, transition_ids: Collection[str] | None = None,
    ) -> dict[str, Path]:
        """Return complete carriers without doing any rendering.

        Playback calls this latency-safe path.  A missing heavy transition is
        therefore a deterministic hard cut for the current session while the
        background warmer prepares it for the next one; pressing Play can
        never synchronously launch several FFmpeg exports again.
        """
        prepared: dict[str, Path] = {}
        selected = None if transition_ids is None else {str(value) for value in transition_ids}
        for transition in project.timeline.transitions:
            if selected is not None and transition.id not in selected:
                continue
            if transition_package(transition.kind) is None:
                continue
            key = self._cache_key(project, transition, settings)
            destination = self.root / key[:2] / f"{key}.nut"
            try:
                if destination.is_file() and destination.stat().st_size > 256:
                    os.utime(destination, None)
                    prepared[transition.id] = destination
            except OSError:
                # A concurrent prune/replace simply means that this playback
                # session keeps the hard-cut fallback.
                continue
        return prepared

    def prepare(
        self, project: Project, settings: "ExportSettings", render_project: RenderProject,
        *, transition_ids: Collection[str] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Path]:
        prepared: dict[str, Path] = {}
        selected = None if transition_ids is None else {str(value) for value in transition_ids}
        for transition in project.timeline.transitions:
            if cancel_event is not None and cancel_event.is_set():
                break
            if selected is not None and transition.id not in selected:
                continue
            package = transition_package(transition.kind)
            if package is None:
                continue
            key = self._cache_key(project, transition, settings)
            destination = self.root / key[:2] / f"{key}.nut"
            if destination.is_file() and destination.stat().st_size > 256:
                os.utime(destination, None)
                prepared[transition.id] = destination
                continue
            with _RENDER_LOCK:
                if cancel_event is not None and cancel_event.is_set():
                    break
                if not destination.is_file() or destination.stat().st_size <= 256:
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    try:
                        self._render(
                            project, transition, settings, destination,
                            render_project, cancel_event,
                        )
                    except InterruptedError:
                        break
                    except Exception as exc:
                        destination.unlink(missing_ok=True)
                        diagnostic_log(
                            "transition_v2_prepare_failed",
                            level="ERROR",
                            transition_id=transition.id,
                            kind=transition.kind,
                            error_type=type(exc).__name__,
                            error=str(exc)[-4000:],
                            fallback="hard_cut",
                        )
                        continue
            if destination.is_file() and destination.stat().st_size > 256:
                prepared[transition.id] = destination
        self.prune()
        return prepared

    def _render(
        self, project: Project, transition: "TimelineTransition",
        settings: "ExportSettings", destination: Path, render_project: RenderProject,
        cancel_event: threading.Event | None,
    ) -> None:
        package = transition_package(transition.kind)
        if package is None:
            return
        temporary = destination.with_name(f".{destination.name}.{uuid4().hex}.partial")
        try:
            with tempfile.TemporaryDirectory(prefix="cutdeck_transition_v2_", ignore_cleanup_errors=True) as directory:
                root = Path(directory)
                side_a = root / "source-a.nut"
                side_b = root / "source-b.nut"
                _raise_if_cancelled(cancel_event)
                render_project(
                    _side_project(project, transition, "a"), side_a,
                    settings, cancel_event,
                )
                _raise_if_cancelled(cancel_event)
                render_project(
                    _side_project(project, transition, "b"), side_b,
                    settings, cancel_event,
                )
                _raise_if_cancelled(cancel_event)
                self._compose(
                    package, transition, settings, side_a, side_b,
                    temporary, cancel_event,
                )
            _raise_if_cancelled(cancel_event)
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)

    def _compose(
        self, package, transition, settings, side_a: Path, side_b: Path,
        output: Path, cancel_event: threading.Event | None,
    ) -> None:
        width, height = int(settings.width), int(settings.height)
        fps_n, fps_d = int(settings.fps_numerator), max(1, int(settings.fps_denominator))
        frame_count = canonical_transition_frame_count(transition.duration_us, fps_n, fps_d)
        fps_text = f"{fps_n}/{fps_d}"
        frame_bytes = width * height * 4
        # Side carriers are already rendered at the exact target size/FPS in
        # raw RGBA NUT. Decoding them through scale+fps+format again wasted a
        # full filter pass per side and could introduce needless frame
        # resampling. Decode the authored carrier directly.
        decode = lambda path: subprocess.Popen(
            [self.tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-i", str(path),
             "-an", "-frames:v", str(frame_count), "-fps_mode", "passthrough",
             "-f", "rawvideo", "-pix_fmt", "rgba", "pipe:1"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=HIDDEN_PROCESS_FLAGS,
        )
        a_process, b_process = decode(side_a), decode(side_b)
        encoder = subprocess.Popen(
            [self.tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
             "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{width}x{height}",
             "-r", fps_text, "-i", "pipe:0", "-an", "-fps_mode", "passthrough",
             # Keep the transition carrier byte-for-byte lossless.  Rawvideo in
             # NUT is self-describing, seekable by FFmpeg and preserves RGBA;
             # unlike the former H.264/YUV420 bridge it cannot alter chroma,
             # alpha or edge pixels before the final project encode.
             "-c:v", _BRIDGE_CODEC, "-pix_fmt", _BRIDGE_PIXEL_FORMAT,
             "-f", _BRIDGE_CONTAINER, str(output)],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            creationflags=HIDDEN_PROCESS_FLAGS,
        )
        assert a_process.stdout and b_process.stdout and encoder.stdin
        program = package.compile(
            width, height, parameters=transition.recipe_parameters,
            random_seed=transition.random_seed,
        )
        assets = package.load_assets()
        try:
            for index in range(frame_count):
                _raise_if_cancelled(cancel_event)
                current_a = _read_exact(a_process.stdout, frame_bytes)
                current_b = _read_exact(b_process.stdout, frame_bytes)
                if len(current_a) != frame_bytes or len(current_b) != frame_bytes:
                    raise RuntimeError(
                        "Une source V2 n'a pas produit toutes ses images ; "
                        "Cuvio refuse de dupliquer la dernière frame."
                    )
                frame = self.runtime.render_frame(
                    program, current_a, current_b,
                    frame_index=index, frame_count=frame_count,
                    source_a_identity=f"{side_a}:{index}",
                    source_b_identity=f"{side_b}:{index}", assets=assets,
                    # The encoded bridge already owns a content-addressed
                    # cache. Compressing every raw RGBA frame as well caused
                    # needless disk scans and long GIL-held stalls.
                    use_cache=False,
                )
                # Every V2 package has a strict endpoint contract.  Refuse a
                # carrier that starts/ends on a synthesized black/held frame
                # instead of silently shipping it to preview/export.
                if index == 0 and frame != current_a:
                    raise RuntimeError("Transition V2: le début rendu n'est pas exactement A.")
                if index == frame_count - 1 and frame != current_b:
                    raise RuntimeError("Transition V2: la fin rendue n'est pas exactement B.")
                encoder.stdin.write(frame)
            encoder.stdin.close()
            if encoder.wait() != 0:
                details = (encoder.stderr.read() if encoder.stderr else b"").decode("utf-8", "replace")
                raise RuntimeError(f"Encodage de transition V2 impossible : {details[-1200:]}")
        finally:
            for process in (a_process, b_process):
                # Close the raw-video read end first.  If FFmpeg is blocked
                # writing a future frame into a full pipe, waiting before
                # closing stdout can deadlock the transition export.
                if process.stdout is not None:
                    try:
                        process.stdout.close()
                    except OSError:
                        pass
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=0.8)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=0.8)
                if process.stderr is not None:
                    try:
                        process.stderr.close()
                    except OSError:
                        pass
            if encoder.poll() is None:
                encoder.terminate()
                encoder.wait()
            if encoder.stdin is not None and not encoder.stdin.closed:
                encoder.stdin.close()
            if encoder.stderr is not None:
                encoder.stderr.close()
            if not output.is_file() or output.stat().st_size <= 256:
                output.unlink(missing_ok=True)

    def _cache_key(self, project: Project, transition, settings) -> str:
        clips = {
            clip.id: clip for clip in project.timeline.clips
            if clip.id in {transition.outgoing_clip_id, transition.incoming_clip_id}
        }
        media = {}
        for clip in clips.values():
            asset = project.media.get(clip.media_id)
            if asset is None:
                continue
            try:
                file_stat = Path(asset.source_path).stat()
                identity = [file_stat.st_size, file_stat.st_mtime_ns]
            except OSError:
                identity = [0, 0]
            media[asset.id] = [asset.source_path, *identity]
        package = transition_package(transition.kind)
        package_identity: list[object] = []
        if package is not None:
            try:
                package_stat = package.source_path.stat()
                package_identity = [
                    package.version,
                    str(package.source_path),
                    package_stat.st_size,
                    package_stat.st_mtime_ns,
                ]
            except OSError:
                package_identity = [package.version, str(package.source_path), 0, 0]
        payload = {
            "schema": _BRIDGE_SCHEMA,
            "transition": transition.to_dict(),
            "clips": {key: value.to_dict() for key, value in sorted(clips.items())},
            "media": media,
            "package": package_identity,
            "settings": [
                settings.width, settings.height,
                settings.fps_numerator, settings.fps_denominator,
                _BRIDGE_CODEC, _BRIDGE_PIXEL_FORMAT, _BRIDGE_CONTAINER,
            ],
        }
        return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    def prune(self) -> int:
        entries = []
        total = 0
        for path in tuple(self.root.glob("*/*.nut")) + tuple(self.root.glob("*/*.mp4")):
            try:
                info = path.stat()
            except OSError:
                continue
            total += info.st_size
            entries.append((info.st_mtime, info.st_size, path))
        removed = 0
        for _modified, size, path in sorted(entries):
            if total <= self.max_bytes:
                break
            try:
                path.unlink()
            except OSError:
                continue
            total -= size
            removed += 1
        deadline = time.time() - 3600
        for path in self.root.glob("*/.*.partial"):
            try:
                if path.stat().st_mtime < deadline:
                    path.unlink()
            except OSError:
                pass
        return removed


def _side_project(project: Project, transition, side: str) -> Project:
    """Build one continuous visual side around the edit.

    V0.4.5.23 no longer invents a freeze at the cut when the source file has a
    real pre/post-roll handle.  That old behaviour was the main source of the
    "same image repeats" impression on centred creative transitions.  Missing
    physical handles now fail cleanly instead of cloning a boundary frame; only
    explicit temporal HOLD policies and true still images may remain held.
    """

    clips = {clip.id: clip for clip in project.timeline.clips}
    outgoing = clips[transition.outgoing_clip_id]
    incoming = clips[transition.incoming_clip_id]
    duration = int(transition.duration_us)
    alignment = resolved_transition_alignment(project, transition)
    contract = transition_temporal_contract(transition.kind, alignment)
    left_span = duration // 2 if alignment == "center" else (duration if alignment == "before" else 0)
    right_span = duration - left_span
    segments: list[TimelineClip] = []

    if side == "a":
        template = outgoing
        if outgoing.is_freeze_frame or project.media[outgoing.media_id].is_image:
            segments.append(_freeze_copy(
                outgoing,
                outgoing.freeze_source_us if outgoing.is_freeze_frame else outgoing.source_in_us,
                0,
                duration,
                "a-static",
                local_position_us=max(0, outgoing.duration_us - 1),
            ))
        else:
            if contract.outgoing_video is SourceTimePolicy.TIMELINE:
                segments.append(_continuous_side_copy(
                    project,
                    outgoing,
                    cut_source_us=outgoing.source_out_us,
                    left_span=left_span,
                    duration=duration,
                    suffix="a-continuous",
                    edge_local_position_us=max(0, outgoing.duration_us - 1),
                ))
            else:
                if left_span:
                    segments.extend(_outgoing_segments(outgoing, left_span, start_us=0))
                if right_span and contract.outgoing_video is SourceTimePolicy.HOLD_LAST:
                    segments.append(_freeze_copy(
                        outgoing, max(outgoing.source_in_us, outgoing.source_out_us - 1),
                        left_span, right_span, "a-hold-policy",
                        local_position_us=max(0, outgoing.duration_us - 1),
                    ))
    else:
        template = incoming
        if incoming.is_freeze_frame or project.media[incoming.media_id].is_image:
            segments.append(_freeze_copy(
                incoming,
                incoming.freeze_source_us if incoming.is_freeze_frame else incoming.source_in_us,
                0,
                duration,
                "b-static",
                local_position_us=0,
            ))
        else:
            if contract.incoming_video is SourceTimePolicy.TIMELINE:
                segments.append(_continuous_side_copy(
                    project,
                    incoming,
                    cut_source_us=incoming.source_in_us,
                    left_span=left_span,
                    duration=duration,
                    suffix="b-continuous",
                    edge_local_position_us=0,
                ))
            else:
                if left_span and contract.incoming_video is SourceTimePolicy.HOLD_FIRST:
                    segments.append(_freeze_copy(
                        incoming, incoming.source_in_us, 0, left_span, "b-hold-policy",
                        local_position_us=0,
                    ))
                if right_span:
                    segments.extend(_incoming_segments(incoming, right_span, start_us=left_span))

    if not segments:
        # A pathological zero-span alignment should never reach here, but a
        # one-frame carrier is safer than producing an empty FFmpeg graph.
        source_us = template.freeze_source_us if template.is_freeze_frame else template.source_in_us
        segments.append(_freeze_copy(template, source_us, 0, max(1, duration), "safety", local_position_us=0))

    result = deepcopy(project)
    result.timeline = Timeline(
        clips=segments, transitions=[], video_track_count=1, audio_track_count=1,
    )
    result.media = {template.media_id: deepcopy(project.media[template.media_id])}
    # Side renders are visual carriers only. A preview proxy intentionally has
    # no audio stream even when the original asset metadata says otherwise.
    result.media[template.media_id].has_audio = False
    result.media[template.media_id].audio_codec = ""
    result.subtitles = []
    return result


def _continuous_side_copy(
    project: Project,
    clip: TimelineClip,
    *,
    cut_source_us: int,
    left_span: int,
    duration: int,
    suffix: str,
    edge_local_position_us: int,
) -> TimelineClip:
    """Build one CFR source interval across the whole transition window.

    Splitting a centred 680 ms transition into two 340 ms clips quantized each
    half independently. At 30 fps their PTS grids do not meet: the carrier's
    final bucket became black or repeated an earlier frame. One physical source
    interval is quantized exactly once, so frame N can never jump back to a
    frame from the preceding half.
    """
    media = project.media[clip.media_id]
    source_left = max(0, clip.timeline_to_source_offset_us(left_span))
    source_duration = max(1, clip.timeline_to_source_offset_us(duration))
    source_start = int(cut_source_us) - source_left
    source_end = source_start + source_duration
    if source_start < 0 or source_end > int(media.duration_us):
        raise RuntimeError(
            "Transition V2 impossible : le média ne possède pas assez d'images "
            "autour de la coupe. Réduisez la durée de la transition."
        )
    if source_start > int(clip.source_out_us) or source_end < int(clip.source_in_us):
        raise RuntimeError("Transition V2 impossible : intervalle source hors du clip.")
    return _edge_play_copy(
        clip,
        source_start_us=source_start,
        source_duration_us=source_duration,
        timeline_start_us=0,
        suffix=suffix,
        edge_local_position_us=edge_local_position_us,
    )


def _outgoing_segments(clip: TimelineClip, span: int, *, start_us: int) -> list[TimelineClip]:
    if span <= 0:
        return []
    if clip.duration_us < span:
        raise RuntimeError(
            "Transition V2 impossible sans répéter le début du plan sortant. "
            "Réduisez la durée de la transition."
        )
    local_start = clip.duration_us - span
    return [_play_copy(clip, local_start, span, start_us, "a-play")]


def _incoming_segments(clip: TimelineClip, span: int, *, start_us: int) -> list[TimelineClip]:
    if span <= 0:
        return []
    if clip.duration_us < span:
        raise RuntimeError(
            "Transition V2 impossible sans répéter la fin du plan entrant. "
            "Réduisez la durée de la transition."
        )
    return [_play_copy(clip, 0, span, start_us, "b-play")]


def _outgoing_postroll_segments(
    project: Project, clip: TimelineClip, span: int, *, start_us: int
) -> list[TimelineClip]:
    media = project.media[clip.media_id]
    if span <= 0:
        return []
    requested_source = max(1, clip.timeline_to_source_offset_us(span))
    available_source = min(
        requested_source, max(0, int(media.duration_us) - int(clip.source_out_us))
    )
    result: list[TimelineClip] = []
    if available_source > 0:
        timeline_play = min(span, clip.source_to_timeline_offset_us(available_source))
        result.append(_edge_play_copy(
            clip,
            source_start_us=clip.source_out_us,
            source_duration_us=available_source,
            timeline_start_us=start_us,
            suffix="a-postroll",
            edge_local_position_us=max(0, clip.duration_us - 1),
        ))
    else:
        timeline_play = 0
    remaining = max(0, span - timeline_play)
    if remaining:
        raise RuntimeError(
            "Transition V2 impossible : le plan sortant ne possède pas assez "
            "d'images après la coupe. Aucun gel automatique n'est créé."
        )
    return result


def _incoming_preroll_segments(
    project: Project, clip: TimelineClip, span: int, *, start_us: int
) -> list[TimelineClip]:
    if span <= 0:
        return []
    requested_source = max(1, clip.timeline_to_source_offset_us(span))
    available_source = min(requested_source, max(0, int(clip.source_in_us)))
    timeline_play = min(span, clip.source_to_timeline_offset_us(available_source)) if available_source else 0
    missing = max(0, span - timeline_play)
    if missing:
        raise RuntimeError(
            "Transition V2 impossible : le plan entrant ne possède pas assez "
            "d'images avant la coupe. Aucun gel automatique n'est créé."
        )
    result: list[TimelineClip] = []
    if available_source > 0:
        result.append(_edge_play_copy(
            clip,
            source_start_us=clip.source_in_us - available_source,
            source_duration_us=available_source,
            timeline_start_us=start_us,
            suffix="b-preroll",
            edge_local_position_us=0,
        ))
    return result


def _edge_play_copy(
    clip: TimelineClip,
    *,
    source_start_us: int,
    source_duration_us: int,
    timeline_start_us: int,
    suffix: str,
    edge_local_position_us: int,
) -> TimelineClip:
    """Play a physical source handle while holding edge visual properties."""

    value = deepcopy(clip)
    value.id = f"{clip.id}-{suffix}"
    value.track = 0
    value.timeline_start_us = int(timeline_start_us)
    value.source_in_us = max(0, int(source_start_us))
    value.source_out_us = max(value.source_in_us + 1, value.source_in_us + int(source_duration_us))
    value.is_freeze_frame = False
    value.freeze_duration_us = 0
    value.property_keyframes = {}
    edge_position = clip.timeline_start_us + min(
        max(0, int(edge_local_position_us)), max(0, clip.duration_us - 1)
    )
    for name in ANIMATABLE_PROPERTY_LIMITS:
        if hasattr(value, name):
            setattr(value, name, clip.property_value_at(name, edge_position))
    value.video_fade_in_us = value.video_fade_out_us = 0
    value.audio_fade_in_us = value.audio_fade_out_us = 0
    value.muted = True
    return value


def _play_copy(clip: TimelineClip, local_start: int, duration: int, timeline_start: int, suffix: str) -> TimelineClip:
    value = deepcopy(clip)
    value.id = f"{clip.id}-{suffix}"
    value.track = 0
    value.timeline_start_us = int(timeline_start)
    source_start = clip.source_in_us + clip.timeline_to_source_offset_us(local_start)
    value.source_in_us = source_start
    value.source_out_us = min(clip.source_out_us, source_start + clip.timeline_to_source_offset_us(duration))
    value.property_keyframes = clip.sliced_property_keyframes(local_start, local_start + duration)
    value.video_fade_in_us = value.video_fade_out_us = 0
    value.audio_fade_in_us = value.audio_fade_out_us = 0
    value.muted = True
    return value


def _freeze_copy(
    clip: TimelineClip, source_us: int, timeline_start: int, duration: int,
    suffix: str, *, local_position_us: int,
) -> TimelineClip:
    value = deepcopy(clip)
    value.id = f"{clip.id}-{suffix}"
    value.track = 0
    value.timeline_start_us = int(timeline_start)
    value.is_freeze_frame = True
    value.freeze_source_us = max(0, int(source_us))
    value.freeze_duration_us = max(1, int(duration))
    value.source_in_us = value.freeze_source_us
    value.source_out_us = value.freeze_source_us + 1
    original_position = clip.timeline_start_us + min(max(0, local_position_us), max(0, clip.duration_us - 1))
    for name in ANIMATABLE_PROPERTY_LIMITS:
        if hasattr(value, name):
            setattr(value, name, clip.property_value_at(name, original_position))
    value.property_keyframes = {}
    value.video_fade_in_us = value.video_fade_out_us = 0
    value.audio_fade_in_us = value.audio_fade_out_us = 0
    value.muted = True
    return value


def _raise_if_cancelled(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise InterruptedError("Rendu de transition V2 annulé.")


def _read_exact(stream, count: int) -> bytes:
    chunks = bytearray()
    while len(chunks) < count:
        block = stream.read(count - len(chunks))
        if not block:
            break
        chunks.extend(block)
    return bytes(chunks)
