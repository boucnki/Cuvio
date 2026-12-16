from __future__ import annotations

"""Direct raw-frame playback for installable Transition Runtime V2 packages.

V0.4.5.20 deliberately keeps final export on the proven encoded bridge, but
live playback no longer creates source-A.mp4/source-B.mp4/bridge.mp4. The two
visual sides are decoded directly to RGBA pipes, composed frame-by-frame by the
shared transition runtime and injected into the monitor buffer.
"""

from copy import deepcopy
from dataclasses import dataclass
from collections import OrderedDict
from bisect import bisect_left, bisect_right
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import zlib
from typing import Any, Mapping

from cuvio.core.models import Project, TimelineTransition
from cuvio.core.transitions import clip_by_id, transition_render_window_us
from cuvio.core.transition_package import transition_package
from cuvio.core.transition_library import HEAVY_KINDS
from cuvio.core.transition_contract import (
    canonical_transition_frame_count,
    canonical_transition_frame_index,
)
from cuvio.engines.package_transition_renderer import _side_project
from cuvio.services.diagnostic_service import diagnostic_log




# Cross-session preview cache. Heavy creative transitions are deterministic for
# a given project/package/preview configuration, so recalculating Film Burn or
# Shake every time Play is pressed is pure work. The cache stores immutable
# in-memory frame tuples only; very large transitions that spill to a tempfile
# remain session-local. A striped single-flight lock guarantees that concurrent
# Play/Seek requests do not calculate the same transition twice.
_PREVIEW_CACHE_BUDGET_BYTES = 192 * 1024 * 1024
_PREVIEW_CACHE_LOCK = threading.RLock()
_PREVIEW_CACHE: "OrderedDict[str, tuple[tuple[bytes, ...], int]]" = OrderedDict()
_PREVIEW_CACHE_BYTES = 0
_PREVIEW_FLIGHT_LOCKS = tuple(threading.Lock() for _ in range(128))


def _preview_flight_lock(key: str) -> threading.Lock:
    try:
        bucket = int(key[:8], 16) % len(_PREVIEW_FLIGHT_LOCKS)
    except ValueError:
        bucket = hash(key) % len(_PREVIEW_FLIGHT_LOCKS)
    return _PREVIEW_FLIGHT_LOCKS[bucket]


def _preview_cache_get(key: str) -> tuple[bytes, ...] | None:
    with _PREVIEW_CACHE_LOCK:
        item = _PREVIEW_CACHE.get(key)
        if item is None:
            return None
        _PREVIEW_CACHE.move_to_end(key)
        return item[0]


def _preview_cache_put(key: str, frames: tuple[bytes, ...]) -> bool:
    global _PREVIEW_CACHE_BYTES
    if not frames:
        return False
    size = sum(len(frame) for frame in frames)
    if size <= 0 or size > _PREVIEW_CACHE_BUDGET_BYTES:
        return False
    with _PREVIEW_CACHE_LOCK:
        previous = _PREVIEW_CACHE.pop(key, None)
        if previous is not None:
            _PREVIEW_CACHE_BYTES -= previous[1]
        _PREVIEW_CACHE[key] = (frames, size)
        _PREVIEW_CACHE_BYTES += size
        while _PREVIEW_CACHE and _PREVIEW_CACHE_BYTES > _PREVIEW_CACHE_BUDGET_BYTES:
            _old_key, (_old_frames, old_size) = _PREVIEW_CACHE.popitem(last=False)
            _PREVIEW_CACHE_BYTES -= old_size
    return True


def _preview_cache_stats() -> dict[str, int]:
    with _PREVIEW_CACHE_LOCK:
        return {"entries": len(_PREVIEW_CACHE), "bytes": int(_PREVIEW_CACHE_BYTES)}


def _preview_cache_clear() -> None:
    global _PREVIEW_CACHE_BYTES
    with _PREVIEW_CACHE_LOCK:
        _PREVIEW_CACHE.clear()
        _PREVIEW_CACHE_BYTES = 0


def _source_signature(path_text: str) -> tuple[str, int, int]:
    path = Path(path_text)
    try:
        stat = path.stat()
        return (str(path.resolve()), int(stat.st_size), int(stat.st_mtime_ns))
    except OSError:
        return (str(path), -1, -1)


def _project_preview_fingerprint(
    project: Project,
    source_overrides: Mapping[str, str],
    *,
    width: int,
    height: int,
    fps_numerator: int,
    fps_denominator: int,
) -> str:
    # Project.to_dict() excludes ephemeral preview fields by design, which is
    # exactly what a reusable transition-preview identity needs. Source file
    # size/mtime signatures make replacing a rush at the same path invalidate
    # the cache automatically.
    media_signatures = []
    for media_id, media in sorted(project.media.items()):
        source = str(source_overrides.get(media_id, media.source_path))
        media_signatures.append((media_id, _source_signature(source)))
    payload = {
        "project": project.to_dict(include_sequences=False),
        "media_signatures": media_signatures,
        "preview": [int(width), int(height), int(fps_numerator), int(fps_denominator)],
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _read_exact(stream, count: int) -> bytes:
    chunks = bytearray()
    while len(chunks) < count:
        value = stream.read(count - len(chunks))
        if not value:
            break
        chunks.extend(value)
    return bytes(chunks)


def _limit_side_decoder_threads(command: list[str], threads: int = 1) -> list[str]:
    """Keep tiny preview-proxy side decoders from oversubscribing the CPU.

    The main playback graph may legitimately use hardware decoding and several
    worker threads. Transition A/B carriers are normally 480x270 proxies;
    letting two extra FFmpeg processes each auto-spawn a full decoder pool was
    enough to starve the Qt presenter on real Windows tests.
    """
    value = max(1, int(threads))
    result = list(command)
    for index, token in enumerate(result[:-1]):
        if token == "-threads":
            result[index + 1] = str(value)
    return result




class _PrecomputedFrameStore:
    """Bounded store for a complete live-transition preview.

    Normal Cuvio previews are 480x270 at <=30 fps, so the common 0.4-1.5 s
    transition stays comfortably in RAM. Very long user durations spill to an
    anonymous temporary file instead of consuming hundreds of MiB. Either way
    playback is random-access and performs no effect calculation on the audio
    clock.
    """

    MEMORY_BUDGET_BYTES = 96 * 1024 * 1024

    def __init__(self, frame_bytes: int, frame_count: int) -> None:
        self.frame_bytes = max(1, int(frame_bytes))
        self.frame_count = max(1, int(frame_count))
        self.total_bytes = self.frame_bytes * self.frame_count
        self._memory: list[bytes] | None = (
            [] if self.total_bytes <= self.MEMORY_BUDGET_BYTES else None
        )
        self._file = (
            None if self._memory is not None else tempfile.TemporaryFile(prefix="cuvio-transition-preview-")
        )
        self._written = 0

    @property
    def mode(self) -> str:
        return "memory" if self._memory is not None else "tempfile"

    def append(self, frame: bytes) -> None:
        if len(frame) != self.frame_bytes:
            raise RuntimeError(
                "Le moteur natif a produit une frame RGBA de taille invalide "
                f"({len(frame)}/{self.frame_bytes} octets)."
            )
        if self._written >= self.frame_count:
            raise RuntimeError("Le pré-calcul de transition a dépassé le nombre de frames prévu.")
        if self._memory is not None:
            self._memory.append(frame)
        else:
            assert self._file is not None
            self._file.write(frame)
        self._written += 1

    def validate_complete(self) -> None:
        if self._written != self.frame_count:
            raise RuntimeError(
                f"Pré-calcul incomplet ({self._written}/{self.frame_count} frames)."
            )
        if self._file is not None:
            self._file.flush()

    def get(self, index: int) -> bytes:
        index = max(0, min(int(index), self.frame_count - 1))
        if index >= self._written:
            raise RuntimeError("Frame de transition demandée avant la fin du pré-calcul.")
        if self._memory is not None:
            return self._memory[index]
        assert self._file is not None
        self._file.seek(index * self.frame_bytes)
        frame = self._file.read(self.frame_bytes)
        if len(frame) != self.frame_bytes:
            raise RuntimeError("Lecture incomplète du cache de prévisualisation de transition.")
        return frame

    def memory_snapshot(self) -> tuple[bytes, ...] | None:
        if self._memory is None or self._written != self.frame_count:
            return None
        return tuple(self._memory)

    def close(self) -> None:
        if self._memory is not None:
            self._memory.clear()
        if self._file is not None:
            try:
                self._file.close()
            except OSError:
                pass
        self._memory = None
        self._file = None
        self._written = 0

@dataclass(slots=True)
class _RawSide:
    process: subprocess.Popen[bytes]
    prepared: Any
    frame_bytes: int
    label: str = "side"
    def read(self) -> bytes:
        assert self.process.stdout is not None
        frame = _read_exact(self.process.stdout, self.frame_bytes)
        if len(frame) == self.frame_bytes:
            return frame
        details = ""
        if self.process.stderr is not None and self.process.poll() is not None:
            try:
                details = self.process.stderr.read().decode("utf-8", "replace")[-1200:]
            except OSError:
                details = ""
        return_code = self.process.poll()
        raise RuntimeError(
            f"Le décodeur latéral V2 ({self.label}) n'a pas produit une image RGBA complète "
            f"({len(frame)}/{self.frame_bytes} octets, code={return_code})."
            + (f" {details}" if details else "")
        )

    def close(self, registry: Any) -> None:
        process = self.process
        try:
            # Break a potential FFmpeg raw-video writer block before waiting.
            # This matters when pause/seek closes a side decoder while future
            # frames are still queued in the OS pipe.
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
        except (OSError, subprocess.SubprocessError):
            pass
        finally:
            try:
                registry.discard(process)
            except Exception:
                pass
            if process.stderr is not None:
                try:
                    process.stderr.close()
                except OSError:
                    pass
            try:
                self.prepared.filter_script_path.unlink(missing_ok=True)
            except OSError:
                pass


class NativeTransitionStream:
    """One transition whose complete preview is prepared ahead of playback.

    The old V32/V32.1 path decoded A/B and rendered the creative graph inside
    the clocked video loop. Any 40-100 ms creative frame emptied the monitor
    queue while audio kept advancing, so the last displayed picture visibly
    froze/repeated and then jumped forward. V32.2 consumes the whole A/B window
    once, renders every transition frame before it is due, closes the side
    decoders, then serves O(1) frame lookups during playback.
    """

    def __init__(
        self,
        service: Any,
        project: Project,
        transition: TimelineTransition,
        registry: Any,
        stop_event: threading.Event,
        source_overrides: Mapping[str, str] | None,
        *,
        hardware_decode: bool,
        cache_namespace: str | None = None,
    ) -> None:
        self.service = service
        self.project = project
        self.transition = transition
        self.registry = registry
        self.stop_event = stop_event
        self.source_overrides = dict(source_overrides or {})
        self.hardware_decode = bool(hardware_decode)
        self.settings = service.preview_settings(project)
        self.package = transition_package(transition.kind)
        if self.package is None:
            raise RuntimeError("Le paquet de transition V2 est introuvable.")
        window = transition_render_window_us(project, transition)
        if window is None:
            raise RuntimeError("La fenêtre temporelle de la transition V2 est invalide.")
        self.window_start_us, self.window_end_us = map(int, window)
        self.frame_count = canonical_transition_frame_count(
            transition.duration_us,
            self.settings.fps_numerator,
            self.settings.fps_denominator,
        )
        self.frame_bytes = self.settings.width * self.settings.height * 4
        self.program = self.package.compile(
            self.settings.width,
            self.settings.height,
            parameters=transition.recipe_parameters,
            random_seed=transition.random_seed,
        )
        self.assets = self.package.load_assets()
        self.side_a: _RawSide | None = None
        self.side_b: _RawSide | None = None
        self.upper_overlay: _RawSide | None = None
        self._frames: _PrecomputedFrameStore | None = None
        self._cached_frames: tuple[bytes, ...] | None = None
        self._prepare_lock = threading.Lock()
        namespace = cache_namespace or _project_preview_fingerprint(
            project, self.source_overrides,
            width=self.settings.width, height=self.settings.height,
            fps_numerator=self.settings.fps_numerator,
            fps_denominator=self.settings.fps_denominator,
        )
        try:
            package_stat = self.package.source_path.stat()
            package_sig = [str(self.package.source_path.resolve()), int(package_stat.st_size), int(package_stat.st_mtime_ns)]
        except OSError:
            package_sig = [str(self.package.source_path), -1, -1]
        transition_payload = {
            "namespace": namespace,
            "transition": transition.to_dict(),
            "package": package_sig,
            "window": [self.window_start_us, self.window_end_us],
            "frames": self.frame_count,
        }
        self._preview_cache_key = hashlib.sha256(
            json.dumps(transition_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        self.rendered_frames = 0
        self.decoder_reopens = 0
        self.decoder_retries = 0
        self.precompute_elapsed_ms = 0.0
        self.source_a_duplicates = 0
        self.source_b_duplicates = 0
        self.rendered_duplicates = 0

    @property
    def is_precomputed(self) -> bool:
        return self._frames is not None or self._cached_frames is not None

    def _spawn_carrier_decoder(self, label: str) -> _RawSide | None:
        """Spawn exactly one RGBA carrier decoder.

        V32.1 kept A and B FFmpeg processes alive together while the creative
        graph rendered between reads. On Windows that made two raw-video pipes,
        the audio decoder and the monitor decoder compete at the cut; some
        short-lived side pipes ended before a complete RGBA frame arrived.
        V32.2 decodes carriers *sequentially*: A is fully consumed and closed,
        then B, then an optional upper layer. No two side decoders coexist.
        """
        if label in {"a", "b"}:
            side_project = _side_project(self.project, self.transition, label)
            prepared = self.service.build_video_command(
                side_project,
                0,
                hardware_decode=False,
                end_us=int(self.transition.duration_us),
                source_overrides=self.source_overrides,
                cancel_event=self.stop_event,
                pixel_format="rgba",
                prepare_package_bridges=False,
            )
        elif label == "upper":
            upper_project = _upper_track_project(
                self.project,
                self.transition,
                self.window_start_us,
                self.window_end_us,
            )
            if upper_project is None:
                return None
            prepared = self.service.build_video_command(
                upper_project,
                self.window_start_us,
                hardware_decode=False,
                end_us=self.window_end_us,
                source_overrides=self.source_overrides,
                cancel_event=self.stop_event,
                pixel_format="rgba",
                prepare_package_bridges=False,
                transparent_base=True,
            )
        else:
            raise ValueError(f"Carrier V2 inconnu : {label}")

        command = _limit_side_decoder_threads(list(prepared.command), 1)
        try:
            output_index = command.index("pipe:1")
        except ValueError:
            output_index = len(command)
        command[output_index:output_index] = ["-frames:v", str(self.frame_count)]
        process = self.registry.spawn(command)
        side = _RawSide(process, prepared, prepared.frame_size, label)
        diagnostic_log(
            "native_transition_carrier_decoder_opened",
            transition_id=self.transition.id,
            kind=self.transition.kind,
            carrier=label,
            backend=self.service.transition_runtime.backend_name,
            output=[self.settings.width, self.settings.height],
            fps=[self.settings.fps_numerator, self.settings.fps_denominator],
            frame_count=self.frame_count,
            software_decode=True,
            decoder_threads=1,
        )
        return side

    def _decode_carrier(self, label: str) -> tuple[_PrecomputedFrameStore | None, int]:
        """Decode one complete carrier, retrying once without duplicating data."""
        last_error: Exception | None = None
        for attempt in range(2):
            side: _RawSide | None = None
            store: _PrecomputedFrameStore | None = None
            previous_crc: int | None = None
            duplicates = 0
            try:
                if self.stop_event.is_set():
                    raise InterruptedError("Lecture native V2 annulée.")
                side = self._spawn_carrier_decoder(label)
                if side is None:
                    return None, 0
                if side.frame_bytes != self.frame_bytes:
                    raise RuntimeError(
                        f"Le carrier {label} utilise une taille RGBA inattendue "
                        f"({side.frame_bytes}/{self.frame_bytes} octets)."
                    )
                store = _PrecomputedFrameStore(self.frame_bytes, self.frame_count)
                for _index in range(self.frame_count):
                    if self.stop_event.is_set():
                        raise InterruptedError("Lecture native V2 annulée.")
                    frame = side.read()
                    crc = zlib.crc32(frame)
                    duplicates += int(previous_crc == crc) if previous_crc is not None else 0
                    previous_crc = crc
                    store.append(frame)
                store.validate_complete()
                return store, duplicates
            except InterruptedError:
                if store is not None:
                    store.close()
                raise
            except RuntimeError as exc:
                if store is not None:
                    store.close()
                last_error = exc
                # An incomplete raw frame is never patched by holding/reusing
                # the previous image. Reopen that one carrier once from source.
                retryable = (
                    "image RGBA complète" in str(exc)
                    or "Pré-calcul incomplet" in str(exc)
                )
                if not retryable or attempt >= 1:
                    raise
                self.decoder_retries += 1
                self.decoder_reopens += 1
                diagnostic_log(
                    "native_transition_decoder_retry",
                    level="WARNING",
                    transition_id=self.transition.id,
                    kind=self.transition.kind,
                    carrier=label,
                    attempt=attempt + 1,
                    phase="carrier_decode",
                    error=str(exc)[-2000:],
                )
            finally:
                if side is not None:
                    side.close(self.registry)
        if last_error is not None:
            raise last_error
        raise RuntimeError(f"Décodage du carrier {label} impossible.")

    def _open_decoders(self) -> None:
        """Compatibility helper retained for diagnostics/older internal tests.

        New V32.2 playback uses _decode_carrier() and never keeps these three
        decoders alive together.
        """
        if self.side_a is not None or self.side_b is not None:
            return
        try:
            self.side_a = self._spawn_carrier_decoder("a")
            self.side_b = self._spawn_carrier_decoder("b")
            self.upper_overlay = self._spawn_carrier_decoder("upper")
        except Exception:
            self._close_decoders()
            raise

    def _close_decoders(self) -> None:
        for side in (self.side_a, self.side_b, self.upper_overlay):
            if side is not None:
                side.close(self.registry)
        self.side_a = None
        self.side_b = None
        self.upper_overlay = None

    def _prepare_once(self) -> _PrecomputedFrameStore:
        if self.stop_event.is_set():
            raise InterruptedError("Lecture native V2 annulée.")

        # Decode finite carriers first, one FFmpeg process at a time. Creative
        # rendering can then take as long as necessary without starving or
        # truncating an A/B pipe.
        carrier_a: _PrecomputedFrameStore | None = None
        carrier_b: _PrecomputedFrameStore | None = None
        carrier_upper: _PrecomputedFrameStore | None = None
        output: _PrecomputedFrameStore | None = None
        started = time.monotonic()
        try:
            carrier_a, duplicate_a = self._decode_carrier("a")
            carrier_b, duplicate_b = self._decode_carrier("b")
            carrier_upper, _duplicate_upper = self._decode_carrier("upper")
            if carrier_a is None or carrier_b is None:
                raise RuntimeError("Les deux carriers A/B sont requis pour une transition V2.")

            output = _PrecomputedFrameStore(self.frame_bytes, self.frame_count)
            previous_out: int | None = None
            duplicate_out = 0
            for frame_index in range(self.frame_count):
                if self.stop_event.is_set():
                    raise InterruptedError("Lecture native V2 annulée.")
                frame_a = carrier_a.get(frame_index)
                frame_b = carrier_b.get(frame_index)
                rendered = self.service.transition_runtime.render_frame(
                    self.program,
                    frame_a,
                    frame_b,
                    frame_index=frame_index,
                    frame_count=self.frame_count,
                    source_a_identity=f"native-precompute:{self.transition.id}:a:{frame_index}",
                    source_b_identity=f"native-precompute:{self.transition.id}:b:{frame_index}",
                    assets=self.assets,
                    use_cache=False,
                )
                if carrier_upper is not None:
                    rendered = self.service.transition_runtime.alpha_over(
                        rendered,
                        carrier_upper.get(frame_index),
                        self.settings.width,
                        self.settings.height,
                    )
                crc_out = zlib.crc32(rendered)
                duplicate_out += int(previous_out == crc_out) if previous_out is not None else 0
                previous_out = crc_out
                output.append(rendered)

            output.validate_complete()
            self.precompute_elapsed_ms = (time.monotonic() - started) * 1_000
            self.source_a_duplicates = duplicate_a
            self.source_b_duplicates = duplicate_b
            self.rendered_duplicates = duplicate_out
            diagnostic_log(
                "native_transition_precomputed",
                transition_id=self.transition.id,
                kind=self.transition.kind,
                frame_count=self.frame_count,
                output=[self.settings.width, self.settings.height],
                elapsed_ms=self.precompute_elapsed_ms,
                average_ms_per_frame=self.precompute_elapsed_ms / max(1, self.frame_count),
                storage=output.mode,
                storage_bytes=output.total_bytes,
                source_a_consecutive_duplicates=duplicate_a,
                source_b_consecutive_duplicates=duplicate_b,
                rendered_consecutive_duplicates=duplicate_out,
                carrier_decode_mode="sequential_software",
                simultaneous_side_decoders=0,
                live_effect_work_after_prime=False,
            )
            result = output
            output = None
            return result
        finally:
            for carrier in (carrier_a, carrier_b, carrier_upper, output):
                if carrier is not None:
                    carrier.close()
            self._close_decoders()

    def precompute_all(self) -> None:
        if self.is_precomputed:
            return
        cached = _preview_cache_get(self._preview_cache_key)
        if cached is not None:
            self._cached_frames = cached
            return
        with self._prepare_lock:
            if self.is_precomputed:
                return
            with _preview_flight_lock(self._preview_cache_key):
                cached = _preview_cache_get(self._preview_cache_key)
                if cached is not None:
                    self._cached_frames = cached
                    return
                store = self._prepare_once()
                snapshot = store.memory_snapshot()
                if snapshot is not None and _preview_cache_put(self._preview_cache_key, snapshot):
                    self._cached_frames = snapshot
                    store.close()
                else:
                    self._frames = store

    def render_at(self, position_us: int) -> bytes:
        if self.stop_event.is_set():
            raise InterruptedError("Lecture native V2 annulée.")
        target_index = canonical_transition_frame_index(
            max(0, int(position_us) - self.window_start_us),
            self.transition.duration_us,
            self.settings.fps_numerator,
            self.settings.fps_denominator,
        )
        self.precompute_all()
        self.rendered_frames += 1
        if self._cached_frames is not None:
            return self._cached_frames[target_index]
        assert self._frames is not None
        return self._frames.get(target_index)

    def close(self) -> None:
        self._close_decoders()
        if self._frames is not None:
            self._frames.close()
            self._frames = None
        self._cached_frames = None


def _upper_track_project(
    project: Project, transition: TimelineTransition, start_us: int, end_us: int,
) -> Project | None:
    """Return only visible video layers above the transition track.

    The stream is rendered over a transparent canvas and alpha-composited after
    the native transition. This removes the old live-preview hard-cut fallback
    whenever a title, PNG or video layer sits above a transition.
    """
    outgoing = clip_by_id(project, transition.outgoing_clip_id)
    if outgoing is None:
        return None
    base_number = project.timeline.video_track_number(outgoing.track) or 0
    value = deepcopy(project)
    kept = []
    for clip in value.timeline.clips:
        number = value.timeline.video_track_number(clip.track)
        if number is None or number <= base_number:
            continue
        if not value.timeline.is_video_enabled(clip.track):
            continue
        media = value.media.get(clip.media_id)
        if media is None or not media.has_video:
            continue
        if clip.timeline_end_us <= int(start_us) or clip.timeline_start_us >= int(end_us):
            continue
        kept.append(clip)
    if not kept:
        return None
    value.timeline.clips = kept
    ids = {clip.id for clip in kept}
    value.timeline.transitions = [
        item for item in value.timeline.transitions
        if item.outgoing_clip_id in ids and item.incoming_clip_id in ids
    ]
    used_media = {clip.media_id for clip in kept}
    value.media = {key: media for key, media in value.media.items() if key in used_media}
    return value


@dataclass(frozen=True, slots=True)
class _IndexedTransition:
    start_us: int
    end_us: int
    track_number: int
    transition: TimelineTransition


class NativeTransitionPlayback:
    """Ahead-of-clock package-transition playback for the monitor.

    Each active/upcoming transition is precomputed once and then read by index.
    No side decoder and no creative graph is allowed to stall the monotonic
    presentation loop. A broken package is isolated and only that cut falls
    back to the already-decoded hard cut.
    """

    def __init__(
        self,
        service: Any,
        project: Project,
        registry: Any,
        stop_event: threading.Event,
        source_overrides: Mapping[str, str] | None = None,
        *,
        hardware_decode: bool = False,
    ) -> None:
        self.service = service
        self.project = project
        self.registry = registry
        self.stop_event = stop_event
        self.source_overrides = dict(source_overrides or {})
        self.hardware_decode = bool(hardware_decode)
        self._streams: dict[str, NativeTransitionStream] = {}
        self._failed_ids: set[str] = set()
        self.rendered_frames = 0
        self.fallback_frames = 0
        self.precomputed_transitions = 0
        settings = service.preview_settings(project)
        self._cache_namespace = _project_preview_fingerprint(
            project, self.source_overrides,
            width=settings.width, height=settings.height,
            fps_numerator=settings.fps_numerator, fps_denominator=settings.fps_denominator,
        )
        indexed: list[_IndexedTransition] = []
        for transition in project.timeline.transitions:
            if transition_package(transition.kind) is None:
                continue
            window = transition_render_window_us(project, transition)
            if window is None:
                continue
            outgoing = clip_by_id(project, transition.outgoing_clip_id)
            if outgoing is None or not project.timeline.is_video_enabled(outgoing.track):
                continue
            track_number = project.timeline.video_track_number(outgoing.track) or 0
            indexed.append(_IndexedTransition(int(window[0]), int(window[1]), int(track_number), transition))
        indexed.sort(key=lambda item: (item.start_us, item.track_number))
        self._transition_index = tuple(indexed)
        self._transition_starts = tuple(item.start_us for item in indexed)
        self._max_transition_span_us = max((item.end_us - item.start_us for item in indexed), default=0)
        self.transitions = tuple(item.transition for item in indexed)

    @property
    def enabled(self) -> bool:
        return bool(self.transitions)

    def _transition_at(self, position_us: int) -> TimelineTransition | None:
        if not self._transition_index:
            return None
        position = int(position_us)
        right = bisect_right(self._transition_starts, position)
        lower = position - self._max_transition_span_us
        left = bisect_left(self._transition_starts, lower, 0, right)
        candidates = [
            item for item in self._transition_index[left:right]
            if item.transition.id not in self._failed_ids
            and item.start_us <= position < item.end_us
        ]
        if not candidates:
            return None
        return max(candidates, key=lambda item: item.track_number).transition

    def _stream_for(self, transition: TimelineTransition) -> NativeTransitionStream:
        stream = self._streams.get(transition.id)
        if stream is None:
            stream = NativeTransitionStream(
                self.service,
                self.project,
                transition,
                self.registry,
                self.stop_event,
                self.source_overrides,
                hardware_decode=self.hardware_decode,
                cache_namespace=self._cache_namespace,
            )
            self._streams[transition.id] = stream
        return stream

    def _fail_transition(self, transition: TimelineTransition, exc: Exception, *, phase: str) -> None:
        self._failed_ids.add(transition.id)
        stream = self._streams.pop(transition.id, None)
        if stream is not None:
            stream.close()
        diagnostic_log(
            "native_transition_fallback",
            level="ERROR",
            transition_id=transition.id,
            kind=transition.kind,
            error_type=type(exc).__name__,
            error=str(exc)[-4000:],
            fallback="hard_cut",
            mode="precomputed_raw_frames",
            phase=phase,
        )

    def _retire_before(self, position_us: int) -> None:
        # A LiveVideoWorker is monotonic. Once a transition ended its precomputed
        # frames can be released; a backwards seek creates a fresh session.
        ended: list[str] = []
        for transition_id, stream in self._streams.items():
            if stream.window_end_us <= int(position_us):
                ended.append(transition_id)
        for transition_id in ended:
            stream = self._streams.pop(transition_id, None)
            if stream is not None:
                stream.close()

    def prime_near(
        self,
        position_us: int,
        *,
        horizon_us: int = 2_000_000,
        max_count: int = 1,
    ) -> int:
        """Precompute upcoming effects while the video worker is ahead."""
        if self.stop_event.is_set() or not self._transition_index:
            return 0
        self._retire_before(position_us)
        position = max(0, int(position_us))
        limit = position + max(0, int(horizon_us))
        left = bisect_left(self._transition_starts, position - self._max_transition_span_us)
        right = bisect_right(self._transition_starts, limit)
        candidates: list[tuple[int, int, TimelineTransition]] = []
        for item in self._transition_index[left:right]:
            transition = item.transition
            if transition.id in self._failed_ids or item.end_us <= position:
                continue
            stream = self._streams.get(transition.id)
            if stream is not None and stream.is_precomputed:
                continue
            # Heavy transitions get a modest two-second priority bonus, but an
            # earlier nearby transition still wins. This starts expensive Film
            # Burn/Shake/zoom work sooner without starving chronological cuts.
            priority = item.start_us - (2_000_000 if transition.kind in HEAVY_KINDS else 0)
            candidates.append((priority, item.start_us, transition))
        candidates.sort(key=lambda value: (value[0], value[1]))
        prepared = 0
        for _priority, _start, transition in candidates[: max(1, int(max_count))]:
            try:
                stream = self._stream_for(transition)
                was_ready = stream.is_precomputed
                stream.precompute_all()
                if not was_ready:
                    self.precomputed_transitions += 1
                prepared += 1
            except InterruptedError:
                raise
            except Exception as exc:
                self.fallback_frames += 1
                self._fail_transition(transition, exc, phase="prime")
        return prepared

    def render_or_fallback(self, position_us: int, hard_cut_frame: bytes) -> bytes:
        self._retire_before(position_us)
        transition = self._transition_at(position_us)
        if transition is None:
            return hard_cut_frame
        try:
            stream = self._stream_for(transition)
            # Normally prime_near() has already done this seconds ahead. Keeping
            # the call here makes direct frame stepping and unusual seeks safe.
            stream.precompute_all()
            rendered = stream.render_at(position_us)
            self.rendered_frames += 1
            return rendered
        except InterruptedError:
            raise
        except Exception as exc:
            self.fallback_frames += 1
            self._fail_transition(transition, exc, phase="render")
            return hard_cut_frame

    def close(self) -> None:
        for stream in tuple(self._streams.values()):
            stream.close()
        self._streams.clear()
        if self.transitions:
            diagnostic_log(
                "native_raw_frames",
                backend=self.service.transition_runtime.backend_name,
                transition_count=len(self.transitions),
                precomputed_transitions=self.precomputed_transitions,
                rendered_frames=self.rendered_frames,
                fallback_frames=self.fallback_frames,
                disk_transition_bridges=False,
                clocked_transition_rendering=False,
            )

