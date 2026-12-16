from __future__ import annotations

from fractions import Fraction

MICROSECONDS_PER_SECOND = 1_000_000


def seconds_to_us(value: float) -> int:
    return max(0, round(value * MICROSECONDS_PER_SECOND))


def us_to_seconds(value: int) -> float:
    return max(0, value) / MICROSECONDS_PER_SECOND


def frame_duration_us(fps_num: int, fps_den: int = 1) -> Fraction:
    if fps_num <= 0 or fps_den <= 0:
        return Fraction(MICROSECONDS_PER_SECOND, 25)
    return Fraction(MICROSECONDS_PER_SECOND * fps_den, fps_num)


def snap_to_frame(value_us: int, fps_num: int, fps_den: int = 1) -> int:
    duration = frame_duration_us(fps_num, fps_den)
    frame = round(Fraction(max(0, value_us), 1) / duration)
    return round(frame * duration)


def frame_index_at(value_us: int, fps_num: int, fps_den: int = 1) -> int:
    """Index de l'image affichée à ``value_us`` (V0.9.0, règle unique).

    Une image couvre ``[début, début suivant[`` : on prend la partie entière.
    Les débuts d'image stockés en µs sont arrondis (1/30 s = 33 333,33 µs) :
    une marge d'1 µs évite qu'un début arrondi vers le bas retombe sur
    l'image précédente.
    """

    duration = frame_duration_us(fps_num, fps_den)
    return int((Fraction(max(0, int(value_us)) + 1, 1) / duration).__floor__())


def frame_start_us(index: int, fps_num: int, fps_den: int = 1) -> int:
    """Début (µs arrondi) de l'image ``index``."""

    return round(max(0, int(index)) * frame_duration_us(fps_num, fps_den))


def floor_to_frame(value_us: int, fps_num: int, fps_den: int = 1) -> int:
    """Ramène un temps au début de l'image qui le contient."""

    return frame_start_us(frame_index_at(value_us, fps_num, fps_den), fps_num, fps_den)


def format_time(value_us: int, show_milliseconds: bool = False) -> str:
    value_us = max(0, int(value_us))
    total_ms = value_us // 1_000
    total_seconds, milliseconds = divmod(total_ms, 1_000)
    minutes, seconds = divmod(total_seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if show_milliseconds:
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}.{milliseconds:03d}"
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def ruler_step_seconds(
    pixels_per_second: float,
    target_spacing_px: float = 90.0,
) -> int:
    """Return a readable major tick interval for the current timeline zoom."""
    pixels_per_second = max(0.01, float(pixels_per_second))
    required_seconds = target_spacing_px / pixels_per_second
    choices = (
        1,
        2,
        5,
        10,
        15,
        30,
        60,
        120,
        300,
        600,
        900,
        1_800,
        3_600,
        7_200,
    )
    return next((step for step in choices if step >= required_seconds), choices[-1])
