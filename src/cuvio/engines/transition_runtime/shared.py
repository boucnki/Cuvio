from __future__ import annotations

import os
from pathlib import Path
import threading

from .runtime import TransitionRuntime


_LOCK = threading.Lock()
_SHARED: TransitionRuntime | None = None


def default_transition_cache_root() -> Path:
    local = os.environ.get("LOCALAPPDATA", "").strip()
    root = Path(local) if local else Path.home() / ".cuvio"
    return root / "Cuvio" / "cache" / "transitions-v2"


def shared_transition_runtime() -> TransitionRuntime:
    """Return the one compositor/cache instance used by preview and export."""

    global _SHARED
    with _LOCK:
        if _SHARED is None:
            _SHARED = TransitionRuntime.create(default_transition_cache_root())
        return _SHARED
