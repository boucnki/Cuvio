"""V0.17.0 : écoute d'un son de la bibliothèque.

Le son est décodé par FFmpeg dans un fil de fond, directement au format de
la sortie audio déjà préparée par Cuvio. V0.17.3 : il est glissé dans le
flux de silence que Cuvio garde ouvert (``preview_audio_stream``) : plus
d'ouverture de sortie à chaque écoute (0,4 à 0,8 s de gel chez Clément).
Sans ce flux, repli sur un ``QAudioSink`` à part.
Pas de ``QMediaPlayer`` : il réinterrogerait Windows (gel de plusieurs
secondes sur certains PC).
"""

from __future__ import annotations

import subprocess
import threading
from collections import OrderedDict
from pathlib import Path

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QObject, Qt, Signal
from PySide6.QtMultimedia import QAudio, QAudioSink

PREVIEW_MAX_SECONDS = 15.0
CACHE_SIZE = 24
_FFMPEG_FORMATS = {"u8": "u8", "s16": "s16le", "s32": "s32le", "f32": "f32le"}


class SoundPreviewPlayer(QObject):
    """Joue un aperçu ; un seul à la fois."""

    playingChanged = Signal(str)        # chemin joué, "" à l'arrêt
    unavailable = Signal(str)           # raison (sortie pas prête, montage en lecture…)
    _decoded = Signal(int, str, object)

    def __init__(self, playback=None, parent: QObject | None = None, *, ffmpeg: str | None = None):
        super().__init__(parent)
        self._playback = playback
        self._ffmpeg = ffmpeg
        self._sink: QAudioSink | None = None
        self._buffer: QBuffer | None = None
        self._current = ""
        self._request = 0
        self._cache: OrderedDict[tuple, bytes] = OrderedDict()
        self.volume = 0.85
        self._pending = None
        self._stream = None
        self._stream_token = 0
        self._decoded.connect(self._on_decoded, Qt.ConnectionType.QueuedConnection)

    @property
    def current_path(self) -> str:
        return self._current

    def _ffmpeg_path(self) -> str | None:
        if self._ffmpeg is None:
            try:
                from cuvio.infrastructure.ffmpeg_tools import FFmpegTools

                self._ffmpeg = FFmpegTools.locate().ffmpeg or ""
            except Exception:  # noqa: BLE001
                self._ffmpeg = ""
        return self._ffmpeg or None

    def _target(self):
        if self._playback is None:
            return None
        getter = getattr(self._playback, "preview_audio_target", None)
        return getter() if getter is not None else None

    def play(self, path: str | Path) -> bool:
        path = str(path)
        self.stop()
        target = self._target()
        if target is None:
            if self._playback is not None and getattr(self._playback, "is_playing", False):
                self.unavailable.emit("Le montage est en lecture : mets-le en pause pour écouter les sons.")
            else:
                self.unavailable.emit("La sortie son se prépare encore, réessaie dans un instant.")
            return False
        output, choice = target
        ffmpeg = self._ffmpeg_path()
        if not ffmpeg:
            self.unavailable.emit("FFmpeg est introuvable : écoute impossible.")
            return False
        self._request += 1
        request = self._request
        self._current = path
        self.playingChanged.emit(path)
        key = (path, choice.sample_rate, choice.channel_count, choice.pcm_format)
        cached = self._cache.get(key)
        if cached is not None:
            self._cache.move_to_end(key)
            self._start(request, output, choice, cached)
            return True
        self._pending = (output, choice, key)

        def work() -> None:
            data = decode_pcm(ffmpeg, path, choice.sample_rate, choice.channel_count, choice.pcm_format)
            try:
                self._decoded.emit(request, path, data)
            except RuntimeError:
                pass

        threading.Thread(target=work, name="CuvioSoundPreview", daemon=True).start()
        return True

    def _on_decoded(self, request: int, path: str, data) -> None:
        pending = getattr(self, "_pending", None)
        if pending is None:
            return
        output, choice, key = pending
        if data:
            self._cache[key] = data
            self._cache.move_to_end(key)
            while len(self._cache) > CACHE_SIZE:
                self._cache.popitem(last=False)
        if request != self._request or path != self._current:
            return
        self._pending = None
        if not data:
            self._finish()
            return
        self._start(request, output, choice, data)

    def _shared_stream(self):
        if self._playback is None:
            return None
        getter = getattr(self._playback, "preview_audio_stream", None)
        try:
            return getter() if getter is not None else None
        except RuntimeError:
            return None

    def _start(self, request: int, output, choice, data: bytes) -> None:
        stream = self._shared_stream()
        if stream is not None:
            if stream is not self._stream:
                if self._stream is not None:
                    try:
                        self._stream.previewFinished.disconnect(self._stream_finished)
                    except (RuntimeError, TypeError):
                        pass
                stream.previewFinished.connect(self._stream_finished, Qt.ConnectionType.QueuedConnection)
                self._stream = stream
            self._stream_request = request
            self._stream_token = stream.inject(scale_pcm(data, choice.pcm_format, self.volume))
            return
        try:
            buffer = QBuffer(self)
            buffer.setData(QByteArray(data))
            buffer.open(QIODevice.OpenModeFlag.ReadOnly)
            sink = QAudioSink(output, choice.qt_format, self)
            sink.setVolume(float(self.volume))
            sink.stateChanged.connect(lambda state, r=request: self._sink_state(r, state))
            sink.start(buffer)
        except (RuntimeError, TypeError, ValueError):
            self._finish()
            return
        self._sink, self._buffer = sink, buffer

    def _stream_finished(self, token: int) -> None:
        if token == self._stream_token and getattr(self, "_stream_request", -1) == self._request:
            self._stream_token = 0
            self._finish()

    def _sink_state(self, request: int, state) -> None:
        if request != self._request:
            return
        if state in (QAudio.State.IdleState, QAudio.State.StoppedState):
            self._release()
            self._finish()

    def _release(self) -> None:
        if self._stream is not None and self._stream_token:
            self._stream_token = 0
            try:
                self._stream.clear()
            except RuntimeError:
                pass
        sink, self._sink = self._sink, None
        buffer, self._buffer = self._buffer, None
        if sink is not None:
            try:
                sink.stop()
            except RuntimeError:
                pass
            sink.deleteLater()
        if buffer is not None:
            buffer.close()
            buffer.deleteLater()

    def _finish(self) -> None:
        if self._current:
            self._current = ""
            self.playingChanged.emit("")

    def stop(self) -> None:
        self._request += 1
        self._pending = None
        self._release()
        self._finish()


def scale_pcm(data: bytes, pcm_format: str, volume: float) -> bytes:
    """Volume d'écoute appliqué aux échantillons (le flux partagé reste à 1)."""

    if volume >= 0.999 or not data:
        return data
    import numpy as np

    kinds = {"s16": (np.int16, 32767), "s32": (np.int32, 2147483647), "f32": (np.float32, 1.0)}
    if pcm_format not in kinds:
        return data
    dtype, limit = kinds[pcm_format]
    samples = np.frombuffer(data, dtype=dtype).astype(np.float64) * float(volume)
    return np.clip(samples, -limit, limit).astype(dtype).tobytes()


def decode_pcm(ffmpeg: str, path: str, rate: int, channels: int, pcm_format: str,
               max_seconds: float = PREVIEW_MAX_SECONDS) -> bytes:
    """Son décodé au format de la sortie (octets bruts), ``b""`` si échec."""

    fmt = _FFMPEG_FORMATS.get(pcm_format, "s16le")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        done = subprocess.run(
            [ffmpeg, "-v", "error", "-nostdin", "-t", f"{max_seconds:.1f}", "-i", path, "-vn",
             "-ac", str(int(channels)), "-ar", str(int(rate)), "-f", fmt, "-"],
            capture_output=True, timeout=20, creationflags=flags)
    except (OSError, subprocess.SubprocessError):
        return b""
    data = done.stdout
    frame = max(1, int(channels)) * {"u8": 1, "s16": 2, "s32": 4, "f32": 4}.get(pcm_format, 2)
    return data[: len(data) // frame * frame]


__all__ = ["SoundPreviewPlayer", "decode_pcm", "scale_pcm"]
