"""V0.20 : vignettes animées de la bibliothèque de transitions.

Une bande PNG par transition (12 images 160×90 côte à côte), calculée avec le
même graphe FFmpeg que l'aperçu et l'export (``combine_filters``). À relancer
quand le catalogue change :

    PYTHONPATH=src python developpement/dev/generer_apercus_transitions.py
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from cuvio.core.xfade_catalog import XFADE_CATALOG, combine_filters  # noqa: E402

W, H, FRAMES = 320, 180, 12
OUT = ROOT / "resources" / "transition_previews"
# anciennes transitions gardées (rendu d'avant) : vignette approchée
OLD = {"fade_black": "fadeblack", "fade_white": "fadewhite"}


def card(kind: str) -> np.ndarray:
    y, x = np.mgrid[0:H, 0:W].astype(np.float32)
    if kind == "a":     # chaud : dégradé orange + bandes
        r = 235 - 40 * y / H
        g = 120 + 60 * x / W
        b = 40 + 25 * ((x + y) // 22 % 2)
        mask = ((x - W * 0.3) ** 2 + (y - H * 0.5) ** 2) < (H * 0.26) ** 2
        r[mask], g[mask], b[mask] = 255, 236, 180
    else:               # froid : bleu + cercles
        r = 30 + 30 * x / W
        g = 90 + 60 * y / H
        b = 210 + 30 * x / W
        rings = (np.hypot(x - W * 0.7, y - H * 0.5) // 14 % 2) == 0
        r[rings] += 25
        g[rings] += 35
        b[rings] += 20
        bar = (np.abs(x - W * 0.7) < 6) | (np.abs(y - H * 0.5) < 6)
        r[bar], g[bar], b[bar] = 245, 250, 255
    return np.clip(np.dstack([r, g, b]), 0, 255).astype(np.uint8)


def main() -> int:
    try:   # V0.22 : le texte de « Révélation par un texte » est dessiné par Qt
        from PySide6.QtGui import QGuiApplication

        _app = QGuiApplication.instance() or QGuiApplication([])  # noqa: F841
    except ImportError:
        pass
    OUT.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp())
    for name in ("a", "b"):
        (work / f"{name}.rgb").write_bytes(card(name).tobytes() * 12)
    duration = FRAMES / 12
    kinds = list(XFADE_CATALOG) + list(OLD)
    for kind in kinds:
        head = ["[0]fps=12/1,format=rgba,trim=duration=1,setpts=PTS-STARTPTS[sa]",
                "[1]fps=12/1,format=rgba,trim=duration=1,setpts=PTS-STARTPTS[sb]"]
        if kind in OLD:
            mix = [f"[sa]format=gbrap[pa]", f"[sb]format=gbrap[pb]",
                   f"[pa][pb]xfade=transition={OLD[kind]}:duration=1:offset=0,format=rgba[t]"]
        else:
            mix = combine_filters(kind, "sa", "sb", "t", width=W, height=H, fps="12/1",
                                  duration_s=duration, prefix="p")
        graph = ";".join(head + mix + [f"[t]format=rgb24,scale=160:90,tile={FRAMES}x1[o]"])
        command = ["ffmpeg", "-v", "error", "-y"]
        for name in ("a", "b"):
            command += ["-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", "12",
                        "-i", str(work / f"{name}.rgb")]
        command += ["-filter_complex", graph, "-map", "[o]", "-frames:v", "1",
                    "-q:v", "5", str(OUT / f"{kind}.jpg")]
        done = subprocess.run(command, capture_output=True, text=True)
        if done.returncode:
            print(kind, done.stderr[-400:])
            return 1
    print(f"{len(kinds)} vignettes dans {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
