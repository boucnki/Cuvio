"""Drain decoder diagnostics without blocking the raw audio/video pipes."""
from __future__ import annotations

import threading
from typing import BinaryIO


class StderrTail:
    def __init__(self, stream: BinaryIO | None, capacity: int = 65536) -> None:
        self._stream = stream
        self._capacity = max(1, int(capacity))
        self._data = bytearray()
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._drain, daemon=True,
                                        name="cuvio-decoder-stderr")
        self._thread.start()

    def _drain(self) -> None:
        if self._stream is None:
            return
        try:
            while chunk := self._stream.read(4096):
                with self._lock:
                    self._data.extend(chunk)
                    if len(self._data) > self._capacity:
                        del self._data[:-self._capacity]
        except (OSError, ValueError):
            pass

    def text(self) -> str:
        # Called after process exit; bound the wait if a descendant holds a pipe.
        self._thread.join(timeout=0.2)
        with self._lock:
            return bytes(self._data).decode("utf-8", errors="replace").strip()
