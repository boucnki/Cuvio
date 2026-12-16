from __future__ import annotations


MIN_VOLUME_DB = -60.0
MAX_VOLUME_DB = 6.0
PREVIEW_HEADROOM_DB = MAX_VOLUME_DB


def clamp_volume_db(volume_db: float) -> float:
    return max(MIN_VOLUME_DB, min(MAX_VOLUME_DB, float(volume_db)))


def gain_from_db(volume_db: float, muted: bool = False) -> float:
    if muted or volume_db <= MIN_VOLUME_DB:
        return 0.0
    return 10 ** (float(volume_db) / 20.0)


def preview_gain_from_db(volume_db: float, muted: bool = False) -> float:
    """Map clip gain into Qt's 0..1 output while preserving relative gain.

    Qt's standard audio output cannot exceed a linear gain of 1.0. Reserving
    6 dB of preview headroom makes the whole supported -60..+6 dB range
    audible and keeps changes above 0 dB meaningful during editing.
    """

    if muted or volume_db <= MIN_VOLUME_DB:
        return 0.0
    return min(1.0, gain_from_db(volume_db - PREVIEW_HEADROOM_DB))
