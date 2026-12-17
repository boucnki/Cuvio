"""Exemples fournis avec Cuvio (V0.14.5) : dossier ``exemples`` à la racine."""

from __future__ import annotations

import os
import sys
from functools import lru_cache
from pathlib import Path

EXAMPLE_VIDEO = "exemple-video.mp4"
EXAMPLE_VOICE = "voix-a-nettoyer.wav"


def examples_dir() -> Path:
    override = os.environ.get("CUVIO_EXAMPLES")
    if override:
        return Path(override)
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / "exemples"  # type: ignore[attr-defined]
    return _installed_examples()


@lru_cache(maxsize=1)
def _installed_examples() -> Path:
    # V1.5.0 : ``resolve()`` coûtait jusqu'à 0,4 s sous Windows (antivirus) et
    # tournait à chaque mise à jour des menus.
    return Path(__file__).resolve().parents[3] / "exemples"


def example_video() -> Path | None:
    path = examples_dir() / EXAMPLE_VIDEO
    return path if path.is_file() else None


__all__ = ["EXAMPLE_VIDEO", "EXAMPLE_VOICE", "example_video", "examples_dir"]
