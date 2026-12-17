"""V1.3.0 : taille du PC (fils du processeur, mémoire) pour doser le travail en parallèle.

Les outils lançaient jusqu'à 4 décodages FFmpeg à la fois quel que soit le PC : très bien
sur un 8 cœurs, mais un portable 2 cœurs / 8 Go saturait (interface figée, mémoire pleine).
"""

from __future__ import annotations

import os
import sys
from functools import lru_cache


def cpu_threads() -> int:
    try:
        return max(1, len(os.sched_getaffinity(0)))     # Linux : cœurs vraiment autorisés
    except (AttributeError, OSError):
        return max(1, os.cpu_count() or 2)


@lru_cache(maxsize=1)
def ram_gb() -> float:
    """Mémoire vive totale (Go) ; 8 si inconnue."""

    try:
        if sys.platform == "win32":
            import ctypes

            class _Status(ctypes.Structure):
                _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong),
                            ("total", ctypes.c_ulonglong), ("avail", ctypes.c_ulonglong),
                            ("total_page", ctypes.c_ulonglong), ("avail_page", ctypes.c_ulonglong),
                            ("total_virtual", ctypes.c_ulonglong),
                            ("avail_virtual", ctypes.c_ulonglong),
                            ("avail_extended", ctypes.c_ulonglong)]

            status = _Status()
            status.length = ctypes.sizeof(_Status)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return status.total / 1024 ** 3
        else:
            with open("/proc/meminfo", encoding="ascii") as handle:
                for line in handle:
                    if line.startswith("MemTotal:"):
                        return int(line.split()[1]) / 1024 ** 2
    except Exception:  # noqa: BLE001
        pass
    return 8.0


def parallel_jobs(limit: int = 4, *, heavy: bool = False) -> int:
    """Travaux FFmpeg à lancer en même temps : la moitié des fils, moins si la
    mémoire est juste (« heavy » : décodage d'images en grand)."""

    jobs = max(1, min(limit, cpu_threads() // 2))
    if heavy and ram_gb() < 12:
        jobs = min(jobs, 2)
    if ram_gb() < 6:
        jobs = 1
    return jobs


def is_modest() -> bool:
    return cpu_threads() <= 4 or ram_gb() < 8


__all__ = ["cpu_threads", "ram_gb", "parallel_jobs", "is_modest"]
