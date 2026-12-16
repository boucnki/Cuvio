"""V1.2.0 : applique la direction artistique Cuvio (encre + violet) aux couleurs de l'interface.

Bleu d'accent  -> violet de marque (teinte 262°, luminosité conservée) ;
gris bleutés sombres -> gris encre très légèrement violets (teinte 255°).
Les couleurs de contenu (types de clips, styles de sous-titres, marqueurs) ne sont pas touchées.
Usage : python recolor_cuvio.py [--dry-run]
"""
from __future__ import annotations

import colorsys
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SKIP = {"subtitle_styles.py", "subtitle_render.py", "marker.py", "subtitle_style_gallery.py"}
# Couleurs de clips (sémantique : vidéo = bleu) dans la timeline.
KEEP = {"#3975d5", "#5d92fa", "#8fb3ff", "#2b5aad"}
HEX = re.compile(r"#[0-9A-Fa-f]{6}\b")
RGBA = re.compile(r"QColor\((\d+),\s*(\d+),\s*(\d+)(,\s*\d+)?\)")


def shift(r: float, g: float, b: float) -> tuple[float, float, float] | None:
    h, l, s = colorsys.rgb_to_hls(r, g, b)
    deg = h * 360
    if 205 <= deg <= 232 and s > 0.45 and 0.25 < l < 0.82:      # accent
        return colorsys.hls_to_rgb(262 / 360, min(l * 1.0, 0.8), min(s, 0.92))
    if 200 <= deg <= 240 and 0.05 < s <= 0.45 and l < 0.40:      # gris sombres
        return colorsys.hls_to_rgb(255 / 360, l, min(s * 1.05, 0.42))
    return None


def hex_to_hex(value: str) -> str:
    if value.lower() in KEEP:
        return value
    r, g, b = (int(value[i:i + 2], 16) / 255 for i in (1, 3, 5))
    out = shift(r, g, b)
    if out is None:
        return value
    return "#%02x%02x%02x" % tuple(round(c * 255) for c in out)


def convert(text: str) -> str:
    text = HEX.sub(lambda m: hex_to_hex(m.group(0)), text)

    def rgba(m: re.Match) -> str:
        r, g, b = (int(m.group(i)) / 255 for i in (1, 2, 3))
        out = shift(r, g, b)
        if out is None:
            return m.group(0)
        nr, ng, ng2 = (round(c * 255) for c in out)
        return f"QColor({nr}, {ng}, {ng2}{m.group(4) or ''})"
    return RGBA.sub(rgba, text)


def main(dry: bool) -> None:
    targets = [ROOT / "resources" / "styles" / "dark.qss"]
    targets += [p for p in (ROOT / "src" / "cuvio" / "ui").glob("*.py") if p.name not in SKIP]
    changed = 0
    for path in targets:
        old = path.read_text(encoding="utf-8")
        new = convert(old)
        if new != old:
            changed += 1
            print(("[essai] " if dry else "") + str(path.relative_to(ROOT)))
            if not dry:
                path.write_text(new, encoding="utf-8")
    print(changed, "fichiers")


if __name__ == "__main__":
    main("--dry-run" in sys.argv)
