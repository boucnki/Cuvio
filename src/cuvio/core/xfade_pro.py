"""V0.22 : transitions professionnelles (demande de Clément, 2026-12-13).

Même principe que ``xfade_catalog`` : deux flux RGBA plein cadre ``[a]`` (le
plan qui part) et ``[b]`` (le plan qui arrive), de même durée, mêlés par des
filtres FFmpeg dans le MÊME graphe pour l'aperçu et l'export.

- **Morph cut** : comme dans Premiere, raccord invisible dans une interview —
  les images entre la dernière de A et la première de B sont inventées par
  interpolation de mouvement (``minterpolate``).
- **Mise au point** : A devient flou, B revient net.
- **Zoom arrière**, **zoom dans un détail** (point réglable).
- **Glissements élastiques** : le plan dépasse un peu sa place puis revient.
- **Rétro** : séparation RVB, VHS, saut de pellicule, datamosh.
- **Matières** : encre, fumée, coup de pinceau, papier déchiré.
- **Écran partagé**, **tuiles qui se retournent**.
- **Déformations** : kaléidoscope, miroir, objectif déformant, goutte d'eau.
- **Révélations** : passage derrière le sujet (détourage du plan A), à travers
  un texte, à travers un logo.
- **Rampe de vitesse** : ralenti avant la coupe, accélération après.

Les cartes qui bougent (fumée, goutte d'eau) sont calculées sur une petite
image puis agrandies : même rendu à toutes les tailles et peu coûteux en 4K.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path

PRO_FAMILIES = ("Rétro", "Matières", "Déformations", "Révélations")

# (identifiant, nom, famille, mode, option)
PRO_ENTRIES: tuple[tuple[str, str, str, str, str], ...] = (
    ("pro_morph_cut", "Morph cut (raccord invisible)", "Fondus", "morph", ""),
    ("pro_focus", "Mise au point", "Fondus", "focus", ""),
    ("pro_zoom_out", "Zoom arrière", "Zooms et mouvements", "zoomout", ""),
    ("pro_zoom_point", "Zoom dans un détail", "Zooms et mouvements", "zoompoint", ""),
    ("pro_bounce_left", "Glissement élastique vers la gauche", "Glissements", "bounce", "left"),
    ("pro_bounce_right", "Glissement élastique vers la droite", "Glissements", "bounce", "right"),
    ("pro_bounce_up", "Glissement élastique vers le haut", "Glissements", "bounce", "up"),
    ("pro_bounce_down", "Glissement élastique vers le bas", "Glissements", "bounce", "down"),
    ("pro_speed_ramp", "Rampe de vitesse", "Mouvement rapide", "ramp", ""),
    ("pro_rgb_split", "Séparation RVB", "Rétro", "rgbsplit", ""),
    ("pro_vhs", "VHS", "Rétro", "vhs", ""),
    ("pro_film_roll", "Saut de pellicule", "Rétro", "filmroll", ""),
    ("pro_datamosh", "Datamosh", "Rétro", "datamosh", ""),
    ("pro_ink", "Encre", "Matières", "ink", ""),
    ("pro_smoke", "Fumée", "Matières", "smoke", ""),
    ("pro_brush", "Coup de pinceau", "Matières", "brush", ""),
    ("pro_paper_tear", "Papier déchiré", "Matières", "tear", ""),
    ("pro_split_screen", "Écran partagé", "Formes", "split3", ""),
    ("pro_tiles_flip", "Tuiles qui se retournent", "Formes", "tiles", ""),
    ("pro_kaleidoscope", "Kaléidoscope", "Déformations", "kaleido", ""),
    ("pro_mirror", "Miroir", "Déformations", "mirror", ""),
    ("pro_lens", "Objectif déformant", "Déformations", "lens", ""),
    ("pro_ripple", "Goutte d'eau", "Déformations", "ripple", ""),
    ("pro_behind_subject", "Passage derrière le sujet", "Révélations", "subject", ""),
    ("pro_text_reveal", "Révélation par un texte", "Révélations", "textreveal", ""),
    ("pro_logo_reveal", "Révélation par un logo", "Révélations", "logoreveal", ""),
)

PRO_MODES = frozenset(entry[3] for entry in PRO_ENTRIES)
# transitions qui ont des réglages en plus (fenêtre Propriétés, Claude)
PARAMETER_KINDS = {
    "pro_zoom_point": ("point_x", "point_y"),
    "pro_text_reveal": ("text",),
    "pro_logo_reveal": ("logo_path",),
}
DEFAULT_PARAMETERS = {"point_x": 50.0, "point_y": 40.0, "text": "CUVIO", "logo_path": ""}
# calcul plus long (images inventées, cartes par image)
HEAVY_MODES = frozenset({"morph"})
# dépendent de la taille de l'image (banc : comparaison plus souple)
NOISY_KINDS = frozenset({"pro_morph_cut", "pro_datamosh", "pro_vhs", "pro_ripple",
                         "pro_lens", "pro_kaleidoscope", "pro_text_reveal", "pro_logo_reveal",
                         "pro_focus", "pro_speed_ramp"})


def _frame(fps: str) -> float:
    try:
        num, den = str(fps).split("/", 1)
        return max(1e-3, int(den) / max(1, int(num)))
    except (TypeError, ValueError):
        return 1 / 25


def _ease(p: str) -> str:
    """Accélère puis freine (0 → 1)."""
    return f"if(lt({p},0.5),4*pow({p},3),1-pow(-2*{p}+2,3)/2)"


def _back(p: str) -> str:
    """Freine en dépassant un peu (0 → ~1.08 → 1)."""
    return f"(1+2.70158*pow({p}-1,3)+1.70158*pow({p}-1,2))"


def _ramp(d: float, start: float, length: float, size: str, fps: str, *, white_first=False) -> str:
    """Niveau (gris) qui monte de 0 à 1 entre ``start`` et ``start+length``."""
    return (f"color=c=white:s={size}:r={fps}:d={d:.6f},format=gray,"
            f"fade=t=in:st={max(0.0, start):.6f}:d={max(0.02, length):.6f}")


def _cut(lines, a, b, out, fps, d, p, *, at=0.5, blend=0.0):
    from cuvio.core.xfade_catalog import _cut as base_cut

    base_cut(lines, a, b, out, fps, d, p, at=at, blend=blend)


def _pulse(d, **kw):
    from cuvio.core.xfade_catalog import _pulse as base_pulse

    return base_pulse(d, **kw)


def _static_map(expr: str, size: str, fps: str, d: float, label: str) -> str:
    return (f"color=c=black:s={size}:r={fps}:d={d:.6f},format=gray,"
            f"trim=end_frame=1,geq=lum='{expr}',"
            f"loop=loop=-1:size=1:start=0,fps={fps},"
            f"trim=duration={d:.6f},setpts=PTS-STARTPTS,format=gbrap[{label}]")


def _small_size(width: int, height: int, long_side: int = 192) -> tuple[int, int]:
    if width >= height:
        w = long_side
        h = max(2, int(round(long_side * height / max(1, width) / 2)) * 2)
    else:
        h = long_side
        w = max(2, int(round(long_side * width / max(1, height) / 2)) * 2)
    return w, h


def _threshold(lines, m, q, b, a, out):
    lines.append(f"[{m}][{q}][{b}][{a}]threshold,format=rgba[{out}]")


# -- masques (texte, logo) -------------------------------------------------------------------


def _mask_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    folder = Path(base) / "Cuvio" / "cache" / "transition_masks"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _escape(path: Path) -> str:
    return str(path).replace("\\", "/").replace(":", "\\:").replace("'", "\\'\\''")


def reveal_mask(width: int, height: int, *, text: str = "", logo_path: str = "") -> tuple[Path, float, float] | None:
    """Image blanche sur noir (texte en gras, ou logo) à la taille de la
    séquence, et le point (fractions) où zoomer : au cœur d'une lettre / du
    logo, pour que l'écran finisse entièrement dans la forme."""

    key = hashlib.sha1(f"{width}x{height}|{text}|{logo_path}|v1".encode()).hexdigest()[:16]
    target = _mask_dir() / f"{key}.png"
    point = _mask_dir() / f"{key}.txt"
    if target.is_file() and point.is_file():
        try:
            fx, fy = (float(v) for v in point.read_text().split())
            return target, fx, fy
        except (OSError, ValueError):
            pass
    try:
        from PySide6.QtCore import QRectF, Qt
        from PySide6.QtGui import QColor, QFont, QFontMetricsF, QGuiApplication, QImage, QPainter
    except ImportError:
        return None
    if QGuiApplication.instance() is None:
        return None
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(QColor("black"))
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    drawn = False
    if logo_path and Path(logo_path).is_file():
        logo = QImage(str(logo_path))
        if not logo.isNull():
            box = QRectF(0, 0, width * 0.6, height * 0.6)
            scaled = logo.scaled(int(box.width()), int(box.height()),
                                 Qt.AspectRatioMode.KeepAspectRatio,
                                 Qt.TransformationMode.SmoothTransformation)
            if scaled.hasAlphaChannel():
                silhouette = QImage(scaled.size(), QImage.Format.Format_ARGB32)
                silhouette.fill(QColor("white"))
                mp = QPainter(silhouette)
                mp.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
                mp.drawImage(0, 0, scaled)
                mp.end()
                scaled = silhouette
            else:
                scaled = scaled.convertToFormat(QImage.Format.Format_Grayscale8)
            painter.drawImage(int((width - scaled.width()) / 2),
                              int((height - scaled.height()) / 2), scaled)
            drawn = True
    if not drawn:
        words = (text or "CUVIO").strip()[:40] or "CUVIO"
        font = QFont("Arial Black")
        font.setBold(True)
        font.setPixelSize(max(8, int(min(width, height) * 0.3)))
        metrics = QFontMetricsF(font)
        lines_ = words.split("\n")
        widest = max(metrics.horizontalAdvance(line) for line in lines_)
        scale = min(1.0, width * 0.86 / max(1.0, widest),
                    height * 0.7 / max(1.0, metrics.height() * len(lines_)))
        font.setPixelSize(max(8, int(font.pixelSize() * scale)))
        painter.setFont(font)
        painter.setPen(QColor("white"))
        painter.drawText(QRectF(0, 0, width, height), Qt.AlignmentFlag.AlignCenter, words)
    painter.end()
    # point où zoomer : le pixel blanc le plus « profond » près du centre
    fx, fy = _deepest_point(image, width, height)
    try:
        image.save(str(target))
        point.write_text(f"{fx:.5f} {fy:.5f}")
    except OSError:
        return None
    return target, fx, fy


def _deepest_point(image, width: int, height: int) -> tuple[float, float]:
    step = max(1, int(min(width, height) / 160))
    best, best_score = (0.5, 0.5), -1.0
    try:
        import numpy as np

        ptr = image.constBits()
        array = np.frombuffer(ptr, np.uint8, count=image.sizeInBytes()).reshape(
            height, image.bytesPerLine())[:, : width * 4].reshape(height, width, 4)[..., 1]
        small = array[::step, ::step] > 127
        if not small.any():
            return best
        # distance au bord de la forme (érosions successives)
        depth = np.zeros(small.shape, np.int32)
        current = small.copy()
        level = 0
        while current.any() and level < 200:
            level += 1
            depth[current] = level
            shrunk = current.copy()
            shrunk[1:, :] &= current[:-1, :]
            shrunk[:-1, :] &= current[1:, :]
            shrunk[:, 1:] &= current[:, :-1]
            shrunk[:, :-1] &= current[:, 1:]
            current = shrunk
        ys, xs = np.mgrid[0:small.shape[0], 0:small.shape[1]]
        cy, cx = small.shape[0] / 2, small.shape[1] / 2
        score = depth - 0.02 * np.hypot(xs - cx, ys - cy)
        score[~small] = -1e9
        y, x = np.unravel_index(int(np.argmax(score)), score.shape)
        best = ((x + 0.5) * step / width, (y + 0.5) * step / height)
    except Exception:  # noqa: BLE001 - au pire : le centre
        pass
    return best


# -- graphes ---------------------------------------------------------------------------------


def pro_filters(item, a: str, b: str, out: str, *, width: int, height: int, fps: str,
                duration_s: float, prefix: str, params: dict | None = None,
                matte: str | None = None) -> list[str]:
    # sous-préfixe : jamais les mêmes noms que l'enveloppe (« bm », « bt », « mix »)
    d, p = max(1e-3, float(duration_s)), f"{prefix}q"
    W, H = int(width), int(height)
    size = f"{W}x{H}"
    f = _frame(fps)
    half = d / 2
    mode = item.mode
    opts = dict(DEFAULT_PARAMETERS)
    opts.update({k: v for k, v in (params or {}).items() if v not in (None, "")})
    lines: list[str] = []
    t_p = f"(t/{d:.6f})"

    if mode == "morph":
        # dernière image de A et première de B (aux bords de la fenêtre) ;
        # les images entre les deux sont inventées par interpolation de mouvement
        last = max(0.0, d - 2 * f)
        # (minterpolate a besoin d'images autour : A, A, B, B, une par durée)
        # calcul sur une image de travail fixe (480 px) : rapide en 4K et même
        # résultat dans l'aperçu et l'export ; puis agrandi
        mw, mh = _small_size(W, H, 480)
        lines.append(f"[{a}]trim=end_frame=1,setpts=PTS-STARTPTS,scale={mw}:{mh}:flags=area,"
                     f"format=yuv444p,split[{p}m0][{p}m0b]")
        lines.append(f"[{b}]trim=start={last:.6f},setpts=PTS-STARTPTS,trim=end_frame=1,"
                     f"scale={mw}:{mh}:flags=area,format=yuv444p,split[{p}m1][{p}m1b]")
        lines.append(f"[{p}m0b][{p}m0][{p}m1][{p}m1b]concat=n=4:v=1:a=0,setpts=N*{d:.6f}/TB,"
                     f"minterpolate=fps={fps}:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:"
                     f"vsbmc=1:scd=none,"
                     f"trim=start={d:.6f},setpts=PTS-STARTPTS,"
                     f"tpad=stop_mode=clone:stop_duration={d:.6f},trim=duration={d:.6f},"
                     f"setpts=PTS-STARTPTS,scale={W}:{H}:flags=bicubic,setsar=1,"
                     f"format=rgba[{out}]")
        return lines

    if mode == "focus":
        # flou par réduction / agrandissement (identique à toutes les tailles)
        blur_a = f"(1+15*pow(min(t/{half:.6f},1),2))"
        blur_b = f"(1+15*pow(min(max(({d:.6f}-t)/{half:.6f},0),1),2))"
        for side, k, lab in ((a, blur_a, "fa"), (b, blur_b, "fb")):
            lines.append(f"[{side}]setpts=PTS-STARTPTS,"
                         f"scale=w='max(4,trunc(iw/{k}/2)*2)':h='max(4,trunc(ih/{k}/2)*2)':"
                         f"eval=frame:flags=area,scale={W}:{H}:flags=bicubic,setsar=1,"
                         f"fps={fps},format=rgba[{p}{lab}]")
        _cut(lines, f"{p}fa", f"{p}fb", out, fps, d, p, blend=d * 0.3)
        return lines

    if mode == "zoomout":
        # A recule et rapetisse (flou de mouvement), B se pose dessous
        shrink = f"(1-0.72*{_ease(t_p)})"
        grow_b = f"(1.35-0.35*{_ease(t_p)})"
        lines.append(f"[{b}]setpts=PTS-STARTPTS,"
                     f"scale=w='trunc(iw*{grow_b}/2)*2':h='trunc(ih*{grow_b}/2)*2':eval=frame,"
                     f"crop={W}:{H},setsar=1,fps={fps},format=rgba[{p}zb]")
        lines.append(f"[{a}]setpts=PTS-STARTPTS,"
                     f"scale=w='max(2,trunc(iw*{shrink}/2)*2)':h='max(2,trunc(ih*{shrink}/2)*2)':"
                     f"eval=frame,format=rgba,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:color=black@0:"
                     f"eval=frame,setsar=1,"
                     f"fade=t=out:st={d * 0.55:.6f}:d={d * 0.4:.6f}:alpha=1[{p}za]")
        lines.append(f"[{p}zb][{p}za]overlay=0:0:format=rgb,"
                     f"tmix=frames=3:weights='1 2 1',format=rgba[{out}]")
        return lines

    if mode == "zoompoint":
        cx = min(0.95, max(0.05, float(opts["point_x"]) / 100.0))
        cy = min(0.95, max(0.05, float(opts["point_y"]) / 100.0))
        # ×3,5 au plus : FFmpeg refuse les images de plus de 16 000 px (4K)
        grow_a = f"(1+2.5*pow(min(t/{d * 0.55:.6f},1),3))"
        grow_b = f"(1+1.2*pow(min(max(({d:.6f}-t)/{d * 0.45:.6f},0),1),2))"
        lines.append(f"[{a}]setpts=PTS-STARTPTS,"
                     f"scale=w='trunc(iw*{grow_a}/2)*2':h='trunc(ih*{grow_a}/2)*2':eval=frame,"
                     f"crop={W}:{H}:x='min(max(iw*{cx:.4f}-ow/2,0),iw-ow)':"
                     f"y='min(max(ih*{cy:.4f}-oh/2,0),ih-oh)',setsar=1,fps={fps},"
                     f"format=rgba[{p}pa]")
        lines.append(f"[{b}]setpts=PTS-STARTPTS,"
                     f"scale=w='trunc(iw*{grow_b}/2)*2':h='trunc(ih*{grow_b}/2)*2':eval=frame,"
                     f"crop={W}:{H},setsar=1,fps={fps},format=rgba[{p}pb]")
        _cut(lines, f"{p}pa", f"{p}pb", f"{p}pc", fps, d, p, at=0.55)
        sigma = max(2.0, W / 70)
        lines.append(f"[{p}pc]split[{p}p1][{p}p2]")
        lines.append(f"[{p}p2]gblur=sigma={sigma:.2f},format=rgba,"
                     + _pulse(d, peak=0.55, rise=0.25, fall=0.25).format(alpha=":alpha=1")
                     + f"[{p}pbl]")
        lines.append(f"[{p}p1][{p}pbl]overlay=0:0:format=rgb,format=rgba[{out}]")
        return lines

    if mode == "bounce":
        direction = item.ffmpeg
        lin = f"min(t/{d * 0.85:.6f},1)"
        e = _back(f"({lin}*{lin}*(3-2*{lin}))")
        if direction in ("left", "right"):
            mirror = "hflip"
            stack = "hstack=inputs=3"
        else:
            mirror = "vflip"
            stack = "vstack=inputs=3"
        lines.append(f"[{b}]split[{p}b1][{p}b2]")
        lines.append(f"[{p}b2]{mirror}[{p}bm]")
        if direction in ("left", "up"):
            order = f"[{a}][{p}b1][{p}bm]"
            pos = f"{e}"
        else:
            order = f"[{p}bm][{p}b1][{a}]"
            pos = f"(2-{e})"
        if direction in ("left", "right"):
            crop = f"crop={W}:{H}:x='{W}*{pos}':y=0"
            blur = f"avgblur=sizeX={max(2, min(1024, int(W / 30)))}:sizeY=1"
        else:
            crop = f"crop={W}:{H}:x=0:y='{H}*{pos}'"
            blur = f"avgblur=sizeX=1:sizeY={max(2, min(1024, int(H / 30)))}"
        lines.append(f"{order}{stack},{crop},setsar=1,format=rgba,split[{p}s1][{p}s2]")
        lines.append(f"[{p}s2]{blur},format=rgba,"
                     + _pulse(d, peak=0.3, rise=0.25, fall=0.3).format(alpha=":alpha=1")
                     + f"[{p}sb]")
        lines.append(f"[{p}s1][{p}sb]overlay=0:0:format=rgb,format=rgba[{out}]")
        return lines

    if mode == "ramp":
        # A ralentit jusqu'à 25 % avant la coupe, B repart à 25 % et retrouve
        # sa vitesse ; les images manquantes sont fondues (framerate)
        h = half
        t_a = f"if(lt(T,{0.625 * h:.6f}),(1-sqrt(max(0,1-1.5*T/{h:.6f})))*{h / 0.75:.6f},{h:.6f}+T)"
        disc = f"(0.0625-{1.5 / h:.9f}*({1.375 * h:.6f}-T))"
        t_b = (f"if(lt(T,{1.375 * h:.6f}),T-{2 * d:.6f},"
               f"{h:.6f}+(-0.25+sqrt(max(0,{disc})))/{0.75 / h:.9f})")
        lines.append(f"[{a}]setpts='({t_a})/TB',framerate=fps={fps},"
                     f"trim=duration={h:.6f},setpts=PTS-STARTPTS,format=rgba[{p}ra]")
        lines.append(f"[{b}]setpts='({t_b})/TB',trim=start={h:.6f},setpts=PTS-STARTPTS,"
                     f"framerate=fps={fps},trim=duration={d - h:.6f},setpts=PTS-STARTPTS,"
                     f"format=rgba[{p}rb]")
        lines.append(f"[{p}ra][{p}rb]concat=n=2:v=1:a=0,fps={fps},format=rgba,"
                     f"split[{p}r1][{p}r2]")
        sigma = max(2.0, W / 80)
        lines.append(f"[{p}r2]gblur=sigma={sigma:.2f},eq=brightness=0.08,format=rgba,"
                     + _pulse(d, rise=0.12, fall=0.15).format(alpha=":alpha=1") + f"[{p}rbl]")
        lines.append(f"[{p}r1][{p}rbl]overlay=0:0:format=rgb,"
                     f"tpad=stop_mode=clone:stop_duration={d:.6f},trim=duration={d:.6f},"
                     f"format=rgba[{out}]")
        return lines

    if mode in ("rgbsplit", "vhs"):
        _cut(lines, a, b, f"{p}c", fps, d, p)
        shift = max(2, int(W / (11 if mode == "rgbsplit" else 40)))
        pulse = f"pow(max(0,1-abs(2*t/{d:.6f}-1)),1.2)"
        lines.append(f"[{p}c]split=4[{p}c0][{p}cr][{p}cg][{p}cb]")
        lines.append(f"color=c=black:s={size}:r={fps}:d={d:.6f},format=rgba,split=3"
                     f"[{p}k1][{p}k2][{p}k3]")
        lines.append(f"[{p}cr]lutrgb=g=0:b=0[{p}r]")
        lines.append(f"[{p}cg]lutrgb=r=0:b=0[{p}g]")
        lines.append(f"[{p}cb]lutrgb=r=0:g=0[{p}bb]")
        lines.append(f"[{p}k1][{p}r]overlay=x='{shift}*{pulse}':y=0:eval=frame:format=rgb[{p}r2]")
        lines.append(f"[{p}k2][{p}g]overlay=x=0:y='{shift / 3:.2f}*{pulse}':eval=frame:"
                     f"format=rgb[{p}g2]")
        lines.append(f"[{p}k3][{p}bb]overlay=x='-{shift}*{pulse}':y=0:eval=frame:format=rgb[{p}b2]")
        lines.append(f"[{p}r2]format=gbrp[{p}r3]")
        lines.append(f"[{p}g2]format=gbrp[{p}g3]")
        lines.append(f"[{p}b2]format=gbrp[{p}b3]")
        lines.append(f"[{p}r3][{p}g3]blend=all_mode=addition[{p}rg]")
        lines.append(f"[{p}rg][{p}b3]blend=all_mode=addition,format=rgba[{p}split]")
        if mode == "rgbsplit":
            lines.append(f"[{p}split]format=rgba,"
                         + _pulse(d, rise=0.45, fall=0.45).format(alpha=":alpha=1")
                         + f"[{p}sp]")
            lines.append(f"[{p}c0][{p}sp]overlay=0:0:format=rgb,format=rgba[{out}]")
            return lines
        # VHS : couleurs baveuses, bruit, lignes, bande qui décroche
        lines_px = max(2, int(H / 120))
        lines.append(_static_map(f"255*(1-0.35*lt(mod(Y,{2 * lines_px}),{lines_px}))", size,
                                 fps, d, f"{p}scan"))
        lines.append(f"[{p}split]eq=saturation=0.75:contrast=1.08,"
                     f"noise=alls=28:allf=t+u,format=gbrap[{p}vn]")
        lines.append(f"[{p}vn][{p}scan]blend=all_mode=multiply,format=rgba,split[{p}v1][{p}v2]")
        band = max(2, int(H / 9))
        lines.append(f"[{p}v2]crop=iw:{band}:0:ih*0.62[{p}vb]")
        lines.append(f"[{p}v1][{p}vb]overlay=x='W/14*sin(t*37)':y=H*0.62:eval=frame:"
                     f"format=rgb,format=rgba,"
                     + _pulse(d, rise=0.4, fall=0.4).format(alpha=":alpha=1") + f"[{p}vhs]")
        lines.append(f"[{p}c0][{p}vhs]overlay=0:0:format=rgb,format=rgba[{out}]")
        return lines

    if mode == "filmroll":
        bar = max(2, int(H / 12) // 2 * 2)
        e = _ease(t_p)
        lines.append(f"color=c=black:s={W}x{bar}:r={fps}:d={d:.6f},format=rgba[{p}bar]")
        lines.append(f"[{a}][{p}bar][{b}]vstack=inputs=3,crop={W}:{H}:x=0:y='({H + bar})*{e}',"
                     f"setsar=1,eq=brightness='0.06*sin(t*61)':eval=frame,format=rgba,"
                     f"split[{p}f1][{p}f2]")
        lines.append(f"[{p}f2]avgblur=sizeX=1:sizeY={max(2, min(1024, int(H / 8)))},format=rgba,"
                     + _pulse(d, rise=0.3, fall=0.3).format(alpha=":alpha=1") + f"[{p}fb]")
        lines.append(f"[{p}f1][{p}fb]overlay=0:0:format=rgb,format=rgba[{out}]")
        return lines

    if mode == "datamosh":
        # les pixels de A sont emportés par l'image de B, puis B « coule » avant
        # de se poser (déplacement proportionnel à la taille de l'image)
        # calculé sur une image de travail fixe (480 px), puis agrandi
        mw, mh = _small_size(W, H, 480)
        k = 0.6
        lines.append(f"[{b}]scale={mw}:{mh}:flags=area,format=rgba,split[{p}b0][{p}bmap]")
        lines.append(f"[{a}]scale={mw}:{mh}:flags=area,format=rgba,split[{p}a0][{p}amap]")
        for src, lab in ((f"{p}bmap", "mb"), (f"{p}amap", "ma")):
            lines.append(f"[{src}]format=gray,lutyuv=y='128+(val-128)*{k * 1.9:.4f}',"
                         f"format=gbrp[{p}{lab}g]")
        gray = f"color=c=0x808080:s={mw}x{mh}:r={fps}:d={d:.6f},format=gbrp"
        lines.append(f"{gray}[{p}g1]")
        lines.append(f"{gray}[{p}g2]")
        # amplitude : monte jusqu'à la coupe (A), redescend après (B)
        lines.append(f"[{p}g1][{p}mbg]xfade=transition=fade:duration={half:.6f}:offset=0,"
                     f"trim=duration={d:.6f},split[{p}xa][{p}ya]")
        lines.append(f"[{p}mag][{p}g2]xfade=transition=fade:duration={half:.6f}:"
                     f"offset={half:.6f},trim=duration={d:.6f},split[{p}xb][{p}yb]")
        lines.append(f"[{p}a0]format=gbrp[{p}a1]")
        lines.append(f"[{p}b0]format=gbrp[{p}b1]")
        lines.append(f"[{p}a1][{p}xa][{p}ya]displace=edge=smear,tmix=frames=4,format=rgba[{p}da]")
        lines.append(f"[{p}b1][{p}xb][{p}yb]displace=edge=smear,tmix=frames=4,format=rgba[{p}db]")
        _cut(lines, f"{p}da", f"{p}db", f"{p}dc", fps, d, p)
        lines.append(f"[{p}dc]scale={W}:{H}:flags=bicubic,setsar=1,format=rgba[{out}]")
        return lines

    if mode in ("ink", "tear", "brush", "tiles"):
        if mode == "ink":
            seeds = ((0.3, 0.35), (0.72, 0.6), (0.5, 0.15), (0.2, 0.8), (0.85, 0.2))
            dists = [f"hypot(X/W-{x},(Y/H-{y})*H/W)" for x, y in seeds]
            nearest = dists[0]
            for item_ in dists[1:]:
                nearest = f"min({nearest},{item_})"
            noise = "(0.5+0.25*sin(X/W*31+Y/H*17)*cos(Y/H*23-X/W*11)+0.12*sin(X/W*71+Y/H*59))"
            expr = f"255*clip({nearest}*1.35*(0.75+0.5*{noise}),0,1)"
            cover = "black"
        elif mode == "tear":
            jag = "(0.035*sin(Y/H*37)+0.025*sin(Y/H*91+1.3)+0.015*sin(Y/H*197+0.4))"
            expr = f"255*clip(0.06+0.78*(X/W*0.82+Y/H*0.18)+{jag},0,1)"
            cover = "white"
        elif mode == "brush":
            rows = 5
            band = f"floor(Y/(H/{rows}))"
            along = f"if(mod({band},2),1-X/W,X/W)"
            bristle = "(0.025*sin(Y/H*170)+0.02*sin(Y/H*390+X/W*7))"
            edge = "0.04*sin(Y/H*53+X/W*3)"
            expr = (f"255*clip({band}/{rows}*0.42+0.55*{along}+{bristle}+{edge}+0.02,0,1)")
            cover = "0xf2efe8"
        else:
            tile = "(min(W,H)/4)"
            fx = f"abs((X/{tile}-floor(X/{tile}))-0.5)*2"
            order = f"((floor(X/{tile})+floor(Y/{tile}))/((W+H)/{tile}))"
            # 1) la tuile de A se referme sur sa ligne du milieu, 2) B s'ouvre
            expr = f"255*clip({order}*0.6+0.17*(1-{fx})+0.01,0,1)"
            expr_b = f"255*clip({order}*0.6+0.19+0.17*{fx},0,1)"
            cover = "0x0b0e12"
        if mode == "tiles":
            lines.append(_static_map(expr, size, fps, d, f"{p}m1"))
            lines.append(_static_map(expr_b, size, fps, d, f"{p}m2"))
        else:
            lines.append(_static_map(expr, size, fps, d, f"{p}m"))
            lines.append(f"[{p}m]split[{p}m1][{p}m2]")
        lead = {"tear": 0.07, "tiles": 0.0}.get(mode, 0.3)
        lines.append(f"{_ramp(d, 0, d * (1 - lead), size, fps)},format=gbrap[{p}q1]")
        lines.append(f"{_ramp(d, d * lead, d * (1 - lead) - 0.5 * _frame(fps), size, fps)},"
                     f"format=gbrap[{p}q2]")
        lines.append(f"color=c={cover}:s={size}:r={fps}:d={d:.6f},format=gbrap[{p}cv]")
        lines.append(f"[{a}]format=gbrap[{p}ta]")
        lines.append(f"[{b}]format=gbrap[{p}tb]")
        _threshold(lines, f"{p}m1", f"{p}q1", f"{p}cv", f"{p}ta", f"{p}mid")
        lines.append(f"[{p}mid]format=gbrap[{p}mid2]")
        _threshold(lines, f"{p}m2", f"{p}q2", f"{p}tb", f"{p}mid2", out)
        return lines

    if mode in ("smoke", "ripple"):
        sw, sh = _small_size(W, H)
        small = f"{sw}x{sh}"
        if mode == "smoke":
            # fumée qui monte : bord doux, carte calculée petite puis agrandie
            level = f"(T/{d:.6f}*1.5-0.25)"
            cloud = ("(0.5+0.25*sin(X/W*9+2*sin((Y/H+T*0.6)*5))*cos((Y/H+T*0.6)*7+sin(X/W*5))"
                     "+0.15*sin(X/W*21+(Y/H+T*0.8)*15))")
            shape = f"(1-Y/H)*0.55+{cloud}*0.55"
            alpha = f"255*clip(({level}-{shape})*5+0.5,0,1)"
            lines.append(f"color=c=black:s={small}:r={fps}:d={d:.6f},format=gray,"
                         f"geq=lum='{alpha}',scale={W}:{H}:flags=bicubic,format=gray[{p}sm]")
            lines.append(f"[{a}]format=gbrp[{p}sa]")
            lines.append(f"[{b}]format=gbrp[{p}sb]")
            lines.append(f"[{p}sm]format=gbrp[{p}smk]")
            lines.append(f"color=c=0xdedede:s={size}:r={fps}:d={d:.6f},format=gbrp[{p}haze]")
            haze_alpha = (f"255*clip(0.55*sin(PI*min(1,max(0,T/{d:.6f})))*"
                          f"(1-abs(({level}-{shape})*3)),0,1)")
            lines.append(f"color=c=black:s={small}:r={fps}:d={d:.6f},format=gray,"
                         f"geq=lum='{haze_alpha}',scale={W}:{H}:flags=bicubic,format=gbrp[{p}hm]")
            lines.append(f"[{p}sa][{p}sb][{p}smk]maskedmerge[{p}s1]")
            lines.append(f"[{p}s1][{p}haze][{p}hm]maskedmerge,format=rgba[{out}]")
            return lines
        # goutte d'eau : ondes qui partent du centre, B apparaît dans le cercle
        amp = min(110.0, max(2.0, W * 0.025))
        aspect = W / max(1, H)
        r = f"hypot((X/W-0.5)*{aspect:.4f},Y/H-0.5)"
        env = f"sin(PI*min(1,T/{d:.6f}))"
        wave = f"sin({r}*60-T/{d:.6f}*28)*exp(-{r}*2.2)*{env}"
        dx = f"128+{amp:.2f}*{wave}*(X/W-0.5)*{aspect:.4f}/max({r},0.01)"
        dy = f"128+{amp:.2f}*{wave}*(Y/H-0.5)/max({r},0.01)"
        reveal = f"255*clip((T/{d:.6f}*1.25*{max(1.0, aspect):.3f}-{r})*14,0,1)"
        for expr, lab in ((dx, "rx"), (dy, "ry"), (reveal, "rm")):
            lines.append(f"color=c=black:s={small}:r={fps}:d={d:.6f},format=gray,"
                         f"geq=lum='clip({expr},0,255)',scale={W}:{H}:flags=bicubic,"
                         f"format=gbrp,split[{p}{lab}1][{p}{lab}2]")
        lines.append(f"[{a}]format=gbrp[{p}ga]")
        lines.append(f"[{b}]format=gbrp[{p}gb]")
        lines.append(f"[{p}ga][{p}rx1][{p}ry1]displace=edge=smear[{p}wa]")
        lines.append(f"[{p}gb][{p}rx2][{p}ry2]displace=edge=smear[{p}wb]")
        lines.append(f"[{p}rm2]nullsink")
        lines.append(f"[{p}wa][{p}wb][{p}rm1]maskedmerge,format=rgba[{out}]")
        return lines

    if mode == "split3":
        panel = max(2, W // 3)
        widths = (panel, panel, W - 2 * panel)
        lines.append(f"[{b}]split=3[{p}p0][{p}p1][{p}p2]")
        lines.append(f"[{a}]eq=brightness=-0.1,format=rgba[{p}base0]")
        current = f"{p}base0"
        x = 0
        for i, w in enumerate(widths):
            start = d * 0.12 * i
            length = d * 0.62
            pp = f"min(max((t-{start:.6f})/{length:.6f},0),1)"
            e = _ease(pp)
            y = f"-H*(1-{e})" if i % 2 == 0 else f"H*(1-{e})"
            lines.append(f"[{p}p{i}]crop={w}:{H}:{x}:0[{p}c{i}]")
            nxt = f"{p}base{i + 1}"
            lines.append(f"[{current}][{p}c{i}]overlay=x={x}:y='{y}':eval=frame:format=rgb,"
                         f"format=rgba[{nxt}]")
            current = nxt
            x += w
        lines.append(f"[{current}]null[{out}]")
        return lines

    if mode == "kaleido":
        aspect = max(W, H) / max(1, min(W, H))
        for side, lab, angle, fade in (
            (a, "ka", f"(t/{d:.6f})*PI*0.8", f"fade=t=in:st=0:d={d * 0.4:.6f}:alpha=1"),
            (b, "kb", f"-(1-t/{d:.6f})*PI*0.8",
             f"fade=t=out:st={d * 0.6:.6f}:d={d * 0.4 - _frame(fps):.6f}:alpha=1"),
        ):
            zoom = f"(1.0+{aspect:.3f}*0.5)"
            lines.append(f"[{side}]split[{p}{lab}o][{p}{lab}s]")
            lines.append(f"[{p}{lab}s]rotate=a='{angle}':c=black@1,"
                         f"scale=w='trunc(iw*{zoom}/2)*2':h='trunc(ih*{zoom}/2)*2',"
                         f"crop={W}:{H},crop=trunc(iw/4)*2:trunc(ih/4)*2:0:0,"
                         f"split=4[{p}{lab}q0][{p}{lab}q1][{p}{lab}q2][{p}{lab}q3]")
            lines.append(f"[{p}{lab}q1]hflip[{p}{lab}h]")
            lines.append(f"[{p}{lab}q2]vflip[{p}{lab}v]")
            lines.append(f"[{p}{lab}q3]hflip,vflip[{p}{lab}hv]")
            lines.append(f"[{p}{lab}q0][{p}{lab}h]hstack[{p}{lab}top]")
            lines.append(f"[{p}{lab}v][{p}{lab}hv]hstack[{p}{lab}bot]")
            lines.append(f"[{p}{lab}top][{p}{lab}bot]vstack,scale={W}:{H},setsar=1,"
                         f"format=rgba,{fade}[{p}{lab}k]")
            lines.append(f"[{p}{lab}o][{p}{lab}k]overlay=0:0:format=rgb,format=rgba[{p}{lab}m]")
        _cut(lines, f"{p}kam", f"{p}kbm", out, fps, d, p, blend=d * 0.2)
        return lines

    if mode == "mirror":
        e = _ease(t_p)
        lines.append(f"[{a}]split[{p}a1][{p}a2]")
        lines.append(f"[{p}a2]hflip[{p}af]")
        lines.append(f"[{b}]split[{p}b1][{p}b2]")
        lines.append(f"[{p}b2]hflip[{p}bf]")
        lines.append(f"[{p}a1][{p}af]hstack,crop={W}:{H}:x='{W}*{e}':y=0,setsar=1,"
                     f"format=rgba[{p}sa]")
        lines.append(f"[{p}bf][{p}b1]hstack,crop={W}:{H}:x='{W}*{e}':y=0,setsar=1,"
                     f"format=rgba[{p}sb]")
        _cut(lines, f"{p}sa", f"{p}sb", f"{p}mc", fps, d, p, blend=d * 0.12)
        lines.append(f"[{p}mc]split[{p}m1][{p}m2]")
        lines.append(f"[{p}m2]avgblur=sizeX={max(2, min(1024, int(W / 40)))}:sizeY=1,format=rgba,"
                     + _pulse(d, rise=0.35, fall=0.35).format(alpha=":alpha=1") + f"[{p}mb]")
        lines.append(f"[{p}m1][{p}mb]overlay=0:0:format=rgb,format=rgba[{out}]")
        return lines

    if mode == "lens":
        for side, lab, fade, grow in (
            (a, "la", f"fade=t=in:st=0:d={half:.6f}:alpha=1", f"(1+0.35*min(t/{half:.6f},1))"),
            (b, "lb", f"fade=t=out:st={half:.6f}:d={half - _frame(fps):.6f}:alpha=1",
             f"(1+0.35*min(max(({d:.6f}-t)/{half:.6f},0),1))"),
        ):
            lines.append(f"[{side}]setpts=PTS-STARTPTS,"
                         f"scale=w='trunc(iw*{grow}/2)*2':h='trunc(ih*{grow}/2)*2':eval=frame,"
                         f"crop={W}:{H},setsar=1,split[{p}{lab}o][{p}{lab}s]")
            lines.append(f"[{p}{lab}s]format=rgb24,lenscorrection=k1=-0.55:k2=0.22:i=bilinear,"
                         f"scale=w='trunc(iw*1.3/2)*2':h='trunc(ih*1.3/2)*2',crop={W}:{H},"
                         f"format=rgba,{fade}[{p}{lab}d]")
            lines.append(f"[{p}{lab}o][{p}{lab}d]overlay=0:0:format=rgb,fps={fps},"
                         f"format=rgba[{p}{lab}m]")
        _cut(lines, f"{p}lam", f"{p}lbm", out, fps, d, p, blend=d * 0.25)
        return lines

    if mode == "subject":
        # B glisse sous le sujet de A (détourage), qui s'efface ensuite
        lines.append(f"[{a}]split[{p}a1][{p}a2]")
        lines.append(f"[{p}a1]fps={fps},format=gbrap[{p}xa]")
        lines.append(f"[{b}]fps={fps},format=gbrap[{p}xb]")
        lines.append(f"[{p}xa][{p}xb]xfade=transition=slideleft:duration={d * 0.7:.6f}:"
                     f"offset=0,tpad=stop_mode=clone:stop_duration={d:.6f},"
                     f"trim=duration={d:.6f},format=rgba[{p}base]")
        if not matte:
            lines.append(f"[{p}a2]nullsink")
            lines.append(f"[{p}base]null[{out}]")
            return lines
        lines.append(f"[{matte}]format=gray,scale={W}:{H}[{p}mk]")
        lines.append(f"[{p}a2]format=rgba[{p}a3]")
        lines.append(f"[{p}a3][{p}mk]alphamerge,"
                     f"fade=t=out:st={d * 0.5:.6f}:d={d * 0.42:.6f}:alpha=1[{p}subj]")
        lines.append(f"[{p}base][{p}subj]overlay=0:0:format=rgb,format=rgba[{out}]")
        return lines

    if mode in ("textreveal", "logoreveal"):
        mw_, mh_ = _small_size(W, H, 1280)
        made = reveal_mask(mw_, mh_, text=str(opts.get("text") or ""),
                           logo_path=str(opts.get("logo_path") or "") if mode == "logoreveal" else "")
        if made is None:
            from cuvio.core.xfade_catalog import _combine_inner

            return _combine_inner("xf_circle_open", a, b, out, width=W, height=H, fps=fps,
                                  duration_s=d, prefix=p)
        path, fx, fy = made
        # la forme apparaît, B à l'intérieur, puis on plonge dedans
        # zoompan (taille bornée) jusqu'à ×10 vers le cœur d'une lettre, puis
        # la forme s'ouvre en blanc : B occupe tout l'écran
        zoom = f"min(10,1+9*pow(max(0,(it-{d * 0.3:.6f})/{d * 0.6:.6f}),3))"
        zw, zh = _small_size(W, H, 640)
        lines.append(f"movie=filename='{_escape(path)}',format=gray,"
                     f"loop=loop=-1:size=1:start=0,fps={fps},trim=duration={d:.6f},"
                     f"setpts=PTS-STARTPTS,"
                     f"zoompan=z='{zoom}':x='max(0,min(iw-iw/zoom,iw*{fx:.4f}-iw/zoom/2))':"
                     f"y='max(0,min(ih-ih/zoom,ih*{fy:.4f}-ih/zoom/2))':d=1:s={zw}x{zh}:fps={fps},"
                     f"scale={W}:{H}:flags=bicubic,setsar=1,format=gray[{p}tz]")
        lines.append(f"color=c=white:s={size}:r={fps}:d={d:.6f},format=gray,"
                     f"fade=t=in:st={d * 0.62:.6f}:d={d * 0.3:.6f}[{p}tw]")
        lines.append(f"[{p}tz][{p}tw]blend=all_mode=lighten,format=gray[{p}tm]")
        lines.append(f"[{a}]eq=brightness='-0.18*min(1,t/{d * 0.2:.6f})':eval=frame,"
                     f"format=rgba[{p}ad]")
        lines.append(f"[{b}]format=rgba[{p}bb]")
        lines.append(f"[{p}bb][{p}tm]alphamerge,"
                     f"fade=t=in:st=0:d={d * 0.18:.6f}:alpha=1[{p}bt]")
        lines.append(f"[{p}ad][{p}bt]overlay=0:0:format=rgb,format=rgba[{out}]")
        return lines

    raise ValueError(item.kind)


__all__ = ["PRO_ENTRIES", "PRO_FAMILIES", "PRO_MODES", "PARAMETER_KINDS", "DEFAULT_PARAMETERS",
           "NOISY_KINDS", "pro_filters", "reveal_mask"]
