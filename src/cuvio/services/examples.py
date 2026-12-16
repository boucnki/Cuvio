"""Exemples fournis avec Cuvio (V0.14.5) : dossier ``exemples`` à la racine."""

from __future__ import annotations

import os
import sys
from pathlib import Path

EXAMPLE_VIDEO = "exemple-video.mp4"
EXAMPLE_VOICE = "voix-a-nettoyer.wav"


def examples_dir() -> Path:
    override = os.environ.get("CUVIO_EXAMPLES")
    if override:
        return Path(override)
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / "exemples"  # type: ignore[attr-defined]
    return Path(__file__).resolve().parents[3] / "exemples"


def example_video() -> Path | None:
    path = examples_dir() / EXAMPLE_VIDEO
    return path if path.is_file() else None


__all__ = ["EXAMPLE_VIDEO", "EXAMPLE_VOICE", "example_video", "examples_dir"]
