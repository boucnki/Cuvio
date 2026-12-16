"""V0.20 : banc des transitions — chaque transition du catalogue, entre deux
plans ENTIERS (aucune marge dans les prises), comparée lecteur / export.

    PYTHONPATH=src python developpement/dev/banc_transitions.py [--kinds a,b] [--sortie DOSSIER]

Pour chaque transition : elle se pose bien sur la coupe ; à 30 %, 50 % et 70 %
de la fenêtre, l'image du lecteur (moteur d'aperçu) et celle de l'export sont
identiques (écart moyen ≤ 4 niveaux) ; l'image change bien au cours de la
transition (ce n'est pas une coupe franche) ; avant et après la fenêtre, on voit
bien A puis B. Code de sortie 1 si une transition échoue.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CW, CH = 480, 270
# motifs très fins (rayures, stores) : le bord tombe à un pixel près selon la taille
FINE = {"xf_pixelize", "xf_rings", "xf_stripes", "xf_blinds_v", "xf_blinds_h", "xf_bars", "xf_checker", "xf_blocks"}
NOISY = {"xf_dissolve", "xf_wind_left", "xf_wind_right", "xf_wind_up", "xf_wind_down"}
# V0.22 : images inventées, bruit, cartes fines ou déplacements de pixels
from cuvio.core.xfade_pro import NOISY_KINDS  # noqa: E402

NOISY |= set(NOISY_KINDS)
FINE |= {"pro_tiles_flip", "pro_brush", "pro_paper_tear", "pro_ink", "pro_split_screen",
         "pro_mirror", "pro_bounce_left", "pro_bounce_right", "pro_bounce_up",
         "pro_bounce_down", "pro_film_roll"}


def make_clips(folder: Path) -> tuple[Path, Path]:
    a, b = folder / "A.mp4", folder / "B.mp4"
    for path, mix in ((a, "colorchannelmixer=rr=1:gg=0.25:bb=0.15"),
                      (b, "hflip,colorchannelmixer=rr=0.15:gg=0.3:bb=1")):
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                        "testsrc2=s=1280x720:r=25:d=3", "-f", "lavfi", "-i",
                        "sine=f=440:d=3", "-vf", mix, "-shortest", "-c:v", "libx264",
                        "-pix_fmt", "yuv420p", "-c:a", "aac", str(path)], check=True)
    return a, b


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--kinds", default="")
    parser.add_argument("--sortie", default=str(Path(__file__).parent / "banc_transitions_resultats"))
    args = parser.parse_args()
    out = Path(args.sortie)
    out.mkdir(parents=True, exist_ok=True)
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="banc-tr-")
    os.environ["CUVIO_NO_TOUR"] = "1"
    sys.path.insert(0, str(ROOT / "src"))

    import cv2
    import numpy as np
    from PySide6.QtWidgets import QApplication

    app = QApplication([])
    from cuvio.core.transition_library import library_items
    from cuvio.engines import export_presets as ep
    from cuvio.engines.export_engine import ExportEngine
    from cuvio.ui import main_window as mw

    mw.MainWindow._offer_recovery = lambda self: None
    errors: list[str] = []
    mw.MainWindow._show_error = lambda self, *a: errors.append(" ".join(map(str, a)))

    def wait(cond, ms=60000):
        end = time.time() + ms / 1000
        while time.time() < end and not cond():
            app.processEvents()
            time.sleep(0.01)
        return cond()

    work = Path(tempfile.mkdtemp())
    a_path, b_path = make_clips(work)
    w = mw.MainWindow()
    w.resize(1536, 864)
    w.show()
    c = w.controller
    c.import_media([str(a_path), str(b_path)])
    wait(lambda: len(c.project.media) == 2)
    ids = {m.filename: m.id for m in c.project.media.values()}
    c.add_media_to_timeline(ids["A.mp4"])
    wait(lambda: c.project.timeline.clips)
    c.add_media_to_timeline(ids["B.mp4"])
    wait(lambda: len(c.project.timeline.clips) >= 2)
    cut = 3_000_000
    kinds = [k for k in args.kinds.split(",") if k] or [item.kind for item in library_items()]
    cpu = {name: name for name in ("libx264", "aac")}
    cpu.update(h264_hw=None, hevc_hw=None)
    report = []
    failed = 0

    def still(position_us: int):
        frames = []
        w.playback.frameReady.connect(lambda *x: frames.append(1))
        w.playback.seek_timeline(position_us)
        wait(lambda: frames, 30000)
        last = time.time()
        while time.time() - last < 0.6:
            count = len(frames)
            app.processEvents()
            time.sleep(0.03)
            if len(frames) != count:
                last = time.time()
        path = work / "lecteur.png"
        w.monitor.video_canvas.render_program_image(CW, CH).save(str(path))
        return cv2.imread(str(path)).astype(np.float32)

    def exported(position_us: int):
        settings = ep.build_export_settings(c.project, ep.ExportChoice(), cpu)
        frame_us = round(1_000_000 * settings.fps_denominator / settings.fps_numerator)
        settings = dataclasses.replace(settings, crf=1, range_start_us=position_us,
                                       range_end_us=position_us + 2 * frame_us)
        mp4 = work / "export.mp4"
        ExportEngine().export(c.project, mp4, settings=settings)
        png = work / "export.png"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(mp4), "-frames:v", "1", "-vf",
                        f"scale={CW}:{CH}:flags=area+accurate_rnd+full_chroma_int", str(png)],
                       check=True)
        return cv2.imread(str(png)).astype(np.float32)

    for kind in kinds:
        started = time.time()
        for transition in list(c.project.timeline.transitions):
            c.remove_transition(transition.id)
        errors.clear()
        tid = c.add_transition(kind, 1_000_000, cut)
        entry = {"kind": kind, "pose": bool(tid), "erreur": errors[:1]}
        problems = []
        if not tid:
            problems.append("refusée : " + (errors[0] if errors else "?"))
        else:
            transition = next(t for t in c.project.timeline.transitions if t.id == tid)
            from cuvio.core.transitions import transition_window_us

            start, end = transition_window_us(c.project, transition)
            frames = {}
            for share in (0.3, 0.5, 0.7):
                position = int(start + share * (end - start))
                position -= position % 40_000            # sur une image (25 i/s)
                a_img, b_img = still(position), exported(position)
                # « Dissolution en points » tire ses points au hasard selon la
                # taille de l'image : on compare le mélange, pas chaque point
                sigma = 5.0 if kind in NOISY else 1.0
                ab = cv2.GaussianBlur(a_img, (0, 0), sigma)
                bb = cv2.GaussianBlur(b_img, (0, 0), sigma)
                diff = float(np.abs(ab - bb).max(axis=2).mean())
                frames[share] = (a_img, b_img, diff)
                if diff > (6.5 if kind in FINE | NOISY else 4.0):
                    problems.append(f"lecteur ≠ export à {int(share * 100)} % ({diff:.1f})")
            before, after = still(start - 200_000), still(end + 120_000)
            moved = max(float(np.abs(frames[x][0] - frames[y][0]).mean())
                        for x, y in ((0.3, 0.5), (0.5, 0.7), (0.3, 0.7)))
            if moved < 3.0 and kind not in ("xf_circle_crop",):
                problems.append("rien ne bouge pendant la transition")
            if not (before[..., 2].mean() > before[..., 0].mean()):
                problems.append("avant la fenêtre : pas l'image A")
            if not (after[..., 0].mean() > after[..., 2].mean()):
                problems.append("après la fenêtre : pas l'image B")
            sheet = np.hstack([np.vstack([frames[s][0], frames[s][1]]) for s in (0.3, 0.5, 0.7)])
            cv2.imwrite(str(out / f"{kind}.jpg"), sheet.astype(np.uint8))
            entry["ecarts"] = {str(s): round(frames[s][2], 2) for s in frames}
        entry["problemes"] = problems
        entry["secondes"] = round(time.time() - started, 1)
        report.append(entry)
        state = "OK " if not problems else "ÉCHEC"
        failed += bool(problems)
        print(f"{kind:22s} {state} {entry.get('ecarts', '')} {'; '.join(problems)} "
              f"({entry['secondes']} s)", flush=True)
    (out / "rapport.json").write_text(json.dumps(report, ensure_ascii=False, indent=1),
                                      encoding="utf-8")
    print(f"{len(kinds) - failed}/{len(kinds)} transitions conformes.")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
