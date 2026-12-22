"""V1.2.0 : direction artistique (violet Cuvio, écran de démarrage, à propos avec logo)."""
from __future__ import annotations

import colorsys
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
QSS = (ROOT / "resources" / "styles" / "dark.qss").read_text(encoding="utf-8")


def _hue(hex_color: str) -> float:
    r, g, b = (int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5))
    return colorsys.rgb_to_hls(r, g, b)[0] * 360


def test_version():
    import cuvio
    assert cuvio.__version__.startswith(("1.2", "1.3", "1.4", "1.5", "1.6", "1.7", "1.8", "1.9", "1.10", "1.11", "1.12", "1.13"))


def test_stylesheet_has_violet_accent_and_no_blue_accent():
    assert "#2f6fed" not in QSS.lower() and "#4c82ed" not in QSS.lower()
    accents = [c for c in re.findall(r"#[0-9a-fA-F]{6}\b", QSS) if 255 <= _hue(c) <= 275]
    assert len(accents) >= 8


def test_recolor_script_is_idempotent_and_keeps_clip_colours():
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "recolor", ROOT / "developpement" / "dev" / "recolor_cuvio.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.hex_to_hex("#2f6fed") != "#2f6fed"
    assert module.hex_to_hex("#3975d5") == "#3975d5"   # clip vidéo : bleu conservé
    once = module.convert(QSS)
    assert module.convert(once) == once


def test_clip_colours_are_unchanged():
    timeline = (ROOT / "src" / "cuvio" / "ui" / "timeline_view.py").read_text(encoding="utf-8")
    assert "#3975d5" in timeline and "#5d92fa" in timeline


def test_splash_and_about_use_the_logo():
    splash = ROOT / "resources" / "icons" / "cuvio-splash.png"
    assert splash.is_file() and splash.stat().st_size > 10_000
    app = (ROOT / "src" / "cuvio" / "app.py").read_text(encoding="utf-8")
    assert "_show_splash" in app and "splash.finish(window)" in app
    window = (ROOT / "src" / "cuvio" / "ui" / "main_window.py").read_text(encoding="utf-8")
    assert "cuvio.png" in window and "setIconPixmap" in window
