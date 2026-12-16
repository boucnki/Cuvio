"""V0.22 : son automatique des transitions (whoosh, flash, glitch…).

Comme le font les monteurs : un whoosh sous un whip pan, un déclic sous un
flash, un grésillement sous un glitch. Le son est posé pour que son moment le
plus fort tombe sur la coupe. Les fondus restent silencieux.
"""

from __future__ import annotations

import subprocess
from functools import lru_cache
from pathlib import Path

from cuvio.core.xfade_catalog import XFADE_CATALOG

_FLASH = {"xf_flash", "lt_double_flash"}
_GLITCH = {"xf_glitch", "xf_pixelize", "pro_rgb_split", "pro_vhs", "pro_datamosh"}
_FAST = {"mv_whip_left", "mv_whip_right", "mv_whip_up", "mv_whip_down", "cinema_shutter",
         "pro_film_roll"}
_SILENT_FAMILIES = {"Fondus"}


def sound_for(kind: str) -> tuple[str, float] | None:
    """(fichier du pack, volume en dB) pour cette transition, ou None."""

    kind = str(kind)
    item = XFADE_CATALOG.get(kind)
    if item is None or item.family in _SILENT_FAMILIES:
        return None
    if kind in _FLASH:
        return "meme-flash-d-appareil-photo.ogg", -8.0
    if kind in _GLITCH:
        return "glitch.ogg", -10.0
    if kind in _FAST:
        return "whoosh-rapide.ogg", -6.0
    if kind == "pro_speed_ramp":
        return "meme-whoosh-cinematique.ogg", -8.0
    if item.family == "Lumière":
        return "whoosh-grave.ogg", -12.0
    if item.family in ("Mouvement rapide", "Glissements", "Zooms et mouvements"):
        return "whoosh.ogg", -6.0
    return "whoosh.ogg", -11.0


SOUND_FILES = frozenset({"meme-flash-d-appareil-photo.ogg", "glitch.ogg", "whoosh-rapide.ogg",
                         "meme-whoosh-cinematique.ogg", "whoosh-grave.ogg", "whoosh.ogg"})


def sound_path(name: str) -> Path:
    from cuvio.services.sound_library import default_pack_folder

    return default_pack_folder() / name


@lru_cache(maxsize=32)
def peak_offset_us(path: str) -> int:
    """Moment le plus fort du son (enveloppe sur 20 ms)."""

    try:
        from cuvio.infrastructure.ffmpeg_tools import HIDDEN_PROCESS_FLAGS, FFmpegTools

        tools = FFmpegTools.locate()
        if not tools.ffmpeg:
            return 0
        done = subprocess.run(
            [tools.ffmpeg, "-v", "error", "-i", str(path), "-ac", "1", "-ar", "8000",
             "-f", "s16le", "-"],
            capture_output=True, timeout=20, creationflags=HIDDEN_PROCESS_FLAGS)
        import numpy as np

        samples = np.frombuffer(done.stdout, np.int16).astype(np.float32)
        if samples.size < 160:
            return 0
        window = 160
        usable = samples.size // window * window
        energy = (samples[:usable].reshape(-1, window) ** 2).mean(axis=1)
        return int(int(np.argmax(energy)) * window / 8000 * 1_000_000 + 10_000)
    except Exception:  # noqa: BLE001 - au pire : début du son
        return 0


__all__ = ["SOUND_FILES", "sound_for", "sound_path", "peak_offset_us"]
