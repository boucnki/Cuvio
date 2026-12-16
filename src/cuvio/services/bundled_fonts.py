from __future__ import annotations

import sys
import threading
from dataclasses import dataclass
from pathlib import Path


BUNDLED_FONT_BUNDLE_ID = "gf-ofl-2026-10-05-v2"
WINDOWS_FONT_FALLBACK = "Segoe UI"


@dataclass(frozen=True, slots=True)
class BundledFont:
    family: str
    files: tuple[str, ...]
    license_file: str


BUNDLED_FONTS: tuple[BundledFont, ...] = (
    BundledFont(
        "Inter",
        ("Inter-Variable.ttf", "Inter-Italic-Variable.ttf"),
        "OFL-inter.txt",
    ),
    BundledFont("Manrope", ("Manrope-Variable.ttf",), "OFL-manrope.txt"),
    BundledFont("Oswald", ("Oswald-Variable.ttf",), "OFL-oswald.txt"),
    BundledFont(
        "Playfair Display",
        ("PlayfairDisplay-Variable.ttf", "PlayfairDisplay-Italic-Variable.ttf"),
        "OFL-playfairdisplay.txt",
    ),
    BundledFont(
        "Lora",
        ("Lora-Variable.ttf", "Lora-Italic-Variable.ttf"),
        "OFL-lora.txt",
    ),
    BundledFont(
        "Space Grotesk",
        ("SpaceGrotesk-Variable.ttf",),
        "OFL-spacegrotesk.txt",
    ),
    BundledFont(
        "Archivo Black",
        ("ArchivoBlack-Regular.ttf",),
        "OFL-archivoblack.txt",
    ),
    BundledFont(
        "JetBrains Mono",
        ("JetBrainsMono-Variable.ttf", "JetBrainsMono-Italic-Variable.ttf"),
        "OFL-jetbrainsmono.txt",
    ),
    # V0.4.8.3 — fonts of the 17 subtitle styles (free substitutes for the
    # commercial fonts of the Typulse references).
    BundledFont(
        "Poppins",
        ("Poppins-Bold.ttf", "Poppins-Black.ttf", "Poppins-BlackItalic.ttf"),
        "OFL-poppins.txt",
    ),
    BundledFont("Heebo", ("Heebo-SemiBold.ttf", "Heebo-Bold.ttf", "Heebo-ExtraBold.ttf"), "OFL-heebo.txt"),
    BundledFont(
        "Montserrat",
        ("Montserrat-Bold.ttf", "Montserrat-Black.ttf"),
        "OFL-montserrat.txt",
    ),
    BundledFont("Anton", ("Anton-Regular.ttf",), "OFL-anton.txt"),
    BundledFont(
        "Barlow Condensed",
        ("BarlowCondensed-BoldItalic.ttf", "BarlowCondensed-BlackItalic.ttf"),
        "OFL-barlowcondensed.txt",
    ),
    BundledFont("Raleway", ("Raleway-BlackItalic.ttf",), "OFL-raleway.txt"),
    BundledFont(
        "Permanent Marker",
        ("PermanentMarker-Regular.ttf",),
        "APACHE-permanentmarker.txt",
    ),
    BundledFont(
        "Sofia Sans Extra Condensed",
        ("SofiaSansExtraCondensed-BlackItalic.ttf",),
        "OFL-sofiasansextracondensed.txt",
    ),
    BundledFont("Bangers", ("Bangers-Regular.ttf",), "OFL-bangers.txt"),
    BundledFont("Unbounded", ("Unbounded-ExtraBold.ttf",), "OFL-unbounded.txt"),
)

BUNDLED_FONT_FAMILIES = tuple(item.family for item in BUNDLED_FONTS)
_BUNDLED_FAMILY_KEYS = {item.casefold() for item in BUNDLED_FONT_FAMILIES}
_registration_lock = threading.Lock()
_registration_result: dict[str, tuple[str, ...]] | None = None


def resource_root() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / "resources"  # type: ignore[attr-defined]
    return Path(__file__).resolve().parents[3] / "resources"


def bundled_font_directory() -> Path:
    return resource_root() / "fonts"


def is_bundled_font(family: str) -> bool:
    return str(family).strip().casefold() in _BUNDLED_FAMILY_KEYS


def ensure_bundled_fonts_registered() -> dict[str, tuple[str, ...]]:
    """Register packaged fonts privately in the current Qt process once."""

    global _registration_result
    with _registration_lock:
        if _registration_result is not None:
            return dict(_registration_result)
        try:
            from PySide6.QtGui import QFontDatabase
            from PySide6.QtWidgets import QApplication
        except ImportError:
            _registration_result = {}
            return {}
        if QApplication.instance() is None:
            return {}

        root = bundled_font_directory()
        loaded: dict[str, list[str]] = {
            item.family: [] for item in BUNDLED_FONTS
        }
        for item in BUNDLED_FONTS:
            for filename in item.files:
                path = root / filename
                if not path.is_file():
                    continue
                font_id = QFontDatabase.addApplicationFont(str(path))
                if font_id < 0:
                    continue
                loaded[item.family].extend(
                    str(name) for name in QFontDatabase.applicationFontFamilies(font_id)
                )
        _registration_result = {
            family: tuple(dict.fromkeys(names))
            for family, names in loaded.items()
            if names
        }
        return dict(_registration_result)


def bundled_fonts_complete() -> bool:
    root = bundled_font_directory()
    return all(
        (root / filename).is_file()
        for item in BUNDLED_FONTS
        for filename in item.files
    ) and all(
        (root / "licenses" / item.license_file).is_file()
        for item in BUNDLED_FONTS
    )


def qt_font_family(requested: str) -> str:
    """Return a stable family, falling back explicitly when unavailable."""

    requested = str(requested or WINDOWS_FONT_FALLBACK).strip()
    registrations = ensure_bundled_fonts_registered()
    if is_bundled_font(requested):
        for canonical, actual_names in registrations.items():
            if canonical.casefold() == requested.casefold() and actual_names:
                # Google Fonts metadata uses the canonical family as the first
                # name. Returning what Qt actually registered avoids aliases.
                return actual_names[0]
        return WINDOWS_FONT_FALLBACK
    try:
        from PySide6.QtGui import QFontDatabase

        available = {name.casefold(): name for name in QFontDatabase.families()}
    except ImportError:
        return requested
    return available.get(requested.casefold(), WINDOWS_FONT_FALLBACK)
