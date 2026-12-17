"""V1.3.0 : fenêtres à la taille de l'écran (portables 1366x768 à 125 %, écrans 720p…).

Plusieurs fenêtres s'ouvraient en 1200x820 avec une hauteur minimale de 600 à 620 points :
sur un portable courant (1366x768 à 125 % = environ 1093x575 utiles), le bas de la fenêtre
(boutons Valider/Annuler) sortait de l'écran et ne pouvait pas être atteint.
"""

from __future__ import annotations

MARGIN = 24


def available_size(widget=None) -> tuple[int, int] | None:
    try:
        from PySide6.QtGui import QGuiApplication

        screen = (widget.screen() if widget is not None else None) or QGuiApplication.primaryScreen()
        if screen is None:
            return None
        area = screen.availableGeometry()
        return max(320, area.width() - MARGIN), max(240, area.height() - MARGIN)
    except Exception:  # noqa: BLE001
        return None


def fit_window(widget, width: int, height: int, min_width: int | None = None,
               min_height: int | None = None) -> None:
    """``resize`` + ``setMinimumSize`` sans jamais dépasser l'écran disponible."""

    room = available_size(widget)
    max_w, max_h = room if room else (width, height)
    if min_width is not None or min_height is not None:
        widget.setMinimumSize(min(int(min_width or 0), max_w), min(int(min_height or 0), max_h))
    widget.resize(min(int(width), max_w), min(int(height), max_h))


def fit_height(widget, wanted: int, reserve: int = 220) -> int:
    """Hauteur d'une zone intérieure qui laisse ``reserve`` points au reste."""

    room = available_size(widget)
    return min(int(wanted), max(200, room[1] - reserve)) if room else int(wanted)


__all__ = ["available_size", "fit_window", "fit_height"]
