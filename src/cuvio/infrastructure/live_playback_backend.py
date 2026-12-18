from __future__ import annotations

import math
import os
import subprocess
import tempfile
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QIODevice, QObject, QRunnable, QThreadPool, QTimer, Signal, Qt
from PySide6.QtMultimedia import QAudio, QAudioFormat, QAudioSink, QMediaDevices

from cuvio.services.audio_levels import AUDIO_LEVELS, pcm_levels

from cuvio.core.audio_output_policy import audio_output_candidate_specs
from cuvio.core.models import MediaAsset, Project
from cuvio.engines.offline_media import offline_media_ids, strip_offline_clips
from cuvio.core.timeline_index import TimelineIndex
from cuvio.core.frame_memory import FrameMemory, render_signature
from cuvio.core.timecode import floor_to_frame, frame_index_at, frame_start_us
from cuvio.core.transition_contract import canonical_transition_frame_time_us
from cuvio.core.frame_pacer import SequentialFramePacer
from cuvio.infrastructure.ffmpeg_tools import HIDDEN_PROCESS_FLAGS, spawn_ffmpeg_process
from cuvio.infrastructure.stream_diagnostics import StderrTail
from cuvio.infrastructure.windows_timer import TimerResolution
from cuvio.engines.native_transition_playback import NativeTransitionPlayback
from cuvio.services.live_preview_service import LivePreviewService
from cuvio.services.preview_proxy_service import PreviewProxyService
from cuvio.services.cache_manager import leased_sources
from cuvio.services.diagnostic_service import diagnostic_log


def _spawn_ffmpeg_process(
    command: list[str],
    *,
    extra_creation_flags: int = 0,
) -> subprocess.Popen[bytes]:
    """Backward-compatible wrapper around the shared FFmpeg process gate."""
    return spawn_ffmpeg_process(
        command,
        extra_creation_flags=extra_creation_flags,
    )



# V0.15.3 : un seul appel à la fois au périphérique audio de Windows.
_AUDIO_DEVICE_LOCK = threading.RLock()

class PCMBufferDevice(QIODevice):
    """Thread-safe pull device consumed directly by QAudioSink."""

    def __init__(self, capacity_bytes: int, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._capacity = max(16_384, int(capacity_bytes))
        self._chunks: deque[bytes] = deque()
        self._head_offset = 0
        self._buffered = 0
        self._condition = threading.Condition()
        self._aborted = False
        self.open(QIODevice.OpenModeFlag.ReadOnly)

    @property
    def buffered_bytes(self) -> int:
        with self._condition:
            return self._buffered

    def enqueue(self, data: bytes, stop_event: threading.Event) -> bool:
        offset = 0
        while offset < len(data):
            with self._condition:
                while (
                    self._buffered >= self._capacity
                    and not self._aborted
                    and not stop_event.is_set()
                ):
                    self._condition.wait(timeout=0.05)
                if self._aborted or stop_event.is_set():
                    return False
                available = self._capacity - self._buffered
                chunk = data[offset : offset + available]
                self._chunks.append(chunk)
                self._buffered += len(chunk)
                offset += len(chunk)
            self.readyRead.emit()
        return True

    def readData(self, maxlen: int) -> bytes:
        with self._condition:
            if not self._buffered:
                return b""
            size = min(max(0, int(maxlen)), self._buffered)
            remaining = size
            parts = []
            while remaining:
                head = self._chunks[0]
                count = min(remaining, len(head) - self._head_offset)
                parts.append(head[self._head_offset:self._head_offset + count])
                self._head_offset += count
                remaining -= count
                if self._head_offset == len(head):
                    self._chunks.popleft()
                    self._head_offset = 0
            result = b"".join(parts)
            self._buffered -= size
            self._condition.notify_all()
            return result

    def writeData(self, _data: bytes) -> int:
        return -1

    def bytesAvailable(self) -> int:
        with self._condition:
            buffered = self._buffered
        return buffered + super().bytesAvailable()

    def abort(self) -> None:
        with self._condition:
            self._aborted = True
            self._chunks.clear()
            self._head_offset = 0
            self._buffered = 0
            self._condition.notify_all()


class SilenceDevice(QIODevice):
    """Silence sans fin, lue par la sortie « éveillée » (V0.13.9).

    V0.17.3 : sert aussi à écouter les sons de l'onglet Sons. Le son est
    glissé dans ce flux déjà ouvert : plus de ``QAudioSink.start()`` à chaque
    écoute (0,4 à 0,8 s de gel chez Clément à chaque son)."""

    previewFinished = Signal(int)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._zeros = bytes(1 << 16)
        self._lock = threading.Lock()
        self._preview = b""
        self._preview_pos = 0
        self._preview_token = 0
        self.open(QIODevice.OpenModeFlag.ReadOnly)

    def inject(self, data: bytes) -> int:
        """Joue ``data`` (déjà au format de la sortie) à la place du silence."""

        with self._lock:
            self._preview_token += 1
            self._preview = bytes(data or b"")
            self._preview_pos = 0
            return self._preview_token

    def clear(self) -> None:
        with self._lock:
            self._preview_token += 1
            self._preview = b""
            self._preview_pos = 0

    @property
    def preview_active(self) -> bool:
        with self._lock:
            return self._preview_pos < len(self._preview)

    def readData(self, maxlen: int) -> bytes:
        size = max(0, min(int(maxlen), len(self._zeros)))
        finished = 0
        with self._lock:
            if self._preview_pos < len(self._preview):
                chunk = self._preview[self._preview_pos:self._preview_pos + size]
                self._preview_pos += len(chunk)
                if self._preview_pos >= len(self._preview):
                    finished = self._preview_token
                    self._preview = b""
                    self._preview_pos = 0
                if len(chunk) < size:
                    chunk += self._zeros[:size - len(chunk)]
            else:
                chunk = self._zeros[:size]
        if finished:
            self.previewFinished.emit(finished)
        return chunk

    def writeData(self, _data: bytes) -> int:
        return -1

    def bytesAvailable(self) -> int:
        return len(self._zeros) + super().bytesAvailable()

    def isSequential(self) -> bool:
        return True


# V0.13.9 : après ~7 s sans son, Windows endort la carte son ; la Lecture
# suivante attendait 0,75 à 0,95 s le réveil (« audio_start_ms » des
# diagnostics), contre 15 à 100 ms quand on relance vite. Un flux de silence
# garde la sortie éveillée tant que Cuvio est ouvert.
AUDIO_KEEPALIVE_DELAY_MS = 1_500


class SharedAudioClock:
    """Smooth monotonic presentation clock gently steered by the audio device.

    The old V32.x presenter queried ``QAudioSink.processedUSecs()`` from the
    GUI thread every few milliseconds. On Windows that value advances in large
    chunks (the real diagnostics show steps close to 200 ms) and the query can
    itself stall the event loop. ``VideoFrameBuffer.take_due`` then discarded
    every frame made obsolete by that jump. The transition renderer had already
    produced unique frames, but the monitor only painted 14-23 fps on a 30 fps
    sequence.

    ``QAudioSink.processedUSecs`` is sampled at low frequency by the UI timer,
    never by the frame callback.  Each sample may correct at most 20 ms, which
    follows the real audio device over time without exposing the presenter to
    the 150-200 ms steps observed on Windows.  The reported time never moves
    backwards.
    """

    # V0.11.0 : une correction n'est plus appliquée d'un coup (l'horloge
    # s'arrêtait ou sautait jusqu'à 20 ms : image due en retard, ou deux
    # images dues d'un coup) mais étalée sur la durée entre deux mesures.
    # La vitesse de l'horloge varie alors d'au plus 12,5 %.
    SLEW_SECONDS = 0.160

    def __init__(self) -> None:
        self.started = threading.Event()
        self._lock = threading.Lock()
        self._position_us = 0
        self._last_audio_us = 0
        self._anchor_position_us = 0
        self._anchor_monotonic: float | None = None
        self._slew_us = 0
        self.audio_updates = 0
        self.max_audio_step_us = 0
        self.max_audio_drift_us = 0

    @property
    def position_us(self) -> int:
        return self.presentation_sample()

    @property
    def last_audio_us(self) -> int:
        with self._lock:
            return self._last_audio_us

    def start(
        self,
        audio_position_us: int = 0,
        *,
        monotonic: float | None = None,
    ) -> int:
        now = time.monotonic() if monotonic is None else float(monotonic)
        initial = max(0, int(audio_position_us))
        with self._lock:
            self._position_us = initial
            self._last_audio_us = initial
            self._anchor_position_us = initial
            self._anchor_monotonic = now
            self._slew_us = 0
            self.audio_updates = 0
            self.max_audio_step_us = 0
            self.max_audio_drift_us = 0
        self.started.set()
        return initial

    def presentation_sample(self, *, monotonic: float | None = None) -> int:
        now = time.monotonic() if monotonic is None else float(monotonic)
        with self._lock:
            if self._anchor_monotonic is None:
                self._anchor_monotonic = now
                self._anchor_position_us = self._position_us
                return self._position_us
            elapsed = max(0.0, now - self._anchor_monotonic)
            slew = 0
            if self._slew_us:
                slew = round(self._slew_us * min(1.0, elapsed / self.SLEW_SECONDS))
            position = self._anchor_position_us + round(elapsed * 1_000_000) + slew
            if position > self._position_us:
                self._position_us = position
            return self._position_us

    def sample(
        self,
        audio_position_us: int,
        *,
        monotonic: float | None = None,
    ) -> int:
        """Observe audio and apply a bounded, monotonic clock correction."""
        now = time.monotonic() if monotonic is None else float(monotonic)
        position = self.presentation_sample(monotonic=now)
        confirmed = max(0, int(audio_position_us))
        with self._lock:
            if confirmed != self._last_audio_us:
                step_us = abs(confirmed - self._last_audio_us)
                self.audio_updates += 1
                self.max_audio_step_us = max(self.max_audio_step_us, step_us)
                self._last_audio_us = confirmed
            self.max_audio_drift_us = max(
                self.max_audio_drift_us,
                abs(position - confirmed),
            )
            drift_us = confirmed - position
            if confirmed > 0 and abs(drift_us) > 2_000:
                correction_us = max(-20_000, min(20_000, round(drift_us * 0.25)))
                # Étalée sur SLEW_SECONDS : jamais d'arrêt ni de saut.
                self._anchor_position_us = position
                self._anchor_monotonic = now
                self._slew_us = correction_us
        return self.presentation_sample(monotonic=now)

    def rebase(
        self,
        position_us: int,
        *,
        monotonic: float | None = None,
    ) -> None:
        """Re-anchor after a genuine presenter stall without dropping frames."""
        now = time.monotonic() if monotonic is None else float(monotonic)
        value = max(0, int(position_us))
        with self._lock:
            self._position_us = value
            self._anchor_position_us = value
            self._anchor_monotonic = now
            self._slew_us = 0


def audible_audio_position_us(
    sink,
    *,
    bytes_per_second: int,
    fallback_us: int = 0,
    output_latency_us: int = 0,
) -> int:
    """Return the position actually heard, not the position written.

    On Windows, Qt 6.8 implements ``QAudioSink.processedUSecs()`` as the
    amount of PCM *written into* the WASAPI buffer.  With Cuvio's 250 ms
    sink buffer that value runs up to a quarter of a second ahead of the
    loudspeaker and advances in large chunks.  Steering the video clock from
    it made the picture lead the sound (sound perceived "late").  The data
    still queued in the device (``bufferSize - bytesFree``) is subtracted, plus
    an optional fixed endpoint latency.
    """
    try:
        processed_us = max(0, int(sink.processedUSecs()))
    except (AttributeError, RuntimeError, TypeError, ValueError):
        return max(0, int(fallback_us))
    queued_us = 0
    if bytes_per_second > 0:
        try:
            capacity = int(sink.bufferSize())
            free = int(sink.bytesFree())
        except (AttributeError, RuntimeError, TypeError, ValueError):
            capacity = free = 0
        if capacity > 0:
            queued_bytes = max(0, min(capacity, capacity - max(0, free)))
            queued_us = round(queued_bytes * 1_000_000 / bytes_per_second)
    return max(0, processed_us - queued_us - max(0, int(output_latency_us)))


def _configured_audio_output_latency_us() -> int:
    """Optional manual lip-sync trim in ms (QSettings ``playback/audio_latency_ms``
    or the ``CUVIO_AUDIO_LATENCY_MS`` environment variable)."""
    raw = os.environ.get("CUVIO_AUDIO_LATENCY_MS")
    if raw is None:
        try:
            from PySide6.QtCore import QSettings

            raw = QSettings().value("playback/audio_latency_ms", 0)
        except Exception:  # pragma: no cover - settings backend unavailable
            raw = 0
    try:
        return max(0, min(1_000, int(float(raw)))) * 1_000
    except (TypeError, ValueError):
        return 0


@dataclass(frozen=True, slots=True)
class AudioOutputChoice:
    qt_format: QAudioFormat
    sample_rate: int
    channel_count: int
    pcm_format: str
    bytes_per_sample: int
    used_preferred_format: bool


def _qt_pcm_spec(sample_format) -> tuple[str, int] | None:
    mappings = (
        (QAudioFormat.SampleFormat.UInt8, "u8", 1),
        (QAudioFormat.SampleFormat.Int16, "s16", 2),
        (QAudioFormat.SampleFormat.Int32, "s32", 4),
        (QAudioFormat.SampleFormat.Float, "f32", 4),
    )
    for qt_value, pcm_format, bytes_per_sample in mappings:
        if sample_format == qt_value:
            return pcm_format, bytes_per_sample
    return None


def _new_audio_format(sample_rate: int, channels: int, sample_format):
    audio_format = QAudioFormat()
    audio_format.setSampleRate(max(8_000, int(sample_rate)))
    audio_format.setChannelCount(max(1, int(channels)))
    audio_format.setSampleFormat(sample_format)
    return audio_format


def _select_audio_output_format(
    output,
    requested_sample_rate: int,
) -> AudioOutputChoice | None:
    preferred = output.preferredFormat()
    preferred_rate = max(8_000, int(preferred.sampleRate()))
    preferred_channels = max(1, int(preferred.channelCount()))
    preferred_sample_format = preferred.sampleFormat()

    preferred_spec = _qt_pcm_spec(preferred_sample_format)
    preferred_pcm_format = preferred_spec[0] if preferred_spec is not None else "s16"
    qt_formats = {
        "u8": QAudioFormat.SampleFormat.UInt8,
        "s16": QAudioFormat.SampleFormat.Int16,
        "s32": QAudioFormat.SampleFormat.Int32,
        "f32": QAudioFormat.SampleFormat.Float,
    }
    candidate_specs = audio_output_candidate_specs(
        requested_sample_rate,
        preferred_rate,
        preferred_channels,
        preferred_pcm_format,
    )
    preferred_identity = (
        preferred_rate,
        preferred_channels,
        preferred_sample_format,
    )

    seen: set[tuple[int, int, object]] = set()
    for sample_rate, channel_count, pcm_name in candidate_specs:
        sample_format = qt_formats.get(pcm_name)
        if sample_format is None:
            continue
        requested_identity = (sample_rate, channel_count, sample_format)
        candidate = (
            preferred
            if requested_identity == preferred_identity
            else _new_audio_format(sample_rate, channel_count, sample_format)
        )
        identity = (
            int(candidate.sampleRate()),
            int(candidate.channelCount()),
            candidate.sampleFormat(),
        )
        if identity in seen:
            continue
        seen.add(identity)
        pcm_spec = _qt_pcm_spec(candidate.sampleFormat())
        if pcm_spec is None:
            continue
        try:
            supported = output.isFormatSupported(candidate)
        except RuntimeError:
            supported = False
        if not supported:
            continue
        pcm_format, bytes_per_sample = pcm_spec
        return AudioOutputChoice(
            qt_format=candidate,
            sample_rate=identity[0],
            channel_count=identity[1],
            pcm_format=pcm_format,
            bytes_per_sample=bytes_per_sample,
            used_preferred_format=(
                identity
                == preferred_identity
            ),
        )
    return None


@dataclass(frozen=True, slots=True)
class VideoFrame:
    data: bytes
    width: int
    height: int
    position_us: int


class VideoFrameBuffer:
    """Small PTS-ordered buffer consumed by the monotonic presenter."""

    def __init__(self, capacity: int = 36) -> None:
        self.capacity = max(1, int(capacity))
        self._condition = threading.Condition()
        self._frames: deque[VideoFrame] = deque()
        self.queued_total = 0
        self.skipped_total = 0
        self.stale_dropped_total = 0
        self.duplicate_dropped_total = 0
        self.high_watermark = 0
        self._last_taken_position_us = -1

    @property
    def depth(self) -> int:
        with self._condition:
            return len(self._frames)

    def put(self, frame: VideoFrame, stop_event: threading.Event) -> bool:
        with self._condition:
            while len(self._frames) >= self.capacity and not stop_event.is_set():
                self._condition.wait(timeout=0.04)
            if stop_event.is_set():
                return False
            # V32.4 owns a single monotonically advancing video decoder.  The
            # canonical frame clock is generated from frame_index, therefore a
            # valid producer can only append a strictly newer timestamp.  Do not
            # sort/reorder here: preserving this invariant makes the queue a true
            # FIFO and prevents an old image from ever being reinserted.
            if frame.position_us <= self._last_taken_position_us:
                self.stale_dropped_total += 1
                return True
            if self._frames:
                tail_position = self._frames[-1].position_us
                if frame.position_us == tail_position:
                    self.duplicate_dropped_total += 1
                    return True
                if frame.position_us < tail_position:
                    self.stale_dropped_total += 1
                    return True
            self._frames.append(frame)
            self.queued_total += 1
            self.high_watermark = max(self.high_watermark, len(self._frames))
            self._condition.notify_all()
            return True

    def take_next(self) -> VideoFrame | None:
        """Pop exactly the oldest complete frame in presentation order.

        V32.4 no longer asks a wall clock which PTS buckets are "due". The
        sequential frame pacer owns cadence, so the queue only has to preserve
        order. This makes it structurally impossible for a late timer callback
        to skip ahead to a newer transition image.
        """
        with self._condition:
            if not self._frames:
                return None
            frame = self._frames.popleft()
            if frame.position_us <= self._last_taken_position_us:
                self.stale_dropped_total += 1
                self._condition.notify_all()
                return None
            self._last_taken_position_us = frame.position_us
            self._condition.notify_all()
            return frame

    def take_due(self, position_us: int, lead_us: int) -> VideoFrame | None:
        """Return exactly the next due frame; never collapse a run of frames.

        Before V32.4 this method deliberately returned the *newest* due frame
        and deleted every earlier due frame. Combined with the coarse Windows
        audio clock, a single 150-200 ms clock step could therefore erase four
        to six perfectly rendered transition frames. The monitor held the last
        painted image until the next callback, which looked exactly like a
        duplicated/frozen frame followed by a jump.

        The queue is already PTS ordered, so presentation now consumes one frame
        at a time. If the GUI is briefly late, subsequent precise-timer callbacks
        drain the backlog in order instead of throwing visual information away.
        """
        deadline = int(position_us) + max(0, int(lead_us))
        with self._condition:
            if not self._frames or self._frames[0].position_us > deadline:
                return None
            frame = self._frames.popleft()
            if frame.position_us <= self._last_taken_position_us:
                self.stale_dropped_total += 1
                self._condition.notify_all()
                return None
            self._last_taken_position_us = frame.position_us
            self._condition.notify_all()
            return frame

    def take_for_clock(self, position_us: int, lead_us: int) -> VideoFrame | None:
        """Return the newest due frame while preserving strict PTS monotonicity.

        Frames that are already obsolete for the A/V clock are discarded inside
        the queue.  This is intentional real-time frame dropping, not the old
        transition bug: an older timestamp can never reappear after a newer one.
        """
        deadline = int(position_us) + max(0, int(lead_us))
        with self._condition:
            if not self._frames or self._frames[0].position_us > deadline:
                return None
            while len(self._frames) > 1 and self._frames[1].position_us <= deadline:
                self._frames.popleft()
                self.skipped_total += 1
            frame = self._frames.popleft()
            if frame.position_us <= self._last_taken_position_us:
                self.stale_dropped_total += 1
                self._condition.notify_all()
                return None
            self._last_taken_position_us = frame.position_us
            self._condition.notify_all()
            return frame

    def peek_position_us(self) -> int | None:
        with self._condition:
            return self._frames[0].position_us if self._frames else None

    def take_paced(
        self, clock_us: int, early_us: int, skip_late_us: int
    ) -> tuple[VideoFrame | None, str]:
        """V0.11.0 : image à présenter pour l'horloge ``clock_us``.

        Renvoie ``(image, "frame")``, ``(None, "early")`` si la tête n'est pas
        encore due (on se rendort le temps restant, ce n'est pas un raté) ou
        ``(None, "empty")``.  Une image n'est sautée que si la suivante est
        déjà en retard de plus de ``skip_late_us``.
        """

        clock_us = int(clock_us)
        with self._condition:
            if not self._frames:
                return None, "empty"
            if self._frames[0].position_us > clock_us + max(0, int(early_us)):
                return None, "early"
            limit = clock_us - max(0, int(skip_late_us))
            while len(self._frames) > 1 and self._frames[1].position_us <= limit:
                self._frames.popleft()
                self.skipped_total += 1
            frame = self._frames.popleft()
            self._condition.notify_all()
            if frame.position_us <= self._last_taken_position_us:
                self.stale_dropped_total += 1
                return None, "empty"
            self._last_taken_position_us = frame.position_us
            return frame, "frame"

    def clear(self) -> None:
        with self._condition:
            self._frames.clear()
            self._last_taken_position_us = -1
            self._condition.notify_all()


def _video_frame_capacity(width: int, height: int) -> int:
    """Bound the RGBA queue while allowing low-res proxies to run ahead.

    V32 capped every preview at 36 frames even when a 480x270 proxy consumed
    only about 0.5 MiB/frame. Heavy transitions then reached presentation
    before enough frames had been calculated. Keep the same 128 MiB memory
    ceiling but allow up to 192 frames at
    proxy resolutions; HD/4K automatically remain much smaller.
    """

    frame_size = max(1, int(width)) * max(1, int(height)) * 4
    memory_budget = 128 * 1024 * 1024
    return max(1, min(192, memory_budget // frame_size))


class ProcessRegistry:
    """Owns FFmpeg processes and retires them outside the UI thread.

    A successor registry waits for predecessor retirement before it may spawn.
    This keeps rapid seeks responsive without allowing decoder generations to
    overlap and race over pipes or temporary files.
    """

    def __init__(self, predecessors: tuple[threading.Event, ...] = ()) -> None:
        self._lock = threading.Lock()
        self._processes: set[subprocess.Popen[bytes]] = set()
        self._closed = False
        self._predecessors = tuple(predecessors)
        self.retired = threading.Event()

    def spawn(
        self,
        command: list[str],
        *,
        extra_creation_flags: int = 0,
    ) -> subprocess.Popen[bytes]:
        for predecessor in self._predecessors:
            while not predecessor.wait(0.025):
                with self._lock:
                    if self._closed:
                        raise OSError("Décodage annulé avant son démarrage.")
        with self._lock:
            if self._closed:
                raise OSError("Décodage annulé avant son démarrage.")
            process = _spawn_ffmpeg_process(
                command,
                extra_creation_flags=extra_creation_flags,
            )
            self._processes.add(process)
            return process

    def add(self, process: subprocess.Popen[bytes]) -> None:
        with self._lock:
            if self._closed:
                raise RuntimeError("Le registre de décodeurs est fermé.")
            self._processes.add(process)

    def discard(self, process: subprocess.Popen[bytes]) -> None:
        with self._lock:
            if process.poll() is not None:
                self._processes.discard(process)

    def cancel_async(self) -> threading.Event:
        with self._lock:
            if self._closed:
                return self.retired
            self._closed = True
            processes = tuple(self._processes)
        if not processes and all(event.is_set() for event in self._predecessors):
            self.retired.set()
            return self.retired
        threading.Thread(
            target=self._retire,
            args=(processes,),
            name="cuvio-decoder-retirement",
            daemon=True,
        ).start()
        return self.retired

    def _retire(self, processes: tuple[subprocess.Popen[bytes], ...]) -> None:
        for process in processes:
            if process.poll() is None:
                try:
                    process.terminate()
                except OSError:
                    pass
        deadline = time.monotonic() + 1.5
        for process in processes:
            if process.poll() is not None:
                continue
            try:
                process.wait(timeout=max(0.01, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                try:
                    process.kill()
                    process.wait()
                except (OSError, subprocess.SubprocessError):
                    pass
        for predecessor in self._predecessors:
            predecessor.wait()
        with self._lock:
            self._processes.clear()
        self.retired.set()

    def terminate_all(self) -> None:
        self.cancel_async().wait()


@dataclass(slots=True)
class LiveSession:
    generation: int
    start_us: int
    stop_event: threading.Event
    clock: SharedAudioClock
    registry: ProcessRegistry
    audio_device: PCMBufferDevice
    audio_sink: QAudioSink
    audio_sample_rate: int
    audio_channel_count: int
    audio_bytes_per_sample: int
    audio_pcm_format: str
    frame_duration_us: int = 40_000
    fps_numerator: int = 25
    fps_denominator: int = 1
    frame_buffer: VideoFrameBuffer = field(default_factory=VideoFrameBuffer)
    frame_pacer: SequentialFramePacer | None = None
    started: bool = False
    startup_frame_pending: bool = False
    audio_primed: bool = False
    video_primed: bool = False
    error_reported: bool = False
    video_decode_finished: bool = False
    workers_remaining: int = 0
    decoded_frames: int = 0
    submitted_frames: int = 0
    displayed_frames: int = 0
    painted_frames: int = 0
    next_presentation_serial: int = 0
    inflight_token: object | None = None
    inflight_position_us: int = -1
    inflight_submitted_monotonic: float = 0.0
    inflight_advances_pacer: bool = True
    max_paint_latency_ms: float = 0.0
    presentation_misses: int = 0
    presentation_callbacks: int = 0
    max_presentation_interval_ms: float = 0.0
    last_presentation_monotonic: float = 0.0
    last_displayed_position_us: int = -1
    next_expected_position_us: int = 0
    presentation_gap_total: int = 0
    max_presentation_gap_us: int = 0
    buffer_starve_events: int = 0
    created_monotonic: float = field(default_factory=time.monotonic)
    last_diagnostic_position_us: int = 0
    # V0.23 : session préparée à l'arrêt (son et images déjà en mémoire) ; Lecture
    # la démarre aussitôt au lieu de lancer FFmpeg à ce moment-là.
    armed: bool = False
    last_diagnostic_decoded: int = 0
    last_diagnostic_displayed: int = 0
    last_diagnostic_painted: int = 0
    first_frame_ms: float | None = None
    output_width: int = 0
    output_height: int = 0
    last_audio_sample_monotonic: float = 0.0
    # V0.11.0 : régularité (images restées trop longtemps à l'écran).
    inflight_clock_us: int = 0
    last_paint_monotonic: float = 0.0
    held_frames: int = 0
    max_hold_ms: float = 0.0
    cached_frames: int = 0  # V0.11.2 : images relues depuis le rendu d'aperçu

    def stop(self) -> threading.Event:
        self.stop_event.set()
        self.clock.started.set()
        self.audio_device.abort()
        self.frame_buffer.clear()
        return self.registry.cancel_async()


class VideoWorkerSignals(QObject):
    gpuFallback = Signal(int)  # V0.11.4 : voie carte abandonnée, proxys nécessaires
    primed = Signal(int)
    finished = Signal(int)
    error = Signal(int, str)
    softwareFallback = Signal(int)


class LiveVideoWorker(QRunnable):
    # Startup must always be allowed to queue at least PREBUFFER_FRAMES before
    # the presentation clock is started. Keep the time ceiling derived from the frame
    # count below so future tuning cannot create a startup wait cycle.
    # Two decoded frames are enough to prove the pipe is alive and preserve
    # one frame of scheduling headroom.  Waiting for 12 frames made Play take
    # 1.5-3 s on real Windows HEVC projects even though FFmpeg had started in
    # a few milliseconds.
    PREBUFFER_US = 40_000
    PREBUFFER_FRAMES = 1
    # Keep the decoder comfortably ahead of the monotonic presenter.
    MAX_BUFFER_AHEAD_US = 8_000_000
    # Prime a generous part of the upcoming timeline before Play is allowed to
    # start. The real Windows diagnostic showed Film Burn taking >2 s to prime;
    # doing that after the clock starts starves the GUI even if the transition
    # itself is later served from memory. Correctness wins over instant startup.
    # Legacy raw-frame priming constants are retained only for isolated tests/
    # paused-frame fallback. Live Play uses lossless transition bridges.
    ROLLING_TRANSITION_PRIME_AHEAD_US = 12_000_000
    INITIAL_TRANSITION_PRIME_AHEAD_US = 6_000_000
    INITIAL_TRANSITION_PRIME_COUNT = 1
    ROLLING_PRIME_CHECK_INTERVAL_S = 0.250
    ROLLING_PRIME_TARGET_AHEAD_US = 4_000_000

    def __init__(
        self,
        service: LivePreviewService,
        project: Project,
        session: LiveSession,
        video_start_us: int,
        video_end_us: int,
        source_overrides: dict[str, str] | None = None,
        cached_segments: list[tuple[str, int, int]] | None = None,
    ) -> None:
        super().__init__()
        self.service = service
        self.project = project
        self.session = session
        # V0.11.2 : morceaux déjà rendus (fichier, 1re image, nombre d'images)
        # depuis le point de lecture.
        self.cached_segments = list(cached_segments or [])
        self.video_start_us = max(session.start_us, int(video_start_us))
        self.video_end_us = max(self.video_start_us, int(video_end_us))
        self.source_overrides = dict(source_overrides or {})
        self.signals = VideoWorkerSignals()
        self._primed_emitted = False
        self._next_prime_check_monotonic = 0.0

    def run(self) -> None:
        # V0.11.5 : jamais d'exception sortant du fil de lecture (la lecture
        # restait bloquée et une « erreur inattendue » s'affichait).
        try:
            with leased_sources(self.source_overrides) as sources:
                self.source_overrides = sources
                self._run_with_sources()
        except Exception as exc:  # noqa: BLE001
            diagnostic_log(
                "live_video_worker_crash", level="ERROR",
                error_type=type(exc).__name__, error=str(exc)[-1500:],
            )
            try:
                if not self.session.stop_event.is_set():
                    self.signals.error.emit(self.session.generation, str(exc))
                self.signals.finished.emit(self.session.generation)
            except RuntimeError:
                pass

    def _run_with_sources(self) -> None:
        if self.cached_segments:
            next_start = self._run_cached()
            if self.session.stop_event.is_set():
                self.signals.finished.emit(self.session.generation)
                return
            if next_start is not None:
                self.video_start_us = next_start
            if self.video_start_us >= self.video_end_us:
                if not self._primed_emitted:
                    self._emit_primed()
                self.signals.finished.emit(self.session.generation)
                return
        self._run_live()

    def _run_cached(self) -> int | None:
        """Relit les morceaux déjà rendus ; renvoie la position où reprendre."""

        settings = self.project.settings
        num, den = settings.fps_numerator, settings.fps_denominator
        start_frame = frame_index_at(self.video_start_us, num, den)
        first_path, first_frame, _count = self.cached_segments[0]
        skip = max(0, start_frame - first_frame)
        total = sum(count for _path, _first, count in self.cached_segments) - skip
        if total <= 0:
            return None
        preview = self.service.preview_settings(self.project)
        width, height = preview.width, preview.height
        frame_size = width * height * 4
        # V0.11.5 : le descripteur de mkstemp est fermé tout de suite. Resté
        # ouvert, Windows refusait de supprimer le fichier : exception dans le
        # fil de lecture, lecture bloquée et « erreur inattendue ».
        handle, listing_name = tempfile.mkstemp(prefix="cuvio-rendu-", suffix=".txt")
        os.close(handle)
        listing = Path(listing_name)
        listing.write_text(
            "".join(
                "file '" + Path(path).as_posix().replace("'", "'\\''") + "'\n"
                for path, _first, _count in self.cached_segments
            ),
            encoding="utf-8",
        )
        command = [
            self.service.tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
            "-threads", "2", "-f", "concat", "-safe", "0", "-i", str(listing),
            "-vf", (f"trim=start_frame={skip},setpts=PTS-STARTPTS" if skip else "null"),
            "-an", "-fps_mode", "passthrough", "-pix_fmt", "rgba", "-f", "rawvideo", "pipe:1",
        ]
        process = None
        produced = 0
        started = time.monotonic()
        try:
            process = self.session.registry.spawn(command)
            assert process.stdout is not None
            while produced < total and not self.session.stop_event.is_set():
                data = _read_exact(process.stdout, frame_size)
                if len(data) != frame_size:
                    break
                position = frame_start_us(start_frame + produced, num, den)
                if not self._wait_until_bufferable(position - self.session.start_us):
                    break
                if not self.session.frame_buffer.put(
                    VideoFrame(data=data, width=width, height=height, position_us=position),
                    self.session.stop_event,
                ):
                    break
                produced += 1
                self.session.decoded_frames += 1
                self.session.cached_frames += 1
                if (
                    not self._primed_emitted
                    and self.session.frame_buffer.depth
                    >= min(self.PREBUFFER_FRAMES, self.session.frame_buffer.capacity)
                ):
                    self._emit_primed()
        except Exception as exc:  # noqa: BLE001 - on repasse en lecture directe
            diagnostic_log("render_cache_playback_failed", level="INFO", error=str(exc)[-1000:])
        finally:
            diagnostic_log(
                "render_cache_playback",
                generation=self.session.generation,
                segments=len(self.cached_segments),
                frames=produced,
                expected=total,
                elapsed_ms=round((time.monotonic() - started) * 1_000, 1),
            )
            if process is not None:
                self.session.registry.discard(process)
                if process.poll() is None:
                    try:
                        process.terminate()
                    except OSError:
                        pass
            try:
                listing.unlink(missing_ok=True)
            except OSError:
                pass  # fichier temporaire : sans conséquence
        if produced == 0:
            return None
        return frame_start_us(start_frame + produced, num, den)

    # V0.13.2 : lecture par fenêtres d'un petit nombre de sources. La fenêtre
    # suivante est lancée quand il reste PREFETCH_US à lire dans la courante.
    PREFETCH_US = 4_000_000
    # Aucune image au bout de ce délai : FFmpeg est arrêté et la voie de
    # secours suivante est essayée (avant : « Chargement… » sans fin).
    FIRST_FRAME_TIMEOUT_S = 25.0
    # V1.7.0 : avec la carte, une première image arrive en moins d'une seconde quand
    # tout va bien. Une carte qui ne sait pas lire un format (AV1 sur GTX 1650) ne
    # produisait rien pendant 25 s, puis 25 s encore : on abandonne la carte en 4 s.
    HARDWARE_FIRST_FRAME_TIMEOUT_S = 4.0

    _used_gpu_scale = False
    _windows: list[tuple[int, int]] = []
    _window_index = 0
    _prefetched: dict | None = None
    _software_only = False

    def _window_video_media_ids(self, start_us: int, end_us: int) -> set[str]:
        return {
            clip.media_id
            for clip in self.project.timeline.clips
            if self.project.media.get(clip.media_id) is not None
            and self.project.media[clip.media_id].has_video
            and clip.timeline_end_us > start_us
            and clip.timeline_start_us < end_us
        }

    def _window_hardware(self, start_us: int, end_us: int) -> bool:
        video_media_ids = self._window_video_media_ids(start_us, end_us)
        if video_media_ids & LivePreviewService.hardware_stalled_media:
            return False  # V1.7.0 : la carte a déjà calé sur l'une de ces vidéos
        # Initialising D3D/MediaFoundation through `-hwaccel auto` costs
        # hundreds of milliseconds on Windows. Editing proxies are already
        # 480x270 H.264 and decode faster on CPU; reserve hardware startup for
        # windows that still contain at least one original heavy source.
        return not (video_media_ids and video_media_ids.issubset(self.source_overrides))

    def _run_live(self) -> None:
        from cuvio.services.playback_windows import playback_windows

        try:
            windows = playback_windows(self.project, self.video_start_us, self.video_end_us)
        except Exception as exc:  # noqa: BLE001 - une seule fenêtre, comme avant
            diagnostic_log("playback_windows_failed", level="WARNING", error=str(exc)[-500:])
            windows = [(self.video_start_us, self.video_end_us)]
        if len(windows) > 1:
            diagnostic_log(
                "playback_windows",
                generation=self.session.generation,
                kind="video",
                count=len(windows),
                first=list(windows[0]),
            )
        self._windows = windows
        self._prefetched = None
        self._software_only = False
        error = None
        produced_any = False
        try:
            for index, (window_start, window_end) in enumerate(windows):
                if self.session.stop_event.is_set():
                    break
                self.video_start_us, self.video_end_us = window_start, window_end
                self._window_index = index
                hardware_decode = (
                    not self._software_only
                    and self._window_hardware(window_start, window_end)
                )
                gpu_scale = hardware_decode and not LivePreviewService.gpu_scale_disabled
                error, produced_frames = self._run_stream(
                    hardware_decode=hardware_decode, gpu_scale=gpu_scale
                )
                stalled = bool(
                    error and not produced_frames and hardware_decode
                    and self._last_stream_timed_out
                )
                if stalled:
                    # V1.7.0 : la carte n'a rien produit. On ne la réessaie pas sans
                    # la réduction GPU (encore 25 s avant) : le processeur prend la main
                    # et ces vidéos ne repassent plus par la carte pendant la séance.
                    stalled_ids = self._window_video_media_ids(window_start, window_end) \
                        - set(self.source_overrides)
                    LivePreviewService.hardware_stalled_media.update(stalled_ids)
                    diagnostic_log(
                        "hardware_decode_stalled", level="WARNING",
                        generation=self.session.generation, media_ids=sorted(stalled_ids),
                        gpu_scale=bool(self._used_gpu_scale),
                    )
                if (
                    error
                    and not produced_frames
                    and not stalled
                    and self._used_gpu_scale
                    and not self.session.stop_event.is_set()
                ):
                    # V0.11.2 : la voie GPU a échoué : désactivée pour la session,
                    # nouvel essai par la voie habituelle (décodage matériel simple).
                    LivePreviewService.gpu_scale_disabled = True
                    diagnostic_log(
                        "gpu_scale_playback_failed", level="WARNING", error=str(error)[-1500:]
                    )
                    # Les proxys reprennent leur rôle (V0.11.4).
                    self.signals.gpuFallback.emit(self.session.generation)
                    error, produced_frames = self._run_stream(hardware_decode=hardware_decode)
                if (
                    error
                    and not produced_frames
                    and hardware_decode
                    and not self.session.stop_event.is_set()
                ):
                    self._software_only = True
                    self.signals.softwareFallback.emit(self.session.generation)
                    error, produced_frames = self._run_stream(hardware_decode=False)
                produced_any = produced_any or produced_frames
                if error and not self.session.stop_event.is_set():
                    break
                error = None
        finally:
            self._discard_prefetched()
        if error and not self.session.stop_event.is_set():
            self.signals.error.emit(self.session.generation, error)
        elif produced_any and not self._primed_emitted:
            self._emit_primed()
        self.signals.finished.emit(self.session.generation)

    def _spawn_window(
        self, start_us: int, end_us: int, hardware_decode: bool, gpu_scale: bool
    ) -> dict:
        """Prépare et lance le FFmpeg d'une fenêtre (sans lire ses images)."""

        prepared = self.service.build_video_command(
            self.project,
            start_us,
            hardware_decode=hardware_decode,
            end_us=end_us,
            source_overrides=self.source_overrides,
            cancel_event=self.session.stop_event,
            pixel_format="rgba",
            prepare_package_bridges=False,
            use_cached_package_bridges=True,
            gpu_scale=gpu_scale,
        )
        opened = {
            "window": (int(start_us), int(end_us)),
            "mode": (bool(hardware_decode), bool(gpu_scale)),
            "prepared": prepared,
            "process": None,
            "stderr": None,
            "used_gpu_scale": "-hwaccel_output_format" in prepared.command,
        }
        if self.session.stop_event.is_set():
            return opened
        diagnostic_log(
            "video_process_start",
            gpu_scale=opened["used_gpu_scale"],
            generation=self.session.generation,
            window=[int(start_us), int(end_us)],
            window_index=self._window_index,
            window_count=len(self._windows) or 1,
            hardware_decode=hardware_decode,
            output=[prepared.width, prepared.height],
            fps=[prepared.fps_numerator, prepared.fps_denominator],
            proxies=self.source_overrides,
            playback_mode="lossless_transition_bridges",
            command=prepared.command,
            input_count=prepared.command.count("-i"),
            source_clip_count=sum(
                1
                for clip in self.project.timeline.clips
                if self.project.media[clip.media_id].has_video
            ),
            filter_graph=prepared.filter_script_path.read_text(
                encoding="utf-8",
                errors="replace",
            )[:32_000 if not self._window_index else 4_000],
        )
        process = self.session.registry.spawn(prepared.command)
        opened["process"] = process
        opened["stderr"] = StderrTail(process.stderr)
        return opened

    def _close_opened(self, opened: dict | None) -> None:
        if not opened:
            return
        process = opened.get("process")
        if process is not None:
            self.session.registry.discard(process)
            if process.poll() is None:
                try:
                    process.terminate()
                except OSError:
                    pass
        prepared = opened.get("prepared")
        if prepared is not None:
            prepared.filter_script_path.unlink(missing_ok=True)

    def _discard_prefetched(self) -> None:
        opened, self._prefetched = self._prefetched, None
        self._close_opened(opened)

    def _maybe_prefetch(self, absolute_frame_us: int) -> None:
        index = self._window_index + 1
        if self._prefetched is not None or index >= len(self._windows):
            return
        if self.video_end_us - absolute_frame_us > self.PREFETCH_US:
            return
        start_us, end_us = self._windows[index]
        hardware = not self._software_only and self._window_hardware(start_us, end_us)
        mode = (hardware, hardware and not LivePreviewService.gpu_scale_disabled)
        saved = self._window_index
        try:
            self._window_index = index
            self._prefetched = self._spawn_window(start_us, end_us, *mode)
        except Exception as exc:  # noqa: BLE001 - la fenêtre sera lancée à son tour
            diagnostic_log("video_window_prefetch_failed", level="INFO", error=str(exc)[-800:])
            self._prefetched = {"window": (start_us, end_us), "mode": None}
        finally:
            self._window_index = saved

    def _window_frame_limit(self, fps_numerator: int, fps_denominator: int) -> int | None:
        """Nombre d'images de la fenêtre courante (aucune limite pour la dernière)."""

        if self._window_index + 1 >= len(self._windows):
            return None
        span = self.video_end_us - self.video_start_us
        count = max(0, math.ceil(span * fps_numerator / (fps_denominator * 1_000_000)) - 1)
        while count > 0 and canonical_transition_frame_time_us(
            count - 1, fps_numerator, fps_denominator
        ) >= span:
            count -= 1
        while canonical_transition_frame_time_us(count, fps_numerator, fps_denominator) < span:
            count += 1
        return count

    _last_stream_timed_out = False

    def _run_stream(
        self, hardware_decode: bool, gpu_scale: bool = False
    ) -> tuple[str | None, bool]:
        self._used_gpu_scale = False
        self._last_stream_timed_out = False
        first_frame_timeout = (
            self.HARDWARE_FIRST_FRAME_TIMEOUT_S if hardware_decode else self.FIRST_FRAME_TIMEOUT_S
        )
        opened = None
        process: subprocess.Popen[bytes] | None = None
        process_started = time.monotonic()
        decoded_local = 0
        first_frame_seen = False
        timed_out = {"value": False}
        window = (self.video_start_us, self.video_end_us)
        mode = (bool(hardware_decode), bool(gpu_scale))
        try:
            # Playback consumes only already-complete carriers. Missing heavy
            # transitions remain a stable hard cut for this whole session;
            # their independent warm-up can never block or cancel Play.
            prefetched, self._prefetched = self._prefetched, None
            if (
                prefetched is not None
                and prefetched.get("window") == window
                and prefetched.get("mode") == mode
                and prefetched.get("process") is not None
            ):
                opened = prefetched
            else:
                self._close_opened(prefetched)
                opened = self._spawn_window(*window, hardware_decode, gpu_scale)
            prepared = opened["prepared"]
            self._used_gpu_scale = bool(opened["used_gpu_scale"])
            if self.session.stop_event.is_set() or opened["process"] is None:
                return None, False
            process = opened["process"]
            stderr_tail = opened["stderr"]
            assert process.stdout is not None
            frame_limit = self._window_frame_limit(
                prepared.fps_numerator, prepared.fps_denominator
            )
            decoded_counter = [0]

            def _watchdog(proc=process) -> None:
                deadline = time.monotonic() + first_frame_timeout
                while proc.poll() is None and not self.session.stop_event.is_set():
                    if decoded_counter[0]:
                        return
                    if time.monotonic() > deadline:
                        timed_out["value"] = True
                        try:
                            proc.kill()
                        except OSError:
                            pass
                        return
                    time.sleep(0.1)

            threading.Thread(target=_watchdog, daemon=True).start()
            frame_index = 0
            while not self.session.stop_event.is_set():
                if frame_limit is not None and frame_index >= frame_limit:
                    break
                frame = _read_exact(process.stdout, prepared.frame_size)
                if len(frame) != prepared.frame_size:
                    break
                first_frame_seen = True
                decoded_counter[0] += 1
                decoded_local += 1
                self.session.decoded_frames += 1
                # Preserve the exact rational sequence clock. Repeatedly adding
                # a rounded duration drifts at 29.97/59.94 fps and can map a
                # monitor frame back to the preceding transition bucket.
                frame_time_us = canonical_transition_frame_time_us(
                    frame_index,
                    prepared.fps_numerator,
                    prepared.fps_denominator,
                )
                target_clock_us = (
                    self.video_start_us
                    - self.session.start_us
                    + frame_time_us
                )
                absolute_frame_us = self.video_start_us + frame_time_us
                self._maybe_prefetch(absolute_frame_us)
                if not self._wait_until_bufferable(target_clock_us):
                    break
                if not self.session.frame_buffer.put(
                    VideoFrame(
                        data=frame,
                        width=prepared.width,
                        height=prepared.height,
                        position_us=self.video_start_us + frame_time_us,
                    ),
                    self.session.stop_event,
                ):
                    break
                if (
                    not self._primed_emitted
                    and self.session.frame_buffer.depth
                    >= min(
                        self.PREBUFFER_FRAMES,
                        self.session.frame_buffer.capacity,
                    )
                ):
                    self._emit_primed()
                frame_index += 1
            if self.session.stop_event.is_set():
                return None, first_frame_seen
            if frame_limit is not None and frame_index >= frame_limit:
                return None, True   # fenêtre complète : la suivante prend le relais
            return_code = process.wait(timeout=3)
            if return_code == 0 and first_frame_seen:
                return None, True
            if timed_out["value"]:
                self._last_stream_timed_out = True
                return (
                    f"Aucune image après {first_frame_timeout:.0f} s "
                    f"({prepared.command.count('-i')} sources ouvertes).",
                    False,
                )
            if return_code == 0 and frame_limit is not None:
                # Fenêtre plus courte que prévu : on passe à la suivante.
                return None, first_frame_seen
            details = stderr_tail.text()
            return (
                details or f"FFmpeg vidéo a retourné le code {return_code}.",
                first_frame_seen,
            )
        except Exception as exc:
            diagnostic_log(
                "live_video_prepare_or_stream_failed",
                level="INFO" if self.session.stop_event.is_set() else "ERROR",
                generation=self.session.generation,
                window=[self.video_start_us, self.video_end_us],
                hardware_decode=hardware_decode,
                error_type=type(exc).__name__,
                error=str(exc)[-4000:],
            )
            return str(exc), first_frame_seen
        finally:
            diagnostic_log(
                "video_process_end",
                generation=self.session.generation,
                window=[self.video_start_us, self.video_end_us],
                hardware_decode=hardware_decode,
                decoded_frames=decoded_local,
                elapsed_ms=(time.monotonic() - process_started) * 1_000,
                stopped=self.session.stop_event.is_set(),
                timed_out=timed_out["value"],
                return_code=(process.poll() if process is not None else None),
                buffer_depth=self.session.frame_buffer.depth,
            )
            self._close_opened(opened)

    def _rolling_prime_threshold_frames(self) -> int:
        frame_us = max(1, int(self.session.frame_duration_us))
        capacity = max(1, int(self.session.frame_buffer.capacity))
        by_time = max(1, int(self.MAX_BUFFER_AHEAD_US // frame_us))
        attainable = max(1, min(capacity, by_time))
        wanted = max(
            self.PREBUFFER_FRAMES,
            int((self.ROLLING_PRIME_TARGET_AHEAD_US + frame_us - 1) // frame_us),
        )
        # Always leave at least one reachable slot. The threshold can therefore
        # never be greater than the bounded queue/8 s policy itself.
        return max(1, min(wanted, max(1, attainable - 1)))

    def _maybe_prime_rolling(
        self, native_playback: NativeTransitionPlayback, absolute_frame_us: int
    ) -> None:
        now = time.monotonic()
        if now < self._next_prime_check_monotonic:
            return
        self._next_prime_check_monotonic = now + self.ROLLING_PRIME_CHECK_INTERVAL_S
        if self.session.frame_buffer.depth < self._rolling_prime_threshold_frames():
            return
        native_playback.prime_near(
            int(absolute_frame_us),
            horizon_us=self.ROLLING_TRANSITION_PRIME_AHEAD_US,
            max_count=2,
        )

    def _emit_primed(self) -> None:
        if self._primed_emitted:
            return
        self._primed_emitted = True
        self.signals.primed.emit(self.session.generation)

    def _startup_prebuffer_limit_us(self) -> int:
        # Frame 0 counts toward the priming depth, therefore the requested
        # number of queued frames occupies roughly (N-1) frame intervals. Add
        # two intervals of slack so rational 29.97/30.05/59.94 clocks cannot
        # strand the worker one frame below the threshold.
        target_frames = max(1, min(self.PREBUFFER_FRAMES, self.session.frame_buffer.capacity))
        return max(
            self.PREBUFFER_US,
            (target_frames + 1) * max(1, int(self.session.frame_duration_us)),
        )

    def _wait_until_bufferable(self, frame_time_us: int) -> bool:
        while not self.session.stop_event.is_set():
            if not self.session.clock.started.is_set():
                if frame_time_us <= self._startup_prebuffer_limit_us():
                    return True
                self.session.clock.started.wait(timeout=0.02)
                continue
            if (
                frame_time_us
                <= self.session.clock.position_us + self.MAX_BUFFER_AHEAD_US
            ):
                return True
            time.sleep(0.008)
        return False


class AudioWorkerSignals(QObject):
    primed = Signal(int)
    finished = Signal(int)
    error = Signal(int, str)


class LiveAudioWorker(QRunnable):
    # Keep a small anti-click buffer, but do not make the UI wait a quarter of
    # a second after the first video frame is already available.
    PREBUFFER_MS = 40
    READ_MS = 20

    def __init__(
        self,
        service: LivePreviewService,
        project: Project,
        session: LiveSession,
    ) -> None:
        super().__init__()
        self.service = service
        self.project = project
        self.session = session
        self.signals = AudioWorkerSignals()

    # V0.13.2 : fenêtre suivante lancée quand il reste ce temps à lire.
    PREFETCH_US = 4_000_000

    def _spawn(self, start_us: int, end_us: int | None, index: int, count: int) -> dict:
        prepared = self.service.build_audio_command(
            self.project,
            start_us,
            sample_rate=self.session.audio_sample_rate,
            channel_count=self.session.audio_channel_count,
            pcm_format=self.session.audio_pcm_format,
            end_us=end_us,
        )
        opened = {"window": (start_us, end_us), "prepared": prepared, "process": None}
        if self.session.stop_event.is_set():
            return opened
        diagnostic_log(
            "audio_process_start",
            generation=self.session.generation,
            start_us=start_us,
            end_us=end_us,
            window_index=index,
            window_count=count,
            sample_rate=prepared.sample_rate,
            channel_count=prepared.channel_count,
            pcm_format=prepared.pcm_format,
            bytes_per_sample=prepared.bytes_per_sample,
            command=prepared.command,
        )
        process = self.session.registry.spawn(prepared.command)
        opened["process"] = process
        opened["stderr"] = StderrTail(process.stderr)
        return opened

    def _close(self, opened: dict | None) -> None:
        if not opened:
            return
        process = opened.get("process")
        if process is not None:
            self.session.registry.discard(process)
            if process.poll() is None:
                try:
                    process.terminate()
                except OSError:
                    pass
        prepared = opened.get("prepared")
        if prepared is not None:
            prepared.filter_script_path.unlink(missing_ok=True)

    def run(self) -> None:
        from cuvio.engines.export_engine import _audible_project
        from cuvio.services.playback_windows import playback_windows

        start_us = int(self.session.start_us)
        try:
            # V0.16.2 : le son de lecture n'ouvre plus les rushs coupés (montage
            # musique : 10 sources par fenêtre et une fenêtre toutes les ~10 s,
            # d'où des raccords audibles dans la musique). Il ne reste souvent
            # que la musique : une seule fenêtre, aucun raccord.
            self.project = _audible_project(self.project)
        except Exception as exc:  # noqa: BLE001 - lecture comme avant
            diagnostic_log("audio_audible_project_failed", level="WARNING", error=str(exc)[-300:])
        try:
            windows = playback_windows(self.project, start_us, kind="audio")
        except Exception as exc:  # noqa: BLE001 - une seule fenêtre, comme avant
            diagnostic_log("playback_windows_failed", level="WARNING", error=str(exc)[-500:])
            windows = [(start_us, self.project.timeline.duration_us)]
        count = len(windows)
        if count > 1:
            diagnostic_log("playback_windows", generation=self.session.generation,
                           kind="audio", count=count, first=list(windows[0]))
        rate = int(self.session.audio_sample_rate)
        frame_bytes = (
            int(self.session.audio_channel_count) * int(self.session.audio_bytes_per_sample)
        )
        bytes_per_second = rate * frame_bytes
        chunk_size = max(1_024, bytes_per_second * self.READ_MS // 1_000)
        prebuffer_size = bytes_per_second * self.PREBUFFER_MS // 1_000
        prefetch_bytes = self.PREFETCH_US * bytes_per_second // 1_000_000
        primed = False
        process_started = time.monotonic()
        pcm_bytes = 0
        opened = None
        prefetched = None
        process = None

        def sample_at(time_us: int) -> int:
            return round(int(time_us) * rate / 1_000_000)

        try:
            for index, (window_start, window_end) in enumerate(windows):
                if self.session.stop_event.is_set():
                    break
                last = index + 1 >= count
                wanted = (window_start, None if last else window_end)
                if prefetched is not None and prefetched.get("window") == wanted:
                    opened, prefetched = prefetched, None
                else:
                    self._close(prefetched)
                    prefetched = None
                    opened = self._spawn(*wanted, index, count)
                process = opened.get("process")
                if process is None:
                    break
                assert process.stdout is not None
                # Octets attendus de cette fenêtre (à l'échantillon près).
                expected = None if last else (
                    (sample_at(window_end) - sample_at(window_start)) * frame_bytes
                )
                window_bytes = 0
                while not self.session.stop_event.is_set():
                    size = chunk_size
                    if expected is not None:
                        size = min(size, expected - window_bytes)
                        if size <= 0:
                            break
                    chunk = process.stdout.read(size)
                    if not chunk:
                        break
                    # V0.13.5 : niveaux pour le vumètre, à l'instant timeline
                    # du morceau (le son est envoyé un peu en avance).
                    try:
                        AUDIO_LEVELS.push(
                            window_start + round(window_bytes / frame_bytes * 1_000_000 / rate),
                            pcm_levels(chunk, self.session.audio_pcm_format,
                                       self.session.audio_channel_count),
                            self.session.generation,
                        )
                    except Exception:  # noqa: BLE001 - le vumètre ne gêne jamais le son
                        pass
                    window_bytes += len(chunk)
                    pcm_bytes += len(chunk)
                    if (
                        expected is not None
                        and prefetched is None
                        and expected - window_bytes <= prefetch_bytes
                    ):
                        next_start, next_end = windows[index + 1]
                        next_wanted = (next_start, None if index + 2 >= count else next_end)
                        try:
                            prefetched = self._spawn(*next_wanted, index + 1, count)
                        except Exception as exc:  # noqa: BLE001 - relancée à son tour
                            diagnostic_log("audio_window_prefetch_failed", level="INFO",
                                           error=str(exc)[-800:])
                            prefetched = {"window": None}
                    if not self.session.audio_device.enqueue(chunk, self.session.stop_event):
                        break
                    if (
                        not primed
                        and self.session.audio_device.buffered_bytes >= prebuffer_size
                    ):
                        primed = True
                        self.signals.primed.emit(self.session.generation)
                if self.session.stop_event.is_set():
                    break
                if expected is not None and window_bytes < expected:
                    if window_bytes == 0 and process.poll() not in (None, 0):
                        self.signals.error.emit(
                            self.session.generation,
                            opened["stderr"].text()
                            or f"FFmpeg audio a retourné le code {process.poll()}.",
                        )
                        break
                    # Fenêtre un peu courte : silence jusqu'à la suivante, pour
                    # garder le son calé sur l'image.
                    missing = expected - window_bytes
                    missing -= missing % frame_bytes
                    if missing > 0:
                        self.session.audio_device.enqueue(bytes(missing), self.session.stop_event)
                        pcm_bytes += missing
                if expected is None:
                    if not primed and self.session.audio_device.buffered_bytes > 0:
                        primed = True
                        self.signals.primed.emit(self.session.generation)
                    return_code = process.wait(timeout=3)
                    if return_code != 0 and not self.session.stop_event.is_set():
                        self.signals.error.emit(
                            self.session.generation,
                            opened["stderr"].text()
                            or f"FFmpeg audio a retourné le code {return_code}.",
                        )
                self._close(opened)
                opened = None
            if not primed and self.session.audio_device.buffered_bytes > 0:
                primed = True
                self.signals.primed.emit(self.session.generation)
        except (OSError, subprocess.SubprocessError) as exc:
            if not self.session.stop_event.is_set():
                self.signals.error.emit(self.session.generation, str(exc))
        except Exception as exc:  # noqa: BLE001 - jamais d'exception hors du fil
            diagnostic_log("live_audio_worker_crash", level="ERROR",
                           error_type=type(exc).__name__, error=str(exc)[-1500:])
            if not self.session.stop_event.is_set():
                self.signals.error.emit(self.session.generation, str(exc))
        finally:
            diagnostic_log(
                "audio_process_end",
                generation=self.session.generation,
                pcm_bytes=pcm_bytes,
                windows=count,
                elapsed_ms=(time.monotonic() - process_started) * 1_000,
                stopped=self.session.stop_event.is_set(),
                return_code=(process.poll() if process is not None else None),
            )
            self._close(opened)
            self._close(prefetched)
            self.signals.finished.emit(self.session.generation)


class ProxyWorkerSignals(QObject):
    ready = Signal(str, str)
    failed = Signal(str, str)
    # V0.9.3.2 : avancement (0–100) de la création du proxy.
    progress = Signal(str, float)


class PreviewProxyWorker(QRunnable):
    def __init__(
        self,
        service: PreviewProxyService,
        media: MediaAsset,
        registry: ProcessRegistry,
        stop_event: threading.Event,
        fps_numerator: int,
        fps_denominator: int,
        ranges: list[tuple[int, int]] | None = None,
    ) -> None:
        super().__init__()
        self.service = service
        self.media = media
        # V0.10.6 : seulement ces passages (temps source, µs), ou tout.
        self.ranges = list(ranges) if ranges else None
        self.registry = registry
        self.stop_event = stop_event
        self.fps_numerator = max(1, int(fps_numerator))
        self.fps_denominator = max(1, int(fps_denominator))
        self.signals = ProxyWorkerSignals()

    STALL_SECONDS = 30.0

    def run(self) -> None:
        last_error = "Impossible de créer le proxy de lecture."
        # V0.10.5 : d'abord tout sur la carte graphique (CUDA), puis décodage
        # matériel classique, puis tout au processeur.
        started = time.monotonic()
        attempts = (
            (True, False, True),    # tout sur la carte NVIDIA
            (False, True, True),    # décodage NVIDIA, réduction processeur
            (False, False, True),   # décodage matériel automatique
            (False, False, False),  # tout au processeur
        )
        for full_gpu, cuda_decode, hardware_decode in attempts:
            if self.stop_event.is_set():
                return
            prepared = None
            process: subprocess.Popen[bytes] | None = None
            try:
                try:
                    prepared = self.service.build_command(
                        self.media,
                        hardware_decode=hardware_decode,
                        fps_numerator=self.fps_numerator,
                        fps_denominator=self.fps_denominator,
                        full_gpu=full_gpu,
                        cuda_decode=cuda_decode,
                        ranges=self.ranges,
                    )
                except RuntimeError:
                    if full_gpu or cuda_decode:
                        continue  # pas de carte NVIDIA : voie habituelle
                    raise
                diagnostic_log(
                    "proxy_process_start",
                    media_id=self.media.id,
                    source=self.media.source_path,
                    destination=str(prepared.destination),
                    hardware_decode=hardware_decode,
                    full_gpu=full_gpu,
                    cuda_decode=cuda_decode,
                    ranges=self.ranges,
                    fps=[self.fps_numerator, self.fps_denominator],
                    command=prepared.command,
                )
                command = list(prepared.command)
                command[-1:-1] = ["-progress", "pipe:1", "-nostats"]
                process = self.registry.spawn(
                    command,
                    extra_creation_flags=getattr(
                        subprocess,
                        "BELOW_NORMAL_PRIORITY_CLASS",
                        0,
                    ),
                )
                stderr_tail = StderrTail(process.stderr)
                # V0.10.9.1 : chien de garde. Une tentative qui n'avance plus
                # (aucune image pendant 30 s) est arrêtée et la suivante est
                # essayée, au lieu de rester à 0 % pour toujours.
                watch = {"last": time.monotonic(), "stalled": False}

                def _watchdog(proc=process, state=watch) -> None:
                    while proc.poll() is None and not self.stop_event.is_set():
                        if time.monotonic() - state["last"] > self.STALL_SECONDS:
                            state["stalled"] = True
                            try:
                                proc.kill()
                            except OSError:
                                pass
                            return
                        time.sleep(0.5)

                threading.Thread(target=_watchdog, daemon=True).start()
                duration_us = max(1, int(self.media.duration_us))
                if self.ranges:
                    duration_us = max(1, sum(b - a for a, b in self.ranges))
                fps = self.fps_numerator / self.fps_denominator
                last_percent = -1.0
                assert process.stdout is not None
                for raw in process.stdout:
                    line = raw.decode("utf-8", errors="replace").strip()
                    # Avancement au nombre d'images (les passages gardent
                    # leurs temps d'origine : out_time ne veut rien dire).
                    if not line.startswith("frame="):
                        continue
                    try:
                        frames_done = int(line.partition("=")[2])
                    except ValueError:
                        continue
                    if frames_done > watch.get("frames", -1):
                        watch["frames"] = frames_done
                        watch["last"] = time.monotonic()
                    done_us = frames_done / fps * 1_000_000
                    percent = max(0.0, min(99.0, done_us * 100.0 / duration_us))
                    if percent - last_percent >= 1.0:
                        last_percent = percent
                        self.signals.progress.emit(self.media.id, percent)
                process.wait()
                stderr = stderr_tail.text().encode("utf-8")
                if self.stop_event.is_set():
                    prepared.temporary.unlink(missing_ok=True)
                    return
                if (
                    process.returncode == 0
                    and prepared.temporary.is_file()
                    and prepared.temporary.stat().st_size > 1_024
                ):
                    prepared.temporary.replace(prepared.destination)
                    if self.ranges:
                        self.service.register_range_proxy(
                            self.media, self.fps_numerator, self.fps_denominator,
                            self.ranges, prepared.destination,
                        )
                    self.signals.ready.emit(
                        self.media.id,
                        str(prepared.destination),
                    )
                    diagnostic_log(
                        "proxy_process_complete",
                        media_id=self.media.id,
                        destination=str(prepared.destination),
                        size_bytes=prepared.destination.stat().st_size,
                        full_gpu=full_gpu,
                        ranges=self.ranges,
                        elapsed_s=round(time.monotonic() - started, 1),
                        media_duration_s=round(self.media.duration_us / 1_000_000, 1),
                    )
                    diagnostic_log(
                        "proxy_cache_maintenance",
                        **self.service.maintain_cache(),
                    )
                    return
                last_error = stderr.decode(
                    "utf-8",
                    errors="replace",
                ).strip() or last_error
                if watch["stalled"]:
                    last_error = "Préparation bloquée (aucune image en 30 s)."
                    diagnostic_log(
                        "proxy_attempt_stalled", level="WARNING", media_id=self.media.id,
                        full_gpu=full_gpu, cuda_decode=cuda_decode,
                        hardware_decode=hardware_decode, codec=self.media.video_codec,
                    )
                if full_gpu or cuda_decode:
                    diagnostic_log(
                        "proxy_gpu_attempt_failed", level="INFO", full_gpu=full_gpu,
                        media_id=self.media.id, error=last_error[-300:],
                    )
            except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                last_error = str(exc)
            finally:
                if process is not None:
                    self.registry.discard(process)
                    if process.poll() is None:
                        try:
                            process.terminate()
                        except OSError:
                            pass
                if prepared is not None:
                    prepared.temporary.unlink(missing_ok=True)
        if not self.stop_event.is_set():
            diagnostic_log(
                "proxy_process_failed",
                level="ERROR",
                media_id=self.media.id,
                error=last_error,
            )
            self.signals.failed.emit(self.media.id, last_error)


class StillFrameSignals(QObject):
    # génération, image, largeur, hauteur, position, signature (V0.11.1)
    frame = Signal(int, object, int, int, object, str)
    error = Signal(int, str)


class StillFrameWorker(QRunnable):
    def __init__(
        self,
        service: LivePreviewService,
        project: Project,
        position_us: int,
        generation: int,
        registry: ProcessRegistry,
        cancel_event: threading.Event,
        source_overrides: dict[str, str] | None = None,
    ) -> None:
        super().__init__()
        self.service = service
        self.project = project
        self.position_us = position_us
        self.generation = generation
        self.registry = registry
        self.cancel_event = cancel_event
        self.source_overrides = dict(source_overrides or {})
        self.signals = StillFrameSignals()
        self.signature = ""

    def run(self) -> None:
        with leased_sources(self.source_overrides) as sources:
            self.source_overrides = sources
            self._run_with_sources()

    def _run_with_sources(self) -> None:
        if self.cancel_event.is_set():
            return
        prepared = None
        process: subprocess.Popen[bytes] | None = None
        try:
            # V0.11.4 : un original lourd (4K sans proxy) est décodé et réduit
            # par la carte graphique, comme à la lecture : l'image arrivait en
            # 2 à 24 s au processeur. En cas d'échec, nouvel essai sans la carte.
            for gpu_scale in (True, False):
                prepared = self.service.build_video_command(
                    self.project,
                    self.position_us,
                    hardware_decode=False,
                    single_frame=True,
                    source_overrides=self.source_overrides,
                    cancel_event=self.cancel_event,
                    pixel_format="rgba",
                    prepare_package_bridges=False,
                    use_cached_package_bridges=True,
                    gpu_scale=gpu_scale,
                )
                if self.cancel_event.is_set():
                    return
                used_gpu = "-hwaccel_output_format" in prepared.command
                process = self.registry.spawn(prepared.command)
                if self.cancel_event.is_set():
                    process.terminate()
                stdout, stderr = process.communicate(timeout=20)
                if self.cancel_event.is_set():
                    return
                if used_gpu and (process.returncode != 0 or len(stdout) != prepared.frame_size):
                    diagnostic_log(
                        "still_frame_gpu_retry", level="INFO",
                        error=stderr.decode("utf-8", "replace")[-600:],
                    )
                    self.registry.discard(process)
                    prepared.filter_script_path.unlink(missing_ok=True)
                    process = None
                    continue
                break
            if process.returncode == 0 and len(stdout) == prepared.frame_size:
                self.signals.frame.emit(
                    self.generation,
                    stdout,
                    prepared.width,
                    prepared.height,
                    int(self.position_us),
                    self.signature,
                )
            else:
                self.signals.error.emit(
                    self.generation,
                    stderr.decode("utf-8", errors="replace").strip()
                    or "Impossible de produire l’image de prévisualisation.",
                )
        except Exception as exc:
            # V0.9.3 : une image annulée parce que la lecture démarre n'est pas
            # une erreur (elle polluait la section ERREURS du diagnostic).
            diagnostic_log(
                "still_frame_prepare_or_render_failed",
                level="INFO" if self.cancel_event.is_set() else "ERROR",
                generation=self.generation,
                position_us=self.position_us,
                error_type=type(exc).__name__,
                error=str(exc)[-4000:],
            )
            if not self.cancel_event.is_set():
                self.signals.error.emit(self.generation, str(exc))
        finally:
            if process is not None:
                self.registry.discard(process)
                if process.poll() is None:
                    try:
                        process.terminate()
                        process.wait(timeout=0.8)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=0.8)
                    except OSError:
                        pass
            if prepared is not None:
                prepared.filter_script_path.unlink(missing_ok=True)


class FrameBurstSignals(QObject):
    progress = Signal(object)  # position de l'image rangée
    done = Signal(int, float, bool)  # images, durée (ms), annulée


class FrameBurstWorker(QRunnable):
    """Calcule une suite d'images autour de la tête de lecture (V0.11.1).

    Un seul passage FFmpeg produit toutes les images d'une fenêtre (comme
    la lecture) ; elles sont rangées dans la mémoire d'images fixes.
    """

    def __init__(
        self,
        service: LivePreviewService,
        project: Project,
        positions: list[int],
        signature: str,
        memory,
        registry: ProcessRegistry,
        cancel_event: threading.Event,
        source_overrides: dict[str, str] | None = None,
        *,
        singles: bool = False,
    ) -> None:
        super().__init__()
        self.service = service
        self.project = project
        self.singles = bool(singles)
        self.positions = [int(value) for value in positions]
        self.signature = signature
        self.memory = memory
        self.registry = registry
        self.cancel_event = cancel_event
        self.source_overrides = dict(source_overrides or {})
        self.signals = FrameBurstSignals()
        self.process: subprocess.Popen[bytes] | None = None
        self.current_us = -1

    @property
    def first_us(self) -> int:
        return min(self.positions) if self.positions else 0

    @property
    def last_us(self) -> int:
        return max(self.positions) if self.positions else -1

    def cancel(self) -> None:
        self.cancel_event.set()
        process = self.process
        if process is not None and process.poll() is None:
            try:
                process.terminate()
            except OSError:
                pass

    def run(self) -> None:
        with leased_sources(self.source_overrides) as sources:
            self.source_overrides = sources
            self._run_with_sources()

    def _run_singles(self) -> int:
        """Images une à une (même calcul que l'image fixe, donc identiques)."""

        stored = 0
        for position in self.positions:
            if self.cancel_event.is_set():
                break
            self.current_us = position
            prepared = self.service.build_video_command(
                self.project,
                position,
                hardware_decode=False,
                single_frame=True,
                source_overrides=self.source_overrides,
                cancel_event=self.cancel_event,
                pixel_format="rgba",
                prepare_package_bridges=False,
                use_cached_package_bridges=True,
                gpu_scale=True,  # V0.11.4 : comme l'image fixe
            )
            try:
                if self.cancel_event.is_set():
                    break
                self.process = self.registry.spawn(prepared.command)
                if self.cancel_event.is_set():
                    self.cancel()
                stdout, _stderr = self.process.communicate(timeout=20)
                self.registry.discard(self.process)
                if self.cancel_event.is_set() or len(stdout) != prepared.frame_size:
                    break
                self.memory.put(self.signature, position, stdout, prepared.width, prepared.height)
                stored += 1
                self.signals.progress.emit(position)
            finally:
                prepared.filter_script_path.unlink(missing_ok=True)
        return stored

    def _run_with_sources(self) -> None:
        started = time.monotonic()
        stored = 0
        prepared = None
        try:
            if self.cancel_event.is_set() or not self.positions:
                return
            if self.singles:
                stored = self._run_singles()
                return
            frame_us = max(1, self.positions[1] - self.positions[0]) if len(self.positions) > 1 else 1
            prepared = self.service.build_video_command(
                self.project,
                self.first_us,
                hardware_decode=False,
                gpu_scale=True,  # V0.11.4 : comme l'image fixe
                end_us=self.last_us + frame_us,
                source_overrides=self.source_overrides,
                cancel_event=self.cancel_event,
                pixel_format="rgba",
                prepare_package_bridges=False,
                use_cached_package_bridges=True,
            )
            if self.cancel_event.is_set():
                return
            self.process = self.registry.spawn(prepared.command)
            if self.cancel_event.is_set():
                self.cancel()
            assert self.process.stdout is not None
            for position in self.positions:
                if self.cancel_event.is_set():
                    break
                data = _read_exact(self.process.stdout, prepared.frame_size)
                if len(data) != prepared.frame_size:
                    break
                self.memory.put(self.signature, position, data, prepared.width, prepared.height)
                stored += 1
                self.signals.progress.emit(position)
        except Exception as exc:  # noqa: BLE001 - préparation facultative
            diagnostic_log(
                "frame_burst_failed",
                level="INFO",
                error_type=type(exc).__name__,
                error=str(exc)[-1000:],
            )
        finally:
            process = self.process
            if process is not None:
                self.registry.discard(process)
                if process.poll() is None:
                    try:
                        process.terminate()
                        process.wait(timeout=0.8)
                    except subprocess.TimeoutExpired:
                        process.kill()
                    except OSError:
                        pass
            if prepared is not None:
                prepared.filter_script_path.unlink(missing_ok=True)
            self.signals.done.emit(
                stored, (time.monotonic() - started) * 1_000.0, self.cancel_event.is_set()
            )


class RenderSegmentsSignals(QObject):
    planned = Signal(str, int, str)  # empreinte globale, morceau, empreinte du morceau
    rendered = Signal(int, float, int)  # morceau, durée (ms), taille
    done = Signal(str, int, float, bool)  # empreinte globale, rendus, durée, annulé


class RenderSegmentsWorker(QRunnable):
    """Rendu d'aperçu des morceaux autour de la tête de lecture (V0.11.2)."""

    BELOW_NORMAL_PRIORITY = 0x00004000 if os.name == "nt" else 0

    def __init__(
        self,
        service: LivePreviewService,
        project: Project,
        global_signature: str,
        indices: list[int],
        cache,
        registry: ProcessRegistry,
        cancel_event: threading.Event,
        source_overrides: dict[str, str] | None = None,
        *,
        hardware_decode: bool = False,
    ) -> None:
        super().__init__()
        self.service = service
        self.project = project
        self.global_signature = global_signature
        self.indices = list(indices)
        self.cache = cache
        self.registry = registry
        self.cancel_event = cancel_event
        self.source_overrides = dict(source_overrides or {})
        self.hardware_decode = bool(hardware_decode)
        self.signals = RenderSegmentsSignals()
        self.process: subprocess.Popen[bytes] | None = None

    def cancel(self) -> None:
        self.cancel_event.set()
        process = self.process
        if process is not None and process.poll() is None:
            try:
                process.terminate()
            except OSError:
                pass

    def run(self) -> None:
        with leased_sources(self.source_overrides) as sources:
            self.source_overrides = sources
            self._run_with_sources()

    def _run_with_sources(self) -> None:
        from cuvio.services.render_cache import (
            file_output_command,
            segment_at,
            segment_signature,
        )

        started = time.monotonic()
        rendered = 0
        settings = self.project.settings
        try:
            self.cache.root.mkdir(parents=True, exist_ok=True)
            ffmpeg = self.service.tools.ffmpeg
            encoder = self.cache.encoder_arguments(ffmpeg)
            for index in self.indices:
                if self.cancel_event.is_set():
                    break
                segment = segment_at(
                    index, self.project.timeline.duration_us,
                    settings.fps_numerator, settings.fps_denominator,
                )
                if segment is None:
                    continue
                signature = segment_signature(
                    self.service, self.project, segment, self.source_overrides
                )
                if self.cache.has(signature):
                    self.cache.touch(signature)
                    self.signals.planned.emit(self.global_signature, index, signature)
                    continue
                if self.cancel_event.is_set():
                    break
                segment_started = time.monotonic()
                prepared = self.service.build_video_command(
                    self.project,
                    segment.start_us,
                    hardware_decode=self.hardware_decode,
                    end_us=segment.end_us,
                    source_overrides=self.source_overrides,
                    cancel_event=self.cancel_event,
                    pixel_format="rgba",
                    prepare_package_bridges=False,
                    use_cached_package_bridges=True,
                    gpu_scale=self.hardware_decode,
                )
                destination = self.cache.path(signature)
                temporary = destination.with_name(f"{destination.stem}.{os.getpid()}.tmp.mkv")
                try:
                    command = file_output_command(
                        prepared.command, encoder, segment.frame_count, temporary
                    )
                    self.process = self.registry.spawn(
                        command, extra_creation_flags=self.BELOW_NORMAL_PRIORITY
                    )
                    if self.cancel_event.is_set():
                        self.cancel()
                    _stdout, stderr = self.process.communicate(timeout=600)
                    self.registry.discard(self.process)
                    if self.cancel_event.is_set():
                        break
                    if self.process.returncode != 0 or not temporary.is_file():
                        diagnostic_log(
                            "render_segment_failed", level="INFO", segment=index,
                            error=stderr.decode("utf-8", "replace")[-1500:],
                        )
                        continue
                    if _count_frames(self.service.tools.ffprobe, temporary) != segment.frame_count:
                        diagnostic_log("render_segment_short", level="INFO", segment=index)
                        continue
                    os.replace(temporary, destination)
                finally:
                    temporary.unlink(missing_ok=True)
                    prepared.filter_script_path.unlink(missing_ok=True)
                rendered += 1
                self.signals.planned.emit(self.global_signature, index, signature)
                self.signals.rendered.emit(
                    index,
                    (time.monotonic() - segment_started) * 1_000.0,
                    destination.stat().st_size if destination.exists() else 0,
                )
            self.cache.trim()
        except Exception as exc:  # noqa: BLE001 - rendu facultatif
            diagnostic_log(
                "render_cache_failed", level="INFO",
                error_type=type(exc).__name__, error=str(exc)[-1500:],
            )
        finally:
            process = self.process
            if process is not None and process.poll() is None:
                try:
                    process.kill()
                except OSError:
                    pass
            self.signals.done.emit(
                self.global_signature, rendered,
                (time.monotonic() - started) * 1_000.0, self.cancel_event.is_set(),
            )


def _count_frames(ffprobe: str | None, path: Path) -> int:
    if not ffprobe:
        return -1
    try:
        result = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "v:0", "-count_packets",
             "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", str(path)],
            capture_output=True, timeout=30, check=False,
            creationflags=HIDDEN_PROCESS_FLAGS,
        )
        return int(result.stdout.decode("ascii", "replace").strip() or -1)
    except (OSError, subprocess.SubprocessError, ValueError):
        return -1


class LivePlaybackEngine(QObject):
    """Direct FFmpeg playback without QMediaPlayer or timeline pre-render."""

    # One FFmpeg video stream now covers the remaining timeline. The old 12 s
    # overlapping windows complicated PTS ordering and could launch transition
    # preparation while another window was already playing. A bounded frame
    # queue still limits memory, so there is no reason to restart the decoder
    # every 12 seconds.
    VIDEO_WINDOW_US = 86_400_000_000
    VIDEO_PRELOAD_US = 0
    PRESENTATION_WATCHDOG_RETRY_MS = 20
    UI_TICK_INTERVAL_MS = 80

    timelinePositionChanged = Signal(object)
    durationChanged = Signal(object)
    playingChanged = Signal(bool)
    errorOccurred = Signal(str)
    statusMessage = Signal(str)
    previewStatusChanged = Signal(str)
    proxyProgressChanged = Signal(float)
    # V0.9.3.2 : lecture demandée, en attente de la première image.
    loadingChanged = Signal(bool)
    frameReady = Signal(object, int, int, object)
    activeClipChanged = Signal(object)
    videoClipChanged = Signal(int, object)
    # V0.15.2 : sortie audio préparée dans un fil (objet, choix, durée en ms).
    _audioWarmed = Signal(object, object, float)
    _audioRefreshed = Signal(object, object, float)    # V0.19.5

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        preview_service: LivePreviewService | None = None,
        proxy_service: PreviewProxyService | None = None,
    ) -> None:
        super().__init__(parent)
        self.project: Project | None = None
        self._timeline_index: TimelineIndex | None = None
        self._service = preview_service or LivePreviewService()
        self._proxy_service = (
            proxy_service
            if proxy_service is not None
            else (PreviewProxyService() if preview_service is None else None)
        )
        self._timeline_position_us = 0
        self._play_requested = False
        self._session: LiveSession | None = None
        self._generation = 0
        self._active_clip_id: str | None = None
        self._video_clip_ids: dict[int, str | None] = {}
        self._shutting_down = False
        self._sessions: dict[int, LiveSession] = {}
        self._video_window_end_us = 0
        self._cached_audio_output = None
        self._cached_audio_choices: dict[int, AudioOutputChoice] = {}
        self._keepalive_sink: QAudioSink | None = None
        self._keepalive_device: SilenceDevice | None = None
        # V0.14.6 : suivi du périphérique de sortie (casque, enceintes…).
        self._media_devices: QMediaDevices | None = None
        # V0.23 : à l'arrêt, la lecture est préparée en avance (pré-armement)
        self._arm_timer = QTimer(self)
        self._arm_timer.setSingleShot(True)
        self._arm_timer.setInterval(450)
        self._arm_timer.timeout.connect(self._arm_session)
        self._arm_enabled = os.environ.get("CUVIO_NO_PREARM", "") != "1"
        self._audio_reset_timer = QTimer(self)
        self._audio_reset_timer.setSingleShot(True)
        self._audio_reset_timer.setInterval(350)
        self._audio_reset_timer.timeout.connect(self.reset_audio_output)
        # V0.15.2 : si les signaux de Windows n'arrivent pas (sortie préparée
        # dans un autre fil), on compare la sortie par défaut toutes les 5 s.
        self._audio_poll_timer = QTimer(self)
        self._audio_poll_timer.setInterval(5_000)
        self._audio_poll_timer.timeout.connect(self._poll_audio_output)
        self._audio_warm_thread: threading.Thread | None = None
        self._audioWarmed.connect(self._finish_audio_warm, Qt.ConnectionType.QueuedConnection)
        self._audio_refresh_thread: QRunnable | None = None
        self._audio_refresh_again = False
        self._audioRefreshed.connect(self._finish_audio_refresh, Qt.ConnectionType.QueuedConnection)

        self._stream_pool = QThreadPool(self)
        self._stream_pool.setMaxThreadCount(3)
        self._frame_pool = QThreadPool(self)
        self._frame_pool.setMaxThreadCount(1)
        self._frame_registry = ProcessRegistry()
        self._decoder_barriers: list[threading.Event] = []
        self._frame_cancel_event = threading.Event()
        self._proxy_pool = QThreadPool(self)
        self._proxy_pool.setMaxThreadCount(1)
        self._proxy_registry = ProcessRegistry()
        self._proxy_stop_event = threading.Event()
        self._proxy_pending: set[str] = set()
        self._proxy_progress: dict[str, float] = {}
        self._proxy_paths: dict[str, str] = {}

        self._audio_output_latency_us = _configured_audio_output_latency_us()
        self._tick_timer = QTimer(self)
        self._tick_timer.setTimerType(Qt.TimerType.PreciseTimer)
        # The old 33 ms UI tick repainted the complete timeline, inspector,
        # slider and subtitle state at video-frame frequency while the monitor
        # had its own timer. Throttle non-video UI work so the presenter owns
        # the frame budget.
        self._tick_timer.setInterval(self.UI_TICK_INTERVAL_MS)
        self._tick_timer.timeout.connect(self._tick)
        self._tick_timer.start()
        self._timer_resolution = TimerResolution(1)
        # V0.11.1 : images fixes en mémoire et rafale autour de la tête.
        self._frame_memory = FrameMemory()
        self._still_inflight = False
        self._still_dirty = False
        self._still_generation: int | None = None
        self._awaiting_burst = False
        self._burst_worker: FrameBurstWorker | None = None
        self._burst_request = None
        self._seek_stats: list[tuple[float, bool]] = []
        self._scrub_moves = 0
        self._burst_stats: list[tuple[int, float, bool]] = []
        self._burst_timer = QTimer(self)
        self._burst_timer.setSingleShot(True)
        self._burst_timer.timeout.connect(self._start_frame_burst)
        # V0.11.2 : rendu d'aperçu par morceaux, à l'arrêt.
        from cuvio.services.render_cache import RenderCache

        self._render_cache = RenderCache()
        self._segment_plans: dict[str, dict[int, str]] = {}
        self._render_worker: RenderSegmentsWorker | None = None
        self._render_pool = QThreadPool(self)
        self._render_pool.setMaxThreadCount(1)
        self._render_registry = ProcessRegistry()
        self._render_stats: list[tuple[int, float, int]] = []
        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.timeout.connect(self._start_render_cache)
        self._presentation_timer = QTimer(self)
        self._presentation_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._presentation_timer.setSingleShot(True)
        self._presentation_timer.timeout.connect(self._present_due_frame)
        # Initialise the Windows multimedia device while the editor is idle,
        # instead of charging its one-off 3-6 s cost to the first Space press.
        # V0.15.3 : CUVIO_AUDIO_EN_FOND=0 revient au réveil dans l'interface.
        background = os.environ.get("CUVIO_AUDIO_EN_FOND", "1").strip() != "0"
        QTimer.singleShot(0, lambda: self._warm_audio_output(background=background))

    def _warm_audio_output(self, *, background: bool = False) -> None:
        if self._shutting_down or self._cached_audio_output is not None:
            return
        # V0.11.2 : test de la carte NVIDIA en arrière-plan (première lecture
        # d'un original 4K sans attente).
        probe = getattr(self._service, "gpu_scale_available", None)
        if probe is not None and not getattr(self, "_gpu_probe_started", False):
            self._gpu_probe_started = True
            threading.Thread(target=probe, name="CuvioCudaProbe", daemon=True).start()
        if background:
            # V0.15.2 : le premier appel à Qt Multimedia coûte 8 à 19 s sous
            # Windows (chez Clément) : il se fait dans un fil, l'interface reste libre.
            if self._audio_warm_thread is not None:
                return

            def work() -> None:
                started = time.monotonic()
                try:
                    with _AUDIO_DEVICE_LOCK:
                        output = QMediaDevices.defaultAudioOutput()
                        choice = _select_audio_output_format(output, 48_000)
                except Exception as exc:  # noqa: BLE001 - repli : démarrage normal
                    diagnostic_log("audio_output_warmup_failed", level="WARNING", message=str(exc))
                    return
                try:
                    self._audioWarmed.emit(output, choice, (time.monotonic() - started) * 1_000)
                except RuntimeError:
                    pass

            self._audio_warm_thread = threading.Thread(
                target=work, name="CuvioAudioWarm", daemon=True)
            self._audio_warm_thread.start()
            return
        started = time.monotonic()
        try:
            with _AUDIO_DEVICE_LOCK:
                output = QMediaDevices.defaultAudioOutput()
                choice = _select_audio_output_format(output, 48_000)
        except (RuntimeError, TypeError, ValueError) as exc:
            diagnostic_log("audio_output_warmup_failed", level="WARNING", message=str(exc))
            return
        self._finish_audio_warm(output, choice, (time.monotonic() - started) * 1_000)

    def _finish_audio_warm(self, output, choice, elapsed_ms: float) -> None:
        self._audio_warm_thread = None
        if self._shutting_down:
            return
        if self._cached_audio_output is None:
            self._cached_audio_output = output
            if choice is not None:
                self._cached_audio_choices[48_000] = choice
        self._watch_audio_outputs()
        # V0.16.2 : plus de sondage toutes les 5 s. Chez Clément, chaque
        # interrogation de Windows après un changement de périphérique coûte
        # 12 à 15 s et se fait dans le fil de l'interface (gel complet).
        diagnostic_log(
            "audio_output_warmed",
            elapsed_ms=elapsed_ms,
            compatible=choice is not None,
        )
        if choice is not None:
            QTimer.singleShot(AUDIO_KEEPALIVE_DELAY_MS, self._start_audio_keepalive)

    def _poll_audio_output(self) -> None:
        """Sortie par défaut changée sans signal de Windows : on rebranche."""

        if self._shutting_down or self._cached_audio_output is None:
            return
        if not _AUDIO_DEVICE_LOCK.acquire(blocking=False):
            return
        started = time.monotonic()
        try:
            current = QMediaDevices.defaultAudioOutput()
            changed = bytes(current.id()) != bytes(self._cached_audio_output.id())
        except (RuntimeError, TypeError):
            return
        finally:
            _AUDIO_DEVICE_LOCK.release()
        took = (time.monotonic() - started) * 1_000
        if took > 80 and self._audio_poll_timer.interval() < 30_000:
            # Windows met du temps à répondre : on regarde moins souvent.
            self._audio_poll_timer.setInterval(self._audio_poll_timer.interval() * 2)
            diagnostic_log("audio_poll_slow", level="WARNING", ms=round(took))
        if changed:
            diagnostic_log("audio_output_poll_changed")
            self._audio_reset_timer.start()

    def _watch_audio_outputs(self) -> None:
        """Écoute les changements de sortie audio de Windows (V0.14.6).

        Avant, la sortie choisie au démarrage restait en mémoire : après un
        passage enceintes → casque, plus aucun son jusqu'au redémarrage.
        """

        if self._media_devices is not None or self._shutting_down:
            return
        try:
            devices = QMediaDevices(self)
            devices.audioOutputsChanged.connect(self._audio_outputs_changed)
        except (RuntimeError, TypeError) as exc:
            diagnostic_log("audio_output_watch_failed", level="WARNING", message=str(exc))
            return
        self._media_devices = devices

    def _audio_outputs_changed(self) -> None:
        """V0.16.2 : la liste des sorties a changé. Si rien ne joue, on note
        seulement que la sortie est à revoir : elle sera relue au prochain
        Lecture (avec un message), pas tout de suite (gel de 15 s en plein
        montage chez Clément, SteelSeries Sonar annonçant des changements)."""

        if self._shutting_down:
            return
        if self._play_requested:
            self._audio_reset_timer.start()
            return
        # V0.19.5 : la sortie est relue tout de suite, dans un fil. Avant, elle
        # l'était au Lecture suivant, dans le fil de l'interface : gel de 5 à 11 s
        # au premier ▶ (Windows annonce souvent des changements, SteelSeries Sonar).
        if self._refresh_audio_output_background():
            diagnostic_log("audio_output_marked_stale", background=True)
            return
        self._audio_output_stale = True
        diagnostic_log("audio_output_marked_stale")

    def _refresh_audio_output_background(self) -> bool:
        """Relit la sortie par défaut de Windows dans un fil ; False si impossible
        (sortie pas encore réveillée : le réveil normal s'en charge)."""

        if self._shutting_down or self._cached_audio_output is None:
            return False
        if self._audio_refresh_thread is not None:
            self._audio_refresh_again = True
            return True

        def work() -> None:
            started = time.monotonic()
            try:
                with _AUDIO_DEVICE_LOCK:
                    output = QMediaDevices.defaultAudioOutput()
                    choice = _select_audio_output_format(output, 48_000)
            except Exception as exc:  # noqa: BLE001 - repli : relu au prochain Lecture
                diagnostic_log("audio_output_refresh_failed", level="WARNING", message=str(exc))
                output, choice = None, None
            try:
                self._audioRefreshed.emit(output, choice, (time.monotonic() - started) * 1_000)
            except RuntimeError:
                pass

        self._audio_refresh_again = False
        # Thread.start() attend que le nouveau fil Python ait démarré.
        # Le pool Qt rend la main sans cette attente, même dans une boîte
        # de dialogue Windows. La requête reste occupée jusqu'au signal Qt.
        self._audio_refresh_thread = QRunnable.create(work)
        QThreadPool.globalInstance().start(self._audio_refresh_thread, 1)
        return True

    def _finish_audio_refresh(self, output, choice, elapsed_ms: float) -> None:
        self._audio_refresh_thread = None
        if self._shutting_down:
            return
        if output is None:
            self._audio_output_stale = True           # relu au prochain Lecture
            return
        old = self._cached_audio_output
        try:
            changed = old is None or bytes(output.id()) != bytes(old.id())
        except (RuntimeError, TypeError, AttributeError):
            changed = True
        if changed:
            if self._play_requested:
                self._audio_reset_timer.start()
            else:
                self._stop_audio_keepalive()
                self._cached_audio_output = output
                self._cached_audio_choices.clear()
                if choice is not None:
                    self._cached_audio_choices[48_000] = choice
                    QTimer.singleShot(AUDIO_KEEPALIVE_DELAY_MS, self._start_audio_keepalive)
        diagnostic_log("audio_output_refreshed_background", elapsed_ms=round(elapsed_ms),
                       changed=bool(changed),
                       device=output.description() if hasattr(output, "description") else "")
        if self._audio_refresh_again:
            self._refresh_audio_output_background()

    def _audio_sink_state_changed(self, generation: int, sink: QAudioSink) -> None:
        """Une sortie qui disparaît en pleine lecture : on rebranche."""

        try:
            error = sink.error()
        except RuntimeError:
            return
        if error in (QAudio.Error.OpenError, QAudio.Error.IOError, QAudio.Error.FatalError):
            if self._current_session(generation) is not None:
                diagnostic_log("audio_sink_error", level="WARNING", error=str(error))
                self._audio_reset_timer.start()

    def reset_audio_output(self) -> None:
        """Oublie la sortie mémorisée et reprend sur la sortie par défaut."""

        if self._shutting_down:
            return
        was_playing = bool(self._play_requested)
        old = self._cached_audio_output
        self._stop_audio_keepalive()
        self._cached_audio_output = None
        self._cached_audio_choices.clear()
        if was_playing:
            self._update_position_from_audio()
            self._new_generation()
        self._warm_audio_output()
        new = self._cached_audio_output
        diagnostic_log(
            "audio_output_changed",
            previous=old.description() if old is not None else "",
            current=new.description() if new is not None else "",
            resumed=was_playing,
        )
        if was_playing and self.project is not None:
            self._play_requested = True
            self.loadingChanged.emit(True)
            self._start_live_session("audio_device")

    def _start_audio_keepalive(self) -> None:
        """Un flux de silence, muet, qui empêche Windows d'endormir la sortie."""

        if (
            self._shutting_down
            or self._keepalive_sink is not None
            or os.environ.get("CUVIO_AUDIO_KEEPALIVE", "1").strip() in ("0", "false", "non")
        ):
            return
        output = self._cached_audio_output
        choice = self._cached_audio_choices.get(48_000)
        if output is None or choice is None:
            return
        started = time.monotonic()
        try:
            device = SilenceDevice(self)
            sink = QAudioSink(output, choice.qt_format, self)
            bytes_per_second = choice.sample_rate * choice.channel_count * choice.bytes_per_sample
            # V0.17.3 : ~0,15 s de tampon (au lieu d'1 s) pour que l'écoute
            # d'un son parte vite ; le silence reste muet (que des zéros).
            sink.setBufferSize(max(4096, bytes_per_second * 3 // 20))
            sink.setVolume(1.0)
            sink.start(device)
        except (RuntimeError, TypeError, ValueError) as exc:
            diagnostic_log("audio_keepalive_failed", level="WARNING", message=str(exc))
            return
        self._keepalive_sink = sink
        self._keepalive_device = device
        diagnostic_log(
            "audio_keepalive_started",
            elapsed_ms=round((time.monotonic() - started) * 1_000, 1),
            device=output.description(),
        )

    def _stop_audio_keepalive(self) -> None:
        sink, self._keepalive_sink = self._keepalive_sink, None
        device, self._keepalive_device = self._keepalive_device, None
        if sink is not None:
            try:
                sink.stop()
            except RuntimeError:
                pass
            sink.deleteLater()
        if device is not None:
            device.deleteLater()

    @property
    def timeline_position_us(self) -> int:
        return self._timeline_position_us

    @property
    def is_playing(self) -> bool:
        return bool(self._play_requested and self._session and self._session.started)

    @property
    def active_clip_id(self) -> str | None:
        return self._active_clip_id

    def video_clip_id(self, track: int) -> str | None:
        if not self.project:
            return None
        if self._timeline_index is None:
            self._timeline_index = TimelineIndex(self.project.timeline)
        clip = self._timeline_index.video_clip_at(
            self._timeline_position_us,
            int(track),
        )
        return clip.id if clip is not None else None

    def set_playback_resolution(self, divisor: int | None) -> None:
        """Change monitor resolution without changing export or proxy files."""

        if self._shutting_down:
            return
        try:
            changed = self._service.set_resolution_divisor(divisor)
        except (TypeError, ValueError) as exc:
            self.statusMessage.emit(str(exc))
            return
        if not changed:
            return
        was_playing = self._play_requested
        if was_playing:
            self._update_position_from_audio()
        self._new_generation()
        self._play_requested = bool(was_playing)
        self.playingChanged.emit(False)
        if self.project is None:
            return
        settings = self._service.preview_settings(self.project)
        diagnostic_log(
            "playback_resolution_changed",
            mode=self._preview_quality_label(),
            divisor=getattr(self._service, "resolution_divisor", None),
            output=[settings.width, settings.height],
            proxy_compatible=self._proxies_match_preview_resolution(),
            position_us=self._timeline_position_us,
            resumed=was_playing,
        )
        self.statusMessage.emit(
            "Qualité de lecture : "
            f"{self._preview_quality_label()} ({settings.width}×{settings.height})."
        )
        if was_playing:
            self._start_live_session("resolution_change")
        else:
            self._render_still_frame()

    def _render_project_dict(self) -> dict:
        """Le projet tel que FFmpeg le reçoit : sans les clips dont le fichier a
        disparu (V0.14.3 ; le lecteur dessine la mire « hors ligne » par-dessus)."""

        now = time.monotonic()
        if now - getattr(self, "_offline_checked_at", 0.0) > 1.0:
            # Un stat par média : pas plus d'une fois par seconde (disque réseau).
            self._offline_media = offline_media_ids(self.project)
            self._offline_checked_at = now
        data = strip_offline_clips(self.project.to_dict(include_sequences=False), self._offline_media)
        if "markers" in data:
            # V0.14.4 : les marqueurs ne changent rien à l'image : un marqueur
            # posé ne doit pas relancer les rendus.
            data = dict(data)
            data.pop("markers", None)
            data["required_features"] = [
                f for f in data.get("required_features", []) if f != "markers_v1"]
        return data

    @property
    def offline_media(self) -> set[str]:
        return set(getattr(self, "_offline_media", set()))

    def set_project(self, project: Project) -> None:
        if self._shutting_down:
            return
        self._new_generation()
        self.project = project
        self._offline_media = offline_media_ids(project)
        self._offline_checked_at = time.monotonic()
        self._timeline_index = TimelineIndex(project.timeline)
        self._video_clip_ids = {track: None for track in project.timeline.video_track_ids}
        self._proxy_paths.clear()
        self._timeline_position_us = 0
        self._play_requested = False
        self.durationChanged.emit(project.timeline.duration_us)
        self.timelinePositionChanged.emit(0)
        self.playingChanged.emit(False)
        self._emit_active_clips()
        self._schedule_proxies()
        self._schedule_transition_bridges()
        self._render_still_frame()
        self._schedule_arm()
        diagnostic_log(
            "playback_project_set",
            project_id=project.id,
            duration_us=project.timeline.duration_us,
            fps=[
                project.settings.fps_numerator,
                project.settings.fps_denominator,
            ],
        )

    def refresh_timeline(self) -> None:
        if self._shutting_down or not self.project:
            return
        self._timeline_index = TimelineIndex(self.project.timeline)
        self._offline_media = offline_media_ids(self.project)
        self._offline_checked_at = time.monotonic()
        self._new_generation()
        self._proxy_paths.clear()
        self._play_requested = False
        self._timeline_position_us = min(
            self._timeline_position_us,
            self.project.timeline.duration_us,
        )
        self.durationChanged.emit(self.project.timeline.duration_us)
        self.timelinePositionChanged.emit(self._timeline_position_us)
        self.playingChanged.emit(False)
        self._emit_active_clips()
        self._schedule_proxies()
        self._schedule_transition_bridges()
        self._render_still_frame()
        self._schedule_arm()
        diagnostic_log(
            "playback_timeline_refreshed",
            position_us=self._timeline_position_us,
            fps=[
                self.project.settings.fps_numerator,
                self.project.settings.fps_denominator,
            ],
        )

    def refresh_current_frame(self) -> None:
        """Rebuild only the paused frame during a direct visual edit.

        Proxies and the rest of the playback cache stay intact, which keeps
        mouse interaction responsive while still using the real FFmpeg graph.
        """

        if self._shutting_down or not self.project:
            return
        self._new_generation()
        self._play_requested = False
        self.playingChanged.emit(False)
        self._emit_active_clips()
        self._render_still_frame()

    def refresh_audio_settings(self) -> None:
        self.refresh_timeline()

    def preview_clip_audio(
        self,
        _clip_id: str,
        _volume_db: float,
        _muted: bool,
    ) -> None:
        return

    def play(self) -> None:
        if (
            self._shutting_down
            or not self.project
            or not self.project.timeline.clips
        ):
            return
        if self._timeline_position_us >= self.project.timeline.duration_us:
            self._timeline_position_us = 0
        if self._play_armed():
            return
        self._new_generation()
        if self._keepalive_device is not None:
            self._keepalive_device.clear()     # V0.17.3 : coupe un son en écoute
        self._play_requested = True
        self._timer_resolution.acquire()
        self.playingChanged.emit(False)
        self.loadingChanged.emit(True)
        self.previewStatusChanged.emit("Démarrage de la lecture directe…")
        diagnostic_log(
            "play_requested",
            position_us=self._timeline_position_us,
            proxy_paths=self._proxy_paths,
            proxy_pending=sorted(self._proxy_pending),
        )
        self._start_live_session("play")

    # -- V0.23 : démarrage immédiat (session préparée à l'arrêt) --------------------

    def _schedule_arm(self) -> None:
        if self._arm_enabled and not self._shutting_down:
            self._arm_timer.start()

    def _arm_session(self) -> None:
        if (
            self._shutting_down
            or self._play_requested
            or self._session is not None
            or not self.project
            or not self.project.timeline.clips
            or self._timeline_position_us >= self.project.timeline.duration_us
        ):
            return
        if self._still_inflight or self._awaiting_burst:
            self._arm_timer.start()        # l'image fixe d'abord
            return
        try:
            self._start_live_session("arm")
        except Exception as exc:  # noqa: BLE001 - la lecture normale reste possible
            diagnostic_log("playback_arm_failed", level="INFO", error=str(exc)[-400:])
            return
        session = self._session
        if session is not None:
            session.armed = True

    def _play_armed(self) -> bool:
        """Lecture demandée là où une session a été préparée : on la démarre."""

        session = self._session
        if (
            session is None
            or not session.armed
            or session.started
            or session.error_reported
            or session.start_us != self._timeline_position_us
            or self._current_session(session.generation) is None
        ):
            return False
        if self._keepalive_device is not None:
            self._keepalive_device.clear()
        session.armed = False
        armed_for_ms = (time.monotonic() - session.created_monotonic) * 1_000
        session.created_monotonic = time.monotonic()
        self._play_requested = True
        self._timer_resolution.acquire()
        self.playingChanged.emit(False)
        self.loadingChanged.emit(True)
        diagnostic_log(
            "play_requested",
            position_us=self._timeline_position_us,
            proxy_paths=self._proxy_paths,
            proxy_pending=sorted(self._proxy_pending),
            prepared=True,
            prepared_ms=round(armed_for_ms),
            audio_ready=session.audio_primed,
            video_ready=session.video_primed,
        )
        self._try_start_session(session)
        return True

    def pause(self) -> None:
        self._update_position_from_audio()
        self._new_generation()
        self._play_requested = False
        self.playingChanged.emit(False)
        self.previewStatusChanged.emit("Lecture en pause.")
        self.timelinePositionChanged.emit(self._timeline_position_us)
        self._emit_active_clips()
        self._render_still_frame()
        self._schedule_arm()
        diagnostic_log("pause_requested", position_us=self._timeline_position_us)

    def toggle(self) -> None:
        if self._play_requested:
            self.pause()
        else:
            self.play()

    def scrub_timeline(self, position_us: int) -> None:
        """Tête de lecture glissée à la souris (V0.11.1) : l'image suit.

        Pendant la lecture, rien (le saut se fait au relâchement).
        """

        if self._play_requested:
            return
        self._scrub_moves += 1
        self.seek_timeline(position_us, log=False)

    def seek_timeline(self, position_us: int, *, log: bool = True) -> None:
        if self._shutting_down or not self.project:
            return
        was_playing = self._play_requested
        previous_position = self._timeline_position_us
        target_position = max(
            0,
            min(int(position_us), self.project.timeline.duration_us),
        )
        # V0.9.0 : la tête de lecture se pose toujours au début d'une image.
        # Entre deux débuts, le lecteur montrait l'image suivante alors que
        # l'export, la coupe et le minutage prenaient l'image en cours.
        settings = self.project.settings
        target_position = min(
            floor_to_frame(target_position, settings.fps_numerator, settings.fps_denominator),
            self.project.timeline.duration_us,
        )
        if target_position == previous_position:
            if not log:
                return
            diagnostic_log(
                "timeline_seek_coalesced",
                position_us=target_position,
                resumed=was_playing,
            )
            return
        if was_playing or self._session is not None:
            self._new_generation()
        # V0.11.1 : à l'arrêt, un saut ne relance plus tout (génération) :
        # l'image en cours de calcul et la rafale autour de la tête restent
        # utiles ; la dernière position demandée est toujours affichée.
        self._timeline_position_us = target_position
        # V0.9.3 : délai entre le saut et l'image affichée (diagnostic).
        self._seek_started_monotonic = time.monotonic() if log else None
        self.timelinePositionChanged.emit(self._timeline_position_us)
        self._emit_active_clips()
        if was_playing:
            self._play_requested = True
            self.loadingChanged.emit(True)
            self._start_live_session("seek")
        else:
            self._play_requested = False
            self._render_still_frame()
            self._schedule_arm()
        if not log:
            return
        diagnostic_log(
            "timeline_seek",
            previous_us=previous_position,
            current_us=self._timeline_position_us,
            resumed=was_playing,
        )

    def stop(self) -> None:
        if self._shutting_down:
            return
        self._new_generation()
        self._play_requested = False
        self._timeline_position_us = 0
        self.timelinePositionChanged.emit(0)
        self.playingChanged.emit(False)
        self.previewStatusChanged.emit("Lecture arrêtée.")
        self._emit_active_clips()
        self._render_still_frame()

    def shutdown(self) -> None:
        """Stop native audio/process work before Qt destroys its objects."""
        if self._shutting_down:
            return
        self._shutting_down = True
        self._arm_timer.stop()
        self._tick_timer.stop()
        self._render_timer.stop()
        if self._render_worker is not None:
            self._render_worker.cancel()
        self._render_registry.terminate_all()
        self._timer_resolution.release()
        self._presentation_timer.stop()
        self._play_requested = False
        self._new_generation()
        self._stream_pool.clear()
        self._frame_pool.clear()
        self._proxy_stop_event.set()
        self._proxy_pool.clear()
        self._frame_registry.terminate_all()
        self._proxy_registry.terminate_all()
        self._stream_pool.waitForDone(5_000)
        self._frame_pool.waitForDone(5_000)
        self._proxy_pool.waitForDone(5_000)
        self._render_pool.waitForDone(5_000)
        for session in tuple(self._sessions.values()):
            try:
                session.audio_sink.reset()
            except RuntimeError:
                pass
            session.audio_sink.deleteLater()
            session.audio_device.deleteLater()
        self._sessions.clear()
        self._audio_reset_timer.stop()
        self._audio_poll_timer.stop()
        self._stop_audio_keepalive()
        diagnostic_log("playback_engine_shutdown")

    def _sync_all(
        self,
        position_us: int,
        should_play: bool,
        force_seek: bool = False,
    ) -> None:
        del force_seek
        if not self.project:
            return
        self._timeline_position_us = max(
            0,
            min(int(position_us), self.project.timeline.duration_us),
        )
        self._play_requested = bool(should_play)
        self.timelinePositionChanged.emit(self._timeline_position_us)
        self._emit_active_clips()

    def _preferred_description(self, output) -> dict:
        """V0.17.3 : format préféré de la sortie, demandé une seule fois à
        Windows (3,3 s de gel au premier Lecture chez Clément)."""

        cached = getattr(self, "_preferred_cache", None)
        if cached is not None and cached[0] is output:
            return cached[1]
        preferred = output.preferredFormat()
        description = {
            "sample_rate": int(preferred.sampleRate()),
            "channel_count": int(preferred.channelCount()),
            "sample_format": str(preferred.sampleFormat()),
            "device": output.description(),
        }
        self._preferred_cache = (output, description)
        return description

    def _start_live_session(self, reason: str) -> None:
        if self._shutting_down or not self.project:
            return
        setup_started = time.monotonic()
        settings = self._service.preview_settings(self.project)
        if getattr(self, "_audio_output_stale", False):
            self._audio_output_stale = False
            self._stop_audio_keepalive()
            self._cached_audio_output = None
            self._cached_audio_choices.clear()
            self.previewStatusChanged.emit("Nouvelle sortie audio de Windows : préparation…")
            diagnostic_log("audio_output_refreshed_on_play")
        output = self._cached_audio_output
        if output is None:
            # V0.15.3 : lecture lancée avant la fin du réveil en arrière-plan :
            # on attend ce réveil au lieu d'interroger Windows en même temps.
            with _AUDIO_DEVICE_LOCK:
                output = self._cached_audio_output or QMediaDevices.defaultAudioOutput()
            self._cached_audio_output = output
        requested_rate = int(settings.audio_sample_rate)
        audio_choice = self._cached_audio_choices.get(requested_rate)
        if audio_choice is None:
            audio_choice = _select_audio_output_format(output, requested_rate)
            if audio_choice is not None:
                self._cached_audio_choices[requested_rate] = audio_choice
        if audio_choice is None and reason == "arm":
            return                     # préparation silencieuse : rien à signaler
        if audio_choice is None:
            self._play_requested = False
            diagnostic_log(
                "audio_output_unsupported",
                level="ERROR",
                requested_sample_rate=settings.audio_sample_rate,
            )
            self.errorOccurred.emit(
                "Aucun format PCM compatible n'a été trouvé pour la sortie "
                "audio Windows active."
            )
            return
        diagnostic_log(
            "audio_output_selected",
            requested={
                "sample_rate": settings.audio_sample_rate,
                "channel_count": 2,
                "pcm_format": "s16",
            },
            device_preferred=self._preferred_description(output),
            selected={
                "sample_rate": audio_choice.sample_rate,
                "channel_count": audio_choice.channel_count,
                "pcm_format": audio_choice.pcm_format,
                "bytes_per_sample": audio_choice.bytes_per_sample,
                "preferred_format": audio_choice.used_preferred_format,
            },
        )
        audio_sink = QAudioSink(output, audio_choice.qt_format, self)
        audio_sink.setVolume(1.0)
        audio_sink.stateChanged.connect(
            lambda _state, g=self._generation, k=audio_sink: self._audio_sink_state_changed(g, k)
        )
        bytes_per_second = (
            audio_choice.sample_rate
            * audio_choice.channel_count
            * audio_choice.bytes_per_sample
        )
        audio_sink.setBufferSize(bytes_per_second // 4)
        device = PCMBufferDevice(bytes_per_second * 2, self)
        session = LiveSession(
            generation=self._generation,
            start_us=self._timeline_position_us,
            stop_event=threading.Event(),
            clock=SharedAudioClock(),
            registry=ProcessRegistry(tuple(self._decoder_barriers)),
            audio_device=device,
            audio_sink=audio_sink,
            audio_sample_rate=audio_choice.sample_rate,
            audio_channel_count=audio_choice.channel_count,
            audio_bytes_per_sample=audio_choice.bytes_per_sample,
            audio_pcm_format=audio_choice.pcm_format,
            output_width=getattr(settings, "width", 480),
            output_height=getattr(settings, "height", 270),
            frame_duration_us=round(
                1_000_000
                * settings.fps_denominator
                / settings.fps_numerator
            ),
            fps_numerator=int(settings.fps_numerator),
            fps_denominator=int(settings.fps_denominator),
            frame_pacer=SequentialFramePacer(
                int(settings.fps_numerator),
                int(settings.fps_denominator),
            ),
            frame_buffer=VideoFrameBuffer(
                capacity=_video_frame_capacity(
                    getattr(settings, "width", 480),
                    getattr(settings, "height", 270),
                )
            ),
            next_expected_position_us=self._timeline_position_us,
        )
        self._session = session
        self._sessions[session.generation] = session
        snapshot = Project.from_dict(self._render_project_dict())
        audio_worker = LiveAudioWorker(self._service, snapshot, session)
        audio_worker.signals.primed.connect(self._on_audio_primed)
        audio_worker.signals.error.connect(self._on_stream_error)
        audio_worker.signals.finished.connect(self._on_worker_finished)
        session.workers_remaining += 1
        self._stream_pool.start(audio_worker)
        self._video_window_end_us = session.start_us
        self._start_video_window(session, session.start_us)
        diagnostic_log(
            "live_session_created",
            generation=session.generation,
            start_us=session.start_us,
            sequence_fps=[
                self.project.settings.fps_numerator,
                self.project.settings.fps_denominator,
            ],
            preview_fps=[settings.fps_numerator, settings.fps_denominator],
            audio_output={
                "sample_rate": audio_choice.sample_rate,
                "channel_count": audio_choice.channel_count,
                "pcm_format": audio_choice.pcm_format,
            },
            proxy_paths=self._usable_proxy_paths(),
            preview_output=[
                getattr(settings, "width", 480),
                getattr(settings, "height", 270),
            ],
            preview_quality=self._preview_quality_label(),
            frame_buffer_capacity=session.frame_buffer.capacity,
            reason=reason,
            setup_ms=(time.monotonic() - setup_started) * 1_000,
        )

    def _start_video_window(
        self,
        session: LiveSession,
        start_us: int,
    ) -> None:
        if (
            not self.project
            or self._current_session(session.generation) is None
            or start_us >= self.project.timeline.duration_us
        ):
            return
        # V32.4 keeps a single decoder generation from the seek/play point to
        # the end of the timeline. The RGBA queue remains bounded and the video
        # worker self-throttles, so this does not grow memory with project length.
        end_us = self.project.timeline.duration_us
        snapshot = Project.from_dict(self._render_project_dict())
        worker = LiveVideoWorker(
            self._service,
            snapshot,
            session,
            int(start_us),
            end_us,
            self._usable_proxy_paths(),
            cached_segments=self._cached_run(int(start_us)),
        )
        worker.signals.primed.connect(self._on_video_primed)
        worker.signals.error.connect(self._on_stream_error)
        worker.signals.finished.connect(self._on_video_worker_finished)
        worker.signals.softwareFallback.connect(self._on_software_fallback)
        worker.signals.gpuFallback.connect(self._on_gpu_fallback)
        session.workers_remaining += 1
        self._video_window_end_us = end_us
        self._stream_pool.start(worker)

    def _on_audio_primed(self, generation: int) -> None:
        session = self._current_session(generation)
        if session is None or session.started or session.startup_frame_pending:
            return
        session.audio_primed = True
        self._try_start_session(session)

    def _on_video_primed(self, generation: int) -> None:
        session = self._current_session(generation)
        if session is None or session.started or session.startup_frame_pending:
            return
        session.video_primed = True
        self._try_start_session(session)

    def _try_start_session(self, session: LiveSession) -> None:
        if session.armed and not self._play_requested:
            return                      # préparée : attend Lecture
        if (
            session.started
            or session.startup_frame_pending
            or not session.audio_primed
            or not session.video_primed
            or self._current_session(session.generation) is None
        ):
            return
        first_frame = session.frame_buffer.take_next()
        if first_frame is None:
            return
        # Paint t=0 before sound and the master clock start.  QAudioSink.start
        # can be expensive on a cold Windows device; anchoring before it returns
        # creates an immediate, permanent lip-sync offset.
        session.startup_frame_pending = True
        self._display_frame(session, first_frame, advance_pacer=False)

    def _activate_started_session(self, session: LiveSession) -> None:
        if (
            session.started
            or not session.startup_frame_pending
            or not self._play_requested
            or self._current_session(session.generation) is None
        ):
            return
        audio_start_begin = time.monotonic()
        session.audio_sink.start(session.audio_device)
        start_now = time.monotonic()
        session.started = True
        session.startup_frame_pending = False
        session.clock.start(0, monotonic=start_now)
        session.last_audio_sample_monotonic = start_now
        if session.frame_pacer is not None:
            session.frame_pacer.start(start_now)
        self.playingChanged.emit(True)
        diagnostic_log(
            "playback_clock_started",
            generation=session.generation,
            buffered_bytes=session.audio_device.buffered_bytes,
            buffered_frames=session.frame_buffer.depth,
            startup_ms=(time.monotonic() - session.created_monotonic) * 1_000,
            audio_start_ms=(start_now - audio_start_begin) * 1_000,
        )
        active_heavy = self._active_video_media_ids()
        usable_proxies = set(self._usable_proxy_paths())
        proxy_mode = self._proxies_match_preview_resolution()
        if proxy_mode and active_heavy & self._proxy_pending:
            self.previewStatusChanged.emit(
                "Lecture temporaire des originaux — proxy en préparation."
            )
        elif active_heavy and active_heavy <= usable_proxies:
            self.previewStatusChanged.emit(
                "Lecture fluide via les proxies de montage • "
                f"qualité {self._preview_quality_label()}."
            )
        else:
            self.previewStatusChanged.emit(
                "Lecture optimisée • "
                f"qualité {self._preview_quality_label()} • "
                "cadencement vidéo continu."
            )
        self._arm_presentation_timer(session)

    def _arm_presentation_timer(
        self,
        session: LiveSession,
        *,
        delay_seconds: float | None = None,
        watchdog: bool = False,
    ) -> None:
        """Arm one precise callback instead of polling Qt ~250 times/second.

        Normal playback wakes once per frame deadline.  While a submitted frame
        is waiting for ``paintEvent`` the timer is only a low-frequency watchdog;
        audio is never suspended to hide a video stall.
        """
        if (
            self._shutting_down
            or self._current_session(session.generation) is None
            or not self._play_requested
            or not session.started
        ):
            self._presentation_timer.stop()
            return
        now = time.monotonic()
        pacer = session.frame_pacer
        period = (
            pacer.period_seconds
            if pacer is not None
            else max(0.001, session.frame_duration_us / 1_000_000.0)
        )
        if delay_seconds is None:
            if watchdog:
                delay_seconds = max(0.080, period * 2.0)
            elif pacer is not None:
                # V0.11.0 : réveil quand l'image en tête devient due d'après
                # l'horloge (et non une période après la précédente).
                clock_us = session.start_us + session.clock.presentation_sample(
                    monotonic=now
                )
                delay_seconds = pacer.wake_delay(
                    session.frame_buffer.peek_position_us(), clock_us
                )
            else:
                delay_seconds = period
        milliseconds = max(0, math.ceil(max(0.0, delay_seconds) * 1_000.0 - 1e-6))
        self._presentation_timer.start(milliseconds)

    def _display_frame(
        self,
        session: LiveSession,
        frame: VideoFrame,
        *,
        advance_pacer: bool = True,
    ) -> None:
        """Submit exactly one frame and wait for Qt to paint it.

        QWidget.update() is asynchronous and Qt may coalesce repaint requests.
        V32.3 counted a frame as displayed when it was merely submitted, which
        allowed a later frame to replace it before paintEvent ran. V32.4 keeps
        one frame in flight and advances time only after the matching paint ack.
        """
        if session.inflight_token is not None:
            return
        if session.first_frame_ms is None:
            session.first_frame_ms = (time.monotonic() - session.created_monotonic) * 1_000
        session.next_presentation_serial += 1
        # Position travels with the exact painted frame so monitor-side title
        # overlays cannot lag behind and briefly show a stale state.
        token = (
            int(session.generation),
            int(session.next_presentation_serial),
            int(frame.position_us),
        )
        session.inflight_token = token
        session.inflight_position_us = int(frame.position_us)
        session.inflight_submitted_monotonic = time.monotonic()
        session.inflight_advances_pacer = bool(advance_pacer)
        session.submitted_frames += 1
        self.frameReady.emit(frame.data, frame.width, frame.height, token)
        self._arm_presentation_timer(session, watchdog=True)

    def _present_due_frame(self) -> None:
        session = self._session
        if (
            session is None
            or not session.started
            or not self._play_requested
            or self._current_session(session.generation) is None
        ):
            self._presentation_timer.stop()
            return
        now = time.monotonic()
        if session.last_presentation_monotonic:
            interval_ms = (now - session.last_presentation_monotonic) * 1_000
            session.max_presentation_interval_ms = max(
                session.max_presentation_interval_ms, interval_ms
            )
        session.last_presentation_monotonic = now
        session.presentation_callbacks += 1

        # A submitted frame stays authoritative until Qt confirms that exact
        # token in paintEvent.  The timer is only a stall watchdog here.
        if session.inflight_token is not None:
            pacer = session.frame_pacer
            period = (
                pacer.period_seconds
                if pacer is not None
                else session.frame_duration_us / 1_000_000.0
            )
            pending_for = max(0.0, now - session.inflight_submitted_monotonic)
            self._arm_presentation_timer(
                session, delay_seconds=self.PRESENTATION_WATCHDOG_RETRY_MS / 1_000.0
            )
            return

        pacer = session.frame_pacer
        if pacer is None:
            return
        clock_us = session.start_us + session.clock.presentation_sample(monotonic=now)
        frame, state = session.frame_buffer.take_paced(
            clock_us, pacer.early_us, pacer.skip_late_us
        )
        if state == "early":
            # Réveil un peu en avance (minuterie, horloge lissée) : on se
            # rendort le temps restant, ce n'est pas un raté.
            pacer.early_wakeups += 1
            self._arm_presentation_timer(session)
            return
        if frame is None:
            if session.video_decode_finished and session.frame_buffer.depth == 0:
                self._on_video_finished(session.generation)
                return
            session.presentation_misses += 1
            session.buffer_starve_events += 1
            # File vide : courte attente, l'image arrive en général vite.
            self._arm_presentation_timer(session)
            return
        session.inflight_clock_us = clock_us
        self._display_frame(session, frame, advance_pacer=True)

    def record_frame_painted(self, frame_token: object = None) -> None:
        session = self._session
        if session is None or (not session.started and not session.startup_frame_pending):
            return
        if frame_token is None or frame_token != session.inflight_token:
            # A paint from a retired generation must never acknowledge a frame
            # from a newer Play/Seek session, even if Python reused an address.
            return
        now = time.monotonic()
        latency = max(0.0, now - session.inflight_submitted_monotonic)
        session.max_paint_latency_ms = max(session.max_paint_latency_ms, latency * 1_000.0)
        position_us = int(session.inflight_position_us)
        previous = session.last_displayed_position_us
        if previous >= 0:
            gap_us = position_us - int(previous)
            if gap_us > max(1, round(session.frame_duration_us * 1.75)):
                session.presentation_gap_total += 1
                session.max_presentation_gap_us = max(session.max_presentation_gap_us, gap_us)
        if session.last_paint_monotonic and session.started:
            # Image restée plus d'une image et demie à l'écran = à-coup visible.
            held = now - session.last_paint_monotonic
            if held * 1_000_000 > session.frame_duration_us * 1.5:
                session.held_frames += 1
                session.max_hold_ms = max(session.max_hold_ms, held * 1_000.0)
        session.last_paint_monotonic = now
        session.displayed_frames += 1
        session.painted_frames += 1
        session.last_displayed_position_us = position_us
        session.next_expected_position_us = position_us + session.frame_duration_us
        advance_pacer = session.inflight_advances_pacer
        session.inflight_token = None
        session.inflight_position_us = -1
        session.inflight_submitted_monotonic = 0.0
        session.inflight_advances_pacer = True
        pacer = session.frame_pacer
        if advance_pacer and pacer is not None:
            pacer.frame_presented(position_us, session.inflight_clock_us)

        if session.startup_frame_pending and not session.started:
            self._activate_started_session(session)
            return

        # One future wake-up per frame deadline; no 4 ms polling loop.
        self._arm_presentation_timer(session)

    def _on_video_finished(self, generation: int) -> None:
        session = self._current_session(generation)
        if session is None or not self.project or session.stop_event.is_set():
            return
        self._timeline_position_us = self.project.timeline.duration_us
        self._play_requested = False
        self._new_generation()
        self.timelinePositionChanged.emit(self._timeline_position_us)
        self.playingChanged.emit(False)
        self.previewStatusChanged.emit("Fin du montage.")
        self._emit_active_clips()

    def _on_stream_error(self, generation: int, message: str) -> None:
        session = self._current_session(generation)
        if session is None or session.error_reported:
            return
        session.error_reported = True
        if session.armed and not self._play_requested:
            # session préparée : pas d'erreur affichée, la lecture repartira à zéro
            diagnostic_log("playback_arm_error", level="INFO", message=message[-400:])
            self._new_generation()
            return
        diagnostic_log(
            "playback_stream_error",
            level="ERROR",
            generation=generation,
            message=message,
        )
        self._play_requested = False
        self._new_generation()
        self.playingChanged.emit(False)
        self.previewStatusChanged.emit("Erreur de lecture directe.")
        self.errorOccurred.emit("Le moteur de lecture a échoué.\n\n" + message)

    def _on_video_worker_finished(self, generation: int) -> None:
        session = self._sessions.get(int(generation))
        if session is not None:
            # EOF means no additional video frames can arrive. The presenter
            # still drains every queued frame before declaring the montage
            # finished; decode completion is deliberately not playback completion.
            session.video_decode_finished = True
        self._on_worker_finished(generation)

    def _on_worker_finished(self, generation: int) -> None:
        session = self._sessions.get(int(generation))
        if session is None:
            return
        session.workers_remaining = max(0, session.workers_remaining - 1)
        if session.workers_remaining or self._session is session:
            return
        session.audio_sink.deleteLater()
        session.audio_device.deleteLater()
        self._sessions.pop(session.generation, None)

    def _schedule_proxies(self) -> None:
        service = self._proxy_service
        if service is None or self._shutting_down or not self.project:
            return
        if getattr(self, "_export_busy", False):
            return
        used_media_ids = {
            clip.media_id
            for clip in self.project.timeline.clips
            if clip.media_id in self.project.media
            and self.project.media[clip.media_id].has_video
        }
        preview_settings = self._service.preview_settings(self.project)
        fps_numerator = preview_settings.fps_numerator
        fps_denominator = preview_settings.fps_denominator
        queued = 0
        for media_id in sorted(used_media_ids):
            media = self.project.media[media_id]
            if not service.needs_proxy(media):
                continue
            ranges = self._needed_proxy_ranges(media_id)
            cached = service.cached_range_proxy(
                media,
                fps_numerator,
                fps_denominator,
                ranges,
            )
            if cached is not None:
                self._proxy_paths[media_id] = str(cached)
                continue
            # Un proxy partiel qui ne couvre plus le montage n'est plus utilisé.
            self._proxy_paths.pop(media_id, None)
            if media_id in self._proxy_pending:
                continue
            if self._card_reads_directly(media):
                # V0.11.4 : la carte graphique lit et réduit déjà cet original
                # (lecture fluide mesurée chez Clément) : pas de proxy. Un rush
                # d'1 h 20 en 4K occupait la carte pendant plus de 30 min.
                continue
            worker = PreviewProxyWorker(
                service,
                MediaAsset.from_dict(media.to_dict()),
                self._proxy_registry,
                self._proxy_stop_event,
                fps_numerator,
                fps_denominator,
                ranges,
            )
            worker.signals.ready.connect(self._on_proxy_ready)
            worker.signals.failed.connect(self._on_proxy_failed)
            worker.signals.progress.connect(self._on_proxy_progress)
            self._proxy_pending.add(media_id)
            queued += 1
            self._proxy_pool.start(worker)
        if queued:
            self.previewStatusChanged.emit(
                "Optimisation des rushs en arrière-plan — lecture disponible."
            )
        self._emit_proxy_progress()

    def _card_reads_directly(self, media: MediaAsset) -> bool:
        if LivePreviewService.gpu_scale_disabled or self.project is None:
            return False
        from cuvio.services.hardware_profile import cached_profile
        from cuvio.services.live_preview_service import gpu_scale_eligible

        profile = cached_profile()  # jamais de mesure ici (fil de l'interface)
        if profile is None or not profile.scale_backend:
            return False
        if media.width * media.height < 1920 * 1080:
            return False
        clips = [clip for clip in self.project.timeline.clips if clip.media_id == media.id]
        return gpu_scale_eligible(media, clips, codecs=profile.scale_codecs)

    def _needed_proxy_ranges(self, media_id: str) -> list[tuple[int, int]] | None:
        """V0.10.6 : passages de la source utilisés par le montage (ou None :
        proxy complet)."""

        if self._proxy_service is None or not self.project:
            return None
        media = self.project.media.get(media_id)
        if media is None:
            return None
        # V0.19.5 : une caméra d'une séquence multicam : proxy complet. Chaque
        # changement d'angle (touches 1-9, montage automatique, « Autre version »)
        # change les passages utilisés : un proxy partiel était refait à chaque fois.
        angles = (getattr(self.project.timeline, "multicam", None) or {}).get("angles") or []
        if any(angle.get("media_id") == media_id for angle in angles):
            return None
        used = [
            (clip.source_in_us, max(clip.source_out_us, clip.source_in_us + 1))
            for clip in self.project.timeline.clips
            if clip.media_id == media_id
        ]
        transitions = [
            int(getattr(item, "duration_us", 0)) for item in self.project.timeline.transitions
        ]
        margin = PreviewProxyService.RANGE_MARGIN_US + max(transitions, default=0)
        return self._proxy_service.plan_ranges(media, used, margin_us=margin)

    def _on_proxy_progress(self, media_id: str, percent: float) -> None:
        if str(media_id) not in self._proxy_pending:
            return
        self._proxy_progress[str(media_id)] = float(percent)
        self._emit_proxy_progress()

    def _emit_proxy_progress(self) -> None:
        """Avancement global des proxys en cours (-1 = aucun)."""

        pending = sorted(self._proxy_pending)
        for media_id in list(self._proxy_progress):
            if media_id not in self._proxy_pending:
                self._proxy_progress.pop(media_id, None)
        if not pending:
            self.proxyProgressChanged.emit(-1.0)
            return
        values = [self._proxy_progress.get(media_id, 0.0) for media_id in pending]
        self.proxyProgressChanged.emit(sum(values) / len(values))

    def _on_proxy_ready(self, media_id: str, path: str) -> None:
        self._proxy_pending.discard(str(media_id))
        self._emit_proxy_progress()
        if self._shutting_down:
            return
        if self.project and media_id in self.project.media:
            settings = self._service.preview_settings(self.project)
            # V0.10.6 : le proxy (complet ou partiel) doit couvrir le montage
            # ACTUEL ; sinon on en prépare un nouveau.
            expected = self._proxy_service.cached_range_proxy(
                self.project.media[media_id],
                settings.fps_numerator,
                settings.fps_denominator,
                self._needed_proxy_ranges(media_id),
            ) if self._proxy_service is not None else None
            if expected is None:
                self._schedule_proxies()
                return
            path = str(expected)
            self._proxy_paths[str(media_id)] = path
            diagnostic_log(
                "proxy_activated",
                media_id=media_id,
                path=path,
                position_us=self._timeline_position_us,
            )
            active_media_ids = self._active_video_media_ids()
            if media_id in active_media_ids:
                if self._play_requested:
                    self.previewStatusChanged.emit(
                        "Proxy prêt — activation au prochain segment sans couper la lecture."
                    )
                    diagnostic_log(
                        "proxy_switch_deferred",
                        media_id=media_id,
                        generation=(
                            self._session.generation if self._session else None
                        ),
                    )
                else:
                    self._new_generation()
                    self._render_still_frame()
        if not self._proxy_pending:
            self._schedule_transition_bridges()
            self.previewStatusChanged.emit("Proxies de lecture prêts.")

    def _schedule_transition_bridges(self) -> None:
        if self._shutting_down or not self.project or not self.project.timeline.transitions:
            return
        # Wait for the stable proxy set so the content-addressed key used by
        # playback is identical to the one being warmed.
        if self._proxy_pending:
            return
        self._service.warm_package_transition_bridges(
            self.project,
            source_overrides=self._usable_proxy_paths(),
        )
        self.previewStatusChanged.emit(
            "Préparation des transitions en arrière-plan — lecture disponible."
        )

    def _on_proxy_failed(self, media_id: str, message: str) -> None:
        self._proxy_pending.discard(str(media_id))
        self._emit_proxy_progress()
        if self._shutting_down:
            return
        self.statusMessage.emit(
            "Proxy indisponible pour un rush : " + str(message)
        )
        diagnostic_log(
            "proxy_activation_failed",
            level="ERROR",
            media_id=media_id,
            message=message,
        )

    def _active_video_media_ids(self) -> set[str]:
        if not self.project:
            return set()
        if self._timeline_index is None:
            self._timeline_index = TimelineIndex(self.project.timeline)
        return {
            clip.media_id
            for track in self.project.timeline.video_track_ids
            if (
                clip := self._timeline_index.video_clip_at(
                    self._timeline_position_us,
                    track,
                )
            )
            is not None
            and self._proxy_service is not None
            and self._proxy_service.needs_proxy(
                self.project.media[clip.media_id]
            )
        }

    def _proxies_match_preview_resolution(self) -> bool:
        if self.project is None or self._proxy_service is None:
            return False
        settings = self._service.preview_settings(self.project)
        width = int(getattr(settings, "width", 480))
        height = int(getattr(settings, "height", 270))
        proxy_width = int(getattr(self._proxy_service, "MAX_WIDTH", width))
        proxy_height = int(getattr(self._proxy_service, "MAX_HEIGHT", height))
        return bool(
            width <= proxy_width
            and height <= proxy_height
        )

    def _usable_proxy_paths(self) -> dict[str, str]:
        if not self._proxies_match_preview_resolution():
            return {}
        return dict(self._proxy_paths)

    def _preview_quality_label(self) -> str:
        label = getattr(self._service, "resolution_label", None)
        return str(label()) if callable(label) else "Auto"

    def _on_gpu_fallback(self, _generation: int) -> None:
        self._schedule_proxies()

    def _on_software_fallback(self, generation: int) -> None:
        if self._current_session(generation) is not None:
            diagnostic_log(
                "software_decode_fallback",
                generation=generation,
            )
            self.previewStatusChanged.emit(
                "Décodage matériel indisponible — repli logiciel automatique."
            )

    def _tick(self) -> None:
        # Minuterie précise seulement pendant la lecture (V0.11.0).
        if self._play_requested and not self._shutting_down:
            self._timer_resolution.acquire()
        else:
            self._timer_resolution.release()
        session = self._session
        if (
            not self.project
            or not self._play_requested
            or session is None
            or not session.started
        ):
            return
        now = time.monotonic()
        # Sampling the Windows audio device at 80 ms used to block the hot
        # presentation path and expose its coarse timestamp jumps directly to
        # frame selection.  Probe at most every 160 ms and let SharedAudioClock
        # apply a bounded correction.
        if now - session.last_audio_sample_monotonic >= 0.160:
            raw_sample = audible_audio_position_us(
                session.audio_sink,
                bytes_per_second=(
                    session.audio_sample_rate
                    * session.audio_channel_count
                    * session.audio_bytes_per_sample
                ),
                fallback_us=session.clock.last_audio_us,
                output_latency_us=self._audio_output_latency_us,
            )
            session.clock.sample(raw_sample, monotonic=now)
            session.last_audio_sample_monotonic = now
        processed_us = session.clock.presentation_sample(monotonic=now)
        raw_audio_us = session.clock.last_audio_us
        # UI/playhead follows what was actually presented, not a potentially
        # coarser device clock. This keeps the timeline, transition selection
        # and monitor in the same temporal domain.
        position = min(
            (
                session.last_displayed_position_us
                if session.last_displayed_position_us >= 0
                else session.start_us + processed_us
            ),
            self.project.timeline.duration_us,
        )
        if position != self._timeline_position_us:
            self._timeline_position_us = position
            self.timelinePositionChanged.emit(position)
            self._emit_active_clips()
        if (
            self._video_window_end_us < self.project.timeline.duration_us
            and position
            >= self._video_window_end_us - self.VIDEO_PRELOAD_US
        ):
            self._start_video_window(session, self._video_window_end_us)
        if processed_us - session.last_diagnostic_position_us >= 5_000_000:
            elapsed_us = max(
                1,
                processed_us - session.last_diagnostic_position_us,
            )
            decoded_delta = (
                session.decoded_frames - session.last_diagnostic_decoded
            )
            displayed_delta = (
                session.displayed_frames - session.last_diagnostic_displayed
            )
            painted_delta = (
                session.painted_frames - session.last_diagnostic_painted
            )
            diagnostic_log(
                "playback_performance",
                generation=session.generation,
                timeline_position_us=position,
                first_frame_ms=session.first_frame_ms,
                resolution=[session.output_width, session.output_height],
                interval_us=elapsed_us,
                decoded_fps=decoded_delta * 1_000_000 / elapsed_us,
                displayed_fps=displayed_delta * 1_000_000 / elapsed_us,
                painted_fps=painted_delta * 1_000_000 / elapsed_us,
                decoded_total=session.decoded_frames,
                submitted_total=session.submitted_frames,
                displayed_total=session.displayed_frames,
                painted_total=session.painted_frames,
                queued_total=session.frame_buffer.queued_total,
                skipped_total=session.frame_buffer.skipped_total,
                stale_dropped_total=session.frame_buffer.stale_dropped_total,
                duplicate_dropped_total=(
                    session.frame_buffer.duplicate_dropped_total
                ),
                buffer_depth=session.frame_buffer.depth,
                audio_buffer_bytes=session.audio_device.buffered_bytes,
                buffer_high_watermark=session.frame_buffer.high_watermark,
                presentation_misses=session.presentation_misses,
                presentation_callbacks=session.presentation_callbacks,
                max_presentation_interval_ms=(
                    session.max_presentation_interval_ms
                ),
                max_paint_latency_ms=session.max_paint_latency_ms,
                inflight_frame=bool(session.inflight_token is not None),
                presentation_gap_total=session.presentation_gap_total,
                max_presentation_gap_us=session.max_presentation_gap_us,
                buffer_starve_events=session.buffer_starve_events,
                pacer_late_rebases=(
                    session.frame_pacer.late_rebases
                    if session.frame_pacer is not None else 0
                ),
                pacer_max_lateness_ms=(
                    session.frame_pacer.max_lateness_ms
                    if session.frame_pacer is not None else 0.0
                ),
                raw_audio_position_us=raw_audio_us,
                smoothed_clock_position_us=processed_us,
                audio_clock_lead_us=(raw_audio_us - processed_us),
                audio_clock_updates=session.clock.audio_updates,
                max_audio_clock_step_us=session.clock.max_audio_step_us,
                max_audio_clock_drift_us=session.clock.max_audio_drift_us,
                held_frames=session.held_frames,
                max_hold_ms=session.max_hold_ms,
                mean_lateness_ms=(
                    session.frame_pacer.mean_lateness_ms
                    if session.frame_pacer is not None else 0.0
                ),
                early_wakeups=(
                    session.frame_pacer.early_wakeups
                    if session.frame_pacer is not None else 0
                ),
                timer_1ms=self._timer_resolution.active,
                presentation_clock="clock_paced_v0110",
                proxies=self._proxy_paths,
                proxy_pending=sorted(self._proxy_pending),
            )
            session.last_diagnostic_position_us = processed_us
            session.last_diagnostic_decoded = session.decoded_frames
            session.last_diagnostic_displayed = session.displayed_frames
            session.last_diagnostic_painted = session.painted_frames
            session.max_presentation_interval_ms = 0.0
        if position >= self.project.timeline.duration_us:
            self._on_video_finished(session.generation)

    def _update_position_from_audio(self) -> None:
        """Freeze the project position on the last frame actually shown.

        The method name is kept for API compatibility. V32.4 intentionally no
        longer samples QAudioSink while playback is active.
        """
        session = self._session
        if not self.project or session is None or not session.started:
            return
        if session.last_displayed_position_us >= 0:
            position = session.last_displayed_position_us
        else:
            position = session.start_us + session.clock.presentation_sample()
        self._timeline_position_us = min(
            position,
            self.project.timeline.duration_us,
        )

    def _render_still_frame(self) -> None:
        # V0.9.3 : regroupe les demandes d'une même passe de la boucle
        # d'événements (une coupe demandait l'image deux fois : après la
        # mise à jour de la timeline puis après le saut de la tête de lecture).
        if getattr(self, "_still_frame_pending", False):
            return
        self._still_frame_pending = True
        QTimer.singleShot(0, self._render_still_frame_now)

    # --- Rendu d'aperçu par morceaux (V0.11.2) ------------------------------

    RENDER_IDLE_MS = 700
    RENDER_AHEAD_SEGMENTS = 30  # 60 s après la tête
    RENDER_BEHIND_SEGMENTS = 5  # 10 s avant

    def _cached_run(self, start_us: int) -> list[tuple[str, int, int]]:
        """Morceaux déjà rendus, à la suite, depuis ``start_us``."""

        if self.project is None:
            return []
        try:
            plan = self._segment_plans.get(self._plan_signature(self._render_project_dict()))
        except Exception:  # noqa: BLE001
            return []
        if not plan:
            return []
        from cuvio.services.render_cache import segment_at, segment_index_at

        settings = self.project.settings
        num, den = settings.fps_numerator, settings.fps_denominator
        index = segment_index_at(start_us, num, den)
        run: list[tuple[str, int, int]] = []
        while index in plan and self._render_cache.has(plan[index]):
            segment = segment_at(index, self.project.timeline.duration_us, num, den)
            if segment is None:
                break
            self._render_cache.touch(plan[index])
            run.append((str(self._render_cache.path(plan[index])), segment.first_frame,
                        segment.frame_count))
            index += 1
        return run

    def _schedule_render_cache(self) -> None:
        if (
            self._shutting_down
            or self.project is None
            or self._play_requested
            or not self.project.timeline.clips
        ):
            return
        self._render_timer.start(self.RENDER_IDLE_MS)

    def _start_render_cache(self) -> None:
        if (
            self._shutting_down
            or self.project is None
            or self._play_requested
            or self._still_inflight
            or self._burst_worker is not None
            or self._burst_timer.isActive()
            or self._render_worker is not None
            # V0.11.5 : une inversion (lourde en 4K) est en cours.
            or getattr(self, "_background_busy", False)
            # Proxys en préparation : on attend, sauf si la carte graphique lit
            # les originaux (V0.11.4 : un proxy d'1 h 20 en 4K bloquait tout).
            or (bool(self._proxy_pending) and not self._service.gpu_scale_available())
        ):
            if not self._play_requested and not self._shutting_down:
                self._render_timer.start(self.RENDER_IDLE_MS)
            return
        from cuvio.services.render_cache import segment_index_at

        settings = self.project.settings
        num, den = settings.fps_numerator, settings.fps_denominator
        preview = self._service.preview_settings(self.project)
        if preview.fps_numerator * den != num * preview.fps_denominator:
            return  # aperçu à cadence réduite (plus de 30 i/s) : pas de rendu
        project_dict = self._render_project_dict()
        global_signature = self._plan_signature(project_dict)
        plan = self._segment_plans.get(global_signature, {})
        here = segment_index_at(self._timeline_position_us, num, den)
        last = segment_index_at(max(0, self.project.timeline.duration_us - 1), num, den)
        order = [
            i for i in range(here, min(last, here + self.RENDER_AHEAD_SEGMENTS) + 1)
        ] + [
            i for i in range(here - 1, max(-1, here - 1 - self.RENDER_BEHIND_SEGMENTS), -1)
        ]
        order = [i for i in order if not (i in plan and self._render_cache.has(plan[i]))]
        # V0.12.2 : un titre derrière la personne a besoin du canal alpha de
        # l'image (visibilité du titre) : ces morceaux restent en direct.
        behind = [
            (title.timeline_start_us, title.timeline_end_us)
            for title in self.project.timeline.title_clips
            if getattr(title, "behind_subject", False)
        ]
        if behind:
            from cuvio.services.render_cache import segment_at

            def overlaps(index: int) -> bool:
                segment = segment_at(index, self.project.timeline.duration_us, num, den)
                return segment is not None and any(
                    segment.start_us < end and start < segment.end_us for start, end in behind
                )

            order = [i for i in order if not overlaps(i)]
        if not order:
            return
        # Garde au plus deux plans (avant / après une modification annulée).
        if global_signature not in self._segment_plans and len(self._segment_plans) >= 2:
            self._segment_plans.pop(next(iter(self._segment_plans)))
        self._segment_plans.setdefault(global_signature, {})
        snapshot = Project.from_dict(project_dict)
        proxies = self._usable_proxy_paths()
        heavy = any(
            media.has_video and not media.is_image and media_id not in proxies
            for media_id, media in snapshot.media.items()
        )
        worker = RenderSegmentsWorker(
            self._service,
            snapshot,
            global_signature,
            order,
            self._render_cache,
            self._render_registry,
            threading.Event(),
            proxies,
            hardware_decode=heavy,
        )
        worker.signals.planned.connect(self._on_segment_planned)
        worker.signals.rendered.connect(self._on_segment_rendered)
        worker.signals.done.connect(self._on_render_cache_done)
        self._render_worker = worker
        self._render_pool.start(worker)

    def preview_audio_stream(self):
        """V0.17.3 : flux de silence déjà ouvert où glisser un son à écouter
        (``None`` s'il n'est pas prêt, pendant la lecture ou un export)."""

        if self.preview_audio_target() is None:
            return None
        return self._keepalive_device

    def preview_audio_target(self):
        """V0.17.0 : sortie audio et format déjà préparés, pour écouter un son
        de la bibliothèque. Aucun appel à Windows ici (12 à 15 s chez Clément
        avec SteelSeries Sonar) : ``None`` tant que la sortie n'est pas prête,
        pendant la lecture du montage ou pendant un export."""

        if self._shutting_down or getattr(self, "_export_busy", False):
            return None
        if self._play_requested:
            return None
        output = self._cached_audio_output
        choice = self._cached_audio_choices.get(48_000)
        if output is None or choice is None:
            return None
        return output, choice

    def set_export_busy(self, busy: bool) -> None:
        """V0.16.2 : pendant un export, plus rien d'autre ne décode : la lecture
        s'arrête, le rendu d'aperçu et la préparation des proxys attendent
        (23 proxys se calculaient pendant l'export de Clément)."""

        busy = bool(busy)
        if busy == getattr(self, "_export_busy", False):
            return
        self._export_busy = busy
        diagnostic_log("export_exclusive", busy=busy)
        if busy:
            try:
                self.pause()
            except Exception:  # noqa: BLE001
                pass
            self._background_busy = True
            self._cancel_render_cache()
            self._proxy_pool.clear()
            self._proxy_stop_event.set()
            self._proxy_registry.terminate_all()
            self._proxy_pending.clear()
            self._emit_proxy_progress()
        else:
            self._proxy_stop_event = threading.Event()
            self._background_busy = False
            self._schedule_proxies()
            self._schedule_render_cache()

    def set_background_busy(self, busy: bool) -> None:
        """V0.11.5 : met le rendu d'aperçu en pause pendant un travail lourd."""

        self._background_busy = bool(busy)
        if busy:
            self._cancel_render_cache()
        else:
            self._schedule_render_cache()

    def _cancel_render_cache(self) -> None:
        self._render_timer.stop()
        worker = self._render_worker
        if worker is not None:
            worker.cancel()

    def _on_segment_planned(self, global_signature: str, index: int, signature: str) -> None:
        plan = self._segment_plans.get(global_signature)
        if plan is not None:
            plan[int(index)] = signature
            if not self._play_requested:
                from cuvio.services.render_cache import SEGMENT_SECONDS

                self.previewStatusChanged.emit(
                    f"Rendu d’aperçu : {len(plan) * SEGMENT_SECONDS} s prêtes."
                )

    def _on_segment_rendered(self, index: int, elapsed_ms: float, size: int) -> None:
        self._render_stats.append((int(index), float(elapsed_ms), int(size)))
        diagnostic_log(
            "render_segment_ready", segment=int(index),
            elapsed_ms=round(float(elapsed_ms), 1), size_kb=int(size) // 1024,
        )

    def _on_render_cache_done(
        self, global_signature: str, rendered: int, elapsed_ms: float, cancelled: bool
    ) -> None:
        worker = self._render_worker
        if worker is not None and self.sender() is worker.signals:
            self._render_worker = None
        diagnostic_log(
            "render_cache_done",
            rendered=int(rendered),
            elapsed_ms=round(float(elapsed_ms), 1),
            cancelled=bool(cancelled),
            ready=len(self._segment_plans.get(global_signature, {})),
        )
        if cancelled:
            self._schedule_render_cache()

    def _plan_signature(self, project_dict: dict) -> str:
        """Empreinte du montage pour le rendu d'aperçu (sans les proxys)."""

        settings = self._service.preview_settings(self.project)
        render_dict = dict(project_dict)
        render_dict["project"] = {"settings": (render_dict.get("project") or {}).get("settings")}
        return render_signature(
            render_dict,
            [settings.width, settings.height, settings.fps_numerator, settings.fps_denominator],
            "plan",
        )

    def _render_signature(self, project_dict: dict) -> str:
        """Empreinte de ce que montre l'image fixe (V0.11.1)."""

        settings = self._service.preview_settings(self.project)
        render_dict = dict(project_dict)
        # V0.14.6 : les autres séquences ne changent pas l'image.
        render_dict.pop("sequences", None)
        render_dict.pop("active_sequence_id", None)
        if "required_features" in render_dict:
            render_dict["required_features"] = [
                f for f in render_dict["required_features"] if f != "sequences_v1"]
        project_part = dict(render_dict.get("project") or {})
        # Nom et dates ne changent pas l'image.
        render_dict["project"] = {"settings": project_part.get("settings")}
        return render_signature(
            render_dict,
            [settings.width, settings.height, settings.fps_numerator, settings.fps_denominator],
            sorted(self._usable_proxy_paths().items()),
        )

    def _render_still_frame_now(self) -> None:
        self._still_frame_pending = False
        if (
            self._shutting_down
            or not self.project
            or not self.project.timeline.clips
            or self._timeline_position_us >= self.project.timeline.duration_us
        ):
            return
        project_dict = self._render_project_dict()
        signature = self._render_signature(project_dict)
        position = self._timeline_position_us
        stored = self._frame_memory.get(signature, position)
        if stored is not None:
            # V0.11.1 : image déjà calculée, affichée tout de suite.
            self._show_still(stored.data, stored.width, stored.height, cached=True)
            self._schedule_frame_burst(signature, project_dict, position)
            return
        if self._still_inflight:
            # V0.11.1 : pendant un glissement, l'image en cours se termine
            # (elle s'affiche) puis la dernière position demandée est
            # calculée. Avant, chaque déplacement annulait la précédente et
            # rien ne s'affichait tant que la souris bougeait.
            self._still_dirty = True
            return
        if self._burst_covers(position):
            # La rafale en cours va produire cette image : on l'attend.
            self._awaiting_burst = True
            return
        self._cancel_frame_burst()
        self._cancel_render_cache()
        snapshot = Project.from_dict(project_dict)
        worker = StillFrameWorker(
            self._service,
            snapshot,
            position,
            self._generation,
            self._frame_registry,
            self._frame_cancel_event,
            self._usable_proxy_paths(),
        )
        worker.signature = signature
        worker.signals.frame.connect(self._on_still_frame)
        worker.signals.error.connect(self._on_still_error)
        self._still_inflight = True
        self._still_dirty = False
        self._still_generation = self._generation
        self.previewStatusChanged.emit("Mise à jour de l’image…")
        self._frame_pool.start(worker)

    def _show_still(self, data: bytes, width: int, height: int, *, cached: bool) -> None:
        self.frameReady.emit(data, int(width), int(height), None)
        started = getattr(self, "_seek_started_monotonic", None)
        if started is not None:
            self._seek_started_monotonic = None
            latency = round((time.monotonic() - started) * 1_000, 1)
            self._seek_stats.append((latency, cached))
            diagnostic_log(
                "seek_frame_ready",
                position_us=self._timeline_position_us,
                latency_ms=latency,
                cached=cached,
            )
        self.previewStatusChanged.emit("Image prête — lecture directe disponible.")
        self._schedule_render_cache()

    def _finish_still(self, generation: int) -> bool:
        """Fin d'un calcul d'image fixe ; vrai si son résultat est utilisable."""

        if generation == getattr(self, "_still_generation", None):
            self._still_inflight = False
        if generation != self._generation or self._play_requested:
            return False
        return True

    def _on_still_frame(
        self,
        generation: int,
        data: bytes,
        width: int,
        height: int,
        position_us: object = None,
        signature: str = "",
    ) -> None:
        usable = self._finish_still(generation)
        if signature and position_us is not None:
            self._frame_memory.put(signature, int(position_us), data, width, height)
        if not usable:
            return
        exact = position_us is None or int(position_us) == self._timeline_position_us
        if exact:
            self._show_still(data, width, height, cached=False)
        else:
            # Image d'une position dépassée pendant un glissement : affichée
            # (mieux qu'une image figée), puis la position actuelle suit.
            self.frameReady.emit(data, int(width), int(height), None)
        if self._still_dirty or not exact:
            self._still_dirty = False
            self._render_still_frame()
            return
        if self.project is not None and signature:
            self._schedule_frame_burst(signature, self._render_project_dict(), int(position_us))

    def _on_still_error(self, generation: int, message: str) -> None:
        if not self._finish_still(generation):
            return
        if self._still_dirty:
            self._still_dirty = False
            self._render_still_frame()
            return
        self.previewStatusChanged.emit("Image indisponible.")
        self.statusMessage.emit(message)

    # --- Rafale d'images autour de la tête de lecture (V0.11.1) -------------

    BURST_BEFORE_FRAMES = 8
    BURST_AFTER_FRAMES = 22
    BURST_IDLE_MS = 180

    def _schedule_frame_burst(self, signature: str, project_dict: dict, position_us: int) -> None:
        """Après une image fixe, calcule en arrière-plan ~1 s autour d'elle.

        Avancer ou reculer image par image, ou glisser un peu la tête de
        lecture, devient alors instantané.
        """

        if self._play_requested or self._shutting_down or self.project is None:
            return
        settings = self._service.preview_settings(self.project)
        project_settings = self.project.settings
        if (
            settings.fps_numerator * project_settings.fps_denominator
            != project_settings.fps_numerator * settings.fps_denominator
        ):
            return  # aperçu à cadence réduite : positions différentes
        num, den = project_settings.fps_numerator, project_settings.fps_denominator
        index = frame_index_at(position_us, num, den)
        first = max(0, index - self.BURST_BEFORE_FRAMES)
        last_index = frame_index_at(max(0, self.project.timeline.duration_us - 1), num, den)
        last = min(last_index, index + self.BURST_AFTER_FRAMES)
        missing = [
            i for i in range(first, last + 1)
            if not self._frame_memory.contains(signature, frame_start_us(i, num, den))
        ]
        if self._stream_burst_safe(frame_start_us(first, num, den), frame_start_us(last + 1, num, den)):
            if len(missing) <= 2:
                return
            indices = list(range(missing[0], missing[-1] + 1))
            singles = False
        else:
            # Rendu dépendant du point de départ (zoom animé, effets…) : les
            # images voisines sont calculées une à une, comme l'image fixe.
            order = [1, 2, -1, 3, 4, -2, 5, 6]
            indices = [
                index + step for step in order
                if 0 <= index + step <= last_index
                and not self._frame_memory.contains(
                    signature, frame_start_us(index + step, num, den))
            ]
            if not indices:
                return
            singles = True
        self._burst_request = (signature, project_dict, indices, singles)
        self._burst_timer.start(self.BURST_IDLE_MS)

    def _stream_burst_safe(self, start_us: int, end_us: int) -> bool:
        """Vrai si un seul passage donne les mêmes images que l'image fixe.

        Vérifié par le banc de parité (contrôle « rafale ») : différences pour
        les zooms animés (réduction de départ calculée sur le morceau lu), les
        effets (grain, VHS…), Densité couleur ± et les clips recadrés ou
        stabilisés (non mesurés).
        """

        if self.project is None:
            return False
        for clip in self.project.timeline.clips:
            if clip.timeline_end_us <= start_us or clip.timeline_start_us >= end_us:
                continue
            if clip.effects or clip.blend_mode in {"color_dodge", "color_burn"}:
                return False
            if clip.auto_reframe or clip.stabilize_mode:
                return False
            if clip.property_changes_over_time("scale_percent"):
                return False
        return True

    def _start_frame_burst(self) -> None:
        request = getattr(self, "_burst_request", None)
        self._burst_request = None
        if (
            request is None
            or self._play_requested
            or self._still_inflight
            or self._shutting_down
            or self.project is None
        ):
            return
        signature, project_dict, indices, singles = request
        self._cancel_frame_burst()
        cancel = threading.Event()
        num, den = self.project.settings.fps_numerator, self.project.settings.fps_denominator
        worker = FrameBurstWorker(
            self._service,
            Project.from_dict(project_dict),
            [frame_start_us(i, num, den) for i in indices],
            signature,
            self._frame_memory,
            self._frame_registry,
            cancel,
            self._usable_proxy_paths(),
            singles=singles,
        )
        worker.signals.done.connect(self._on_frame_burst_done)
        worker.signals.progress.connect(self._on_frame_burst_progress)
        self._cancel_render_cache()
        self._burst_worker = worker
        self._last_burst_mode = "image par image" if singles else "un passage"
        self._frame_pool.start(worker)

    def _cancel_frame_burst(self) -> None:
        self._burst_timer.stop()
        self._burst_request = None
        worker = self._burst_worker
        self._burst_worker = None
        if worker is not None:
            worker.cancel()

    def _burst_covers(self, position_us: int) -> bool:
        worker = self._burst_worker
        if worker is None or worker.cancel_event.is_set():
            return False
        if worker.singles:
            # Image par image : attendre seulement l'image en cours de calcul.
            return int(position_us) == worker.current_us
        return worker.first_us <= int(position_us) <= worker.last_us

    def _on_frame_burst_progress(self, position_us: object) -> None:
        if (
            self._awaiting_burst
            and not self._play_requested
            and int(position_us) == self._timeline_position_us
        ):
            self._awaiting_burst = False
            self._render_still_frame()

    def _on_frame_burst_done(self, count: int, elapsed_ms: float, cancelled: bool) -> None:
        worker = self._burst_worker
        if worker is not None and self.sender() is worker.signals:
            self._burst_worker = None
        if self._awaiting_burst:
            self._awaiting_burst = False
            self._still_dirty = True
        self._burst_stats.append((int(count), float(elapsed_ms), bool(cancelled)))
        diagnostic_log(
            "frame_burst_done",
            frames=int(count),
            elapsed_ms=round(float(elapsed_ms), 1),
            cancelled=bool(cancelled),
            mode=getattr(self, "_last_burst_mode", ""),
            memory_frames=len(self._frame_memory),
            memory_mb=round(self._frame_memory.size_bytes / 1_048_576, 1),
        )
        if self._still_dirty and not self._still_inflight:
            self._still_dirty = False
            self._render_still_frame()
        else:
            self._schedule_render_cache()

    def _current_session(self, generation: int) -> LiveSession | None:
        session = self._session
        if session is None or session.generation != int(generation):
            return None
        return session

    def _new_generation(self) -> None:
        self._presentation_timer.stop()
        self._cancel_frame_burst()
        self._cancel_render_cache()
        self._still_inflight = False
        self._still_dirty = False
        self._awaiting_burst = False
        old = self._session
        self._generation += 1
        self._session = None
        self._frame_cancel_event.set()
        self._frame_cancel_event = threading.Event()
        self._frame_pool.clear()
        self._decoder_barriers = [
            event for event in self._decoder_barriers if not event.is_set()
        ]
        self._decoder_barriers.append(self._frame_registry.cancel_async())
        if old is not None:
            diagnostic_log(
                "playback_session_summary",
                generation=old.generation,
                elapsed_ms=(time.monotonic() - old.created_monotonic) * 1_000,
                first_frame_ms=old.first_frame_ms,
                resolution=[old.output_width, old.output_height],
                decoded=old.decoded_frames,
                presented=old.displayed_frames,
                painted=old.painted_frames,
                skipped=old.frame_buffer.skipped_total,
                presentation_gaps=old.presentation_gap_total,
                max_presentation_gap_us=old.max_presentation_gap_us,
                buffer_starve_events=old.buffer_starve_events,
                pacer_late_rebases=(
                    old.frame_pacer.late_rebases
                    if old.frame_pacer is not None else 0
                ),
                pacer_max_lateness_ms=(
                    old.frame_pacer.max_lateness_ms
                    if old.frame_pacer is not None else 0.0
                ),
                held_frames=old.held_frames,
                max_hold_ms=old.max_hold_ms,
                mean_lateness_ms=(
                    old.frame_pacer.mean_lateness_ms
                    if old.frame_pacer is not None else 0.0
                ),
                timer_1ms=self._timer_resolution.active,
                cached_frames=old.cached_frames,
                pacing="clock_paced_v0110",
                stale_dropped=old.frame_buffer.stale_dropped_total,
                duplicate_dropped=old.frame_buffer.duplicate_dropped_total,
                audio_buffer_bytes=old.audio_device.buffered_bytes,
                buffer_depth=old.frame_buffer.depth,
                render_backend="FFmpeg CPU, décodage matériel tenté",
            )
            self._decoder_barriers.append(old.stop())
            try:
                old.audio_sink.reset()
            except RuntimeError:
                pass
        self._frame_registry = ProcessRegistry(tuple(self._decoder_barriers))

    def _emit_active_clips(self) -> None:
        if not self.project:
            return
        if self._timeline_index is None:
            self._timeline_index = TimelineIndex(self.project.timeline)
        active_tracks = set(self.project.timeline.video_track_ids)
        for stale_track in set(self._video_clip_ids) - active_tracks:
            self._video_clip_ids.pop(stale_track, None)
        for track in self.project.timeline.video_track_ids:
            clip = self._timeline_index.video_clip_at(
                self._timeline_position_us,
                track,
            )
            clip_id = clip.id if clip is not None else None
            if clip_id != self._video_clip_ids.get(track):
                self._video_clip_ids[track] = clip_id
                self.videoClipChanged.emit(track, clip_id)
        active = next(
            (
                clip
                for track in reversed(self.project.timeline.video_track_ids)
                if (clip := self._timeline_index.video_clip_at(self._timeline_position_us, track)) is not None
            ),
            None,
        )
        active_id = active.id if active is not None else None
        if active_id != self._active_clip_id:
            self._active_clip_id = active_id
            self.activeClipChanged.emit(active_id)


def _read_exact(stream, size: int) -> bytes:
    chunks = bytearray()
    while len(chunks) < size:
        chunk = stream.read(size - len(chunks))
        if not chunk:
            break
        chunks.extend(chunk)
    return bytes(chunks)


def _stderr_text(process: subprocess.Popen[bytes]) -> str:
    if process.stderr is None:
        return ""
    try:
        return process.stderr.read().decode("utf-8", errors="replace").strip()
    except OSError:
        return ""
