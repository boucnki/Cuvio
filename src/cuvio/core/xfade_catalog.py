"""Catalogue des transitions V0.20 (FFmpeg).

Pourquoi : les transitions d'avant refusaient une coupe entre deux plans entiers
(« Les clips sont trop courts pour cette transition ») parce qu'elles ne
voulaient jamais répéter une image quand la prise n'a pas de marge avant ou
après. C'est pourtant le cas le plus courant (on pose des rushs entiers). Ici,
comme dans Premiere : il manque des images ? on fige la première ou la dernière.

Toutes ces transitions sont calculées par FFmpeg dans le MÊME graphe pour
l'aperçu et pour l'export (ce qu'on voit est ce qu'on exporte), avec des filtres
rapides (écrits en C) :

- ``xfade`` : 58 transitions intégrées à FFmpeg (fondus, glissements, volets,
  formes, zooms…) ;
- ``matte`` : une carte en niveaux de gris calculée une seule fois (losange,
  cœur, étoile, damier, stores, nuages…) ; l'image B apparaît là où la carte est
  plus sombre que le niveau qui monte (filtre ``threshold``) ;
- ``luma`` : la même chose avec la luminosité de l'image A (les zones sombres
  passent en premier) ;
- ``flash`` : coupe au milieu sous un éclair blanc ;
- ``zoom`` / ``spin`` : chaque image est agrandie / tournée image par image
  (``scale`` / ``rotate``), puis fondu ;
- ``glitch``, ``shutter`` : effets composés de filtres rapides ;
- V0.20.1 **Lumière** (façon CapCut) : une texture de lumière (fuite chaude,
  froide, arc-en-ciel, brûlure, balayage, reflet d'objectif) calculée une fois,
  qui glisse devant la coupe et s'ajoute en « écran », plus éclat, surexposition
  et double flash ;
- V0.20.1 **Mouvement rapide** : whip pan (l'image file avec un flou de
  mouvement directionnel, accélération puis freinage), zoom punch, zoom rotatif,
  tourbillon flou, secousse.

Chaque effet se termine une image avant la fin : la dernière image est l'image
B à son instant réel (pas de saut quand la transition se termine).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class XfadeTransition:
    kind: str
    label: str
    family: str
    mode: str                   # xfade | matte | luma | flash | zoom | zoomin | spin | shutter | glitch
    ffmpeg: str = ""            # xfade : nom de la transition FFmpeg
    expr: str = ""              # matte : carte geq (0..255) ; expr : expression xfade
    heavy: bool = False         # plus lente à calculer (expression par pixel)


FAMILIES = ("Fondus", "Lumière", "Mouvement rapide", "Glissements", "Volets", "Formes",
            "Zooms et mouvements", "Déformations", "Matières", "Révélations", "Rétro", "Effets")

# -- cartes (geq, une seule image) -----------------------------------------------------------

_U = "((X-W/2)/(H/2))"          # coordonnées centrées, 1 = demi-hauteur
_V = "((H/2-Y)/(H/2))"
_R = f"hypot({_U},{_V})"


def _hash(a: str) -> str:
    noise = f"(sin({a})*43758.5453)"
    return f"({noise}-floor({noise}))"


MAPS = {
    "diamond": "255*clip(abs(X-W/2)/W+abs(Y-H/2)/H,0,1)",
    "heart": (f"255*clip(hypot({_U}*1.05,({_V}+0.15)-pow(abs({_U}),2/3)*0.75)/2.3,0,1)"),
    "star": (f"255*clip({_R}/(0.55+0.45*abs(cos(2.5*atan2({_V},{_U}))))/2.6,0,1)"),
    "spiral": (f"255*clip(0.72*((atan2({_V},{_U})/(2*PI)+0.5+{_R}*0.9)"
               f"-floor(atan2({_V},{_U})/(2*PI)+0.5+{_R}*0.9))+0.28*{_R}/2.1,0,1)"),
    "clouds": ("255*clip(0.5+0.22*sin(X/W*7+2*sin(Y/H*5))*cos(Y/H*6+sin(X/W*4))"
               "+0.18*sin(X/W*17+Y/H*13)+0.1*cos(X/W*29-Y/H*23),0,1)"),
    "checker": ("255*clip(mod(floor(X/(W/8))+floor(Y/(H/5)),2)*0.5+0.48*"
                + _hash("floor(X/(W/8))*12.9898+floor(Y/(H/5))*78.233") + ",0,1)"),
    "blocks": ("255*" + _hash("floor(X/(W/16))*12.9898+floor(Y/(H/9))*78.233")),
    "bars": ("255*" + _hash("floor(X/(W/28))*12.9898+3.7")),
    "blinds_h": "255*mod(Y,H/9)/(H/9)",
    "blinds_v": "255*mod(X,W/12)/(W/12)",
    "stripes": "255*clip(0.65*mod((X+Y)/(W/9),1)+0.35*(X+Y)/(W+H),0,1)",
    "wave": "255*clip(X/W*0.84+0.08*sin(Y/H*4*PI)+0.08,0,1)",
    "rings": f"255*clip(0.6*({_R}*3-floor({_R}*3))+0.4*{_R}/2.1,0,1)",
}


def _entries() -> list[XfadeTransition]:
    items: list[XfadeTransition] = []

    def xf(kind, label, family, name):
        items.append(XfadeTransition(kind, label, family, "xfade", name))

    def matte(kind, label, family, name):
        items.append(XfadeTransition(kind, label, family, "matte", expr=MAPS[name]))

    # Fondus (les deux premiers gardent leurs anciens identifiants)
    xf("crossfade", "Fondu enchaîné", "Fondus", "fade")
    xf("soft_dissolve", "Dissolution douce", "Fondus", "fadeslow")
    xf("xf_fadefast", "Fondu rapide", "Fondus", "fadefast")
    xf("xf_fadegrays", "Fondu en gris", "Fondus", "fadegrays")
    xf("xf_dissolve", "Dissolution en points", "Fondus", "dissolve")
    xf("xf_distance", "Fondu par distance", "Fondus", "distance")
    items.append(XfadeTransition("xf_flash", "Flash blanc", "Lumière", "flash"))
    items.append(XfadeTransition("xf_luma", "Fondu par la lumière", "Fondus", "luma"))
    matte("xf_burn", "Brûlure (nuages)", "Fondus", "clouds")
    # Glissements : B arrive par-dessus (anciens slide_*), poussée, révélation
    xf("slide_left", "Glissement vers la gauche", "Glissements", "coverleft")
    xf("slide_right", "Glissement vers la droite", "Glissements", "coverright")
    xf("slide_up", "Glissement vers le haut", "Glissements", "coverup")
    xf("slide_down", "Glissement vers le bas", "Glissements", "coverdown")
    xf("push", "Poussée vers la gauche", "Glissements", "slideleft")
    xf("xf_push_right", "Poussée vers la droite", "Glissements", "slideright")
    xf("xf_push_up", "Poussée vers le haut", "Glissements", "slideup")
    xf("xf_push_down", "Poussée vers le bas", "Glissements", "slidedown")
    xf("xf_reveal_left", "Révélation vers la gauche", "Glissements", "revealleft")
    xf("xf_reveal_right", "Révélation vers la droite", "Glissements", "revealright")
    xf("xf_reveal_up", "Révélation vers le haut", "Glissements", "revealup")
    xf("xf_reveal_down", "Révélation vers le bas", "Glissements", "revealdown")
    xf("xf_smooth_left", "Fondu glissé vers la gauche", "Glissements", "smoothleft")
    xf("xf_smooth_right", "Fondu glissé vers la droite", "Glissements", "smoothright")
    xf("xf_smooth_up", "Fondu glissé vers le haut", "Glissements", "smoothup")
    xf("xf_smooth_down", "Fondu glissé vers le bas", "Glissements", "smoothdown")
    # Volets
    xf("xf_wipe_left", "Volet vers la gauche", "Volets", "wipeleft")
    xf("xf_wipe_right", "Volet vers la droite", "Volets", "wiperight")
    xf("xf_wipe_up", "Volet vers le haut", "Volets", "wipeup")
    xf("xf_wipe_down", "Volet vers le bas", "Volets", "wipedown")
    xf("xf_wipe_tl", "Volet en coin (haut gauche)", "Volets", "wipetl")
    xf("xf_wipe_tr", "Volet en coin (haut droite)", "Volets", "wipetr")
    xf("xf_wipe_bl", "Volet en coin (bas gauche)", "Volets", "wipebl")
    xf("xf_wipe_br", "Volet en coin (bas droite)", "Volets", "wipebr")
    xf("xf_diag_tl", "Diagonale (haut gauche)", "Volets", "diagtl")
    xf("xf_diag_tr", "Diagonale (haut droite)", "Volets", "diagtr")
    xf("xf_diag_bl", "Diagonale (bas gauche)", "Volets", "diagbl")
    xf("xf_diag_br", "Diagonale (bas droite)", "Volets", "diagbr")
    xf("xf_slice_left", "Tranches vers la gauche", "Volets", "hlslice")
    xf("xf_slice_right", "Tranches vers la droite", "Volets", "hrslice")
    xf("xf_slice_up", "Tranches vers le haut", "Volets", "vuslice")
    xf("xf_slice_down", "Tranches vers le bas", "Volets", "vdslice")
    xf("xf_wind_left", "Coup de vent vers la gauche", "Volets", "hlwind")
    xf("xf_wind_right", "Coup de vent vers la droite", "Volets", "hrwind")
    xf("xf_wind_up", "Coup de vent vers le haut", "Volets", "vuwind")
    xf("xf_wind_down", "Coup de vent vers le bas", "Volets", "vdwind")
    matte("xf_wave", "Vague", "Volets", "wave")
    matte("xf_blinds_h", "Stores horizontaux", "Volets", "blinds_h")
    matte("xf_blinds_v", "Stores verticaux", "Volets", "blinds_v")
    matte("xf_stripes", "Rayures en diagonale", "Volets", "stripes")
    matte("xf_bars", "Barres au hasard", "Volets", "bars")
    # Formes
    xf("xf_circle_open", "Cercle qui s'ouvre", "Formes", "circleopen")
    xf("xf_circle_close", "Cercle qui se ferme", "Formes", "circleclose")
    xf("xf_circle_crop", "Iris (cercle noir)", "Formes", "circlecrop")
    xf("xf_rect_crop", "Iris (rectangle noir)", "Formes", "rectcrop")
    xf("xf_radial", "Horloge", "Formes", "radial")
    xf("xf_doors_open_v", "Portes qui s'ouvrent", "Formes", "vertopen")
    xf("xf_doors_close_v", "Portes qui se ferment", "Formes", "vertclose")
    xf("xf_doors_open_h", "Rideau qui s'ouvre", "Formes", "horzopen")
    xf("xf_doors_close_h", "Rideau qui se ferme", "Formes", "horzclose")
    matte("xf_diamond", "Losange", "Formes", "diamond")
    matte("xf_heart", "Cœur", "Formes", "heart")
    matte("xf_star", "Étoile", "Formes", "star")
    matte("xf_spiral", "Spirale", "Formes", "spiral")
    matte("xf_rings", "Ondes", "Formes", "rings")
    matte("xf_checker", "Damier", "Formes", "checker")
    matte("xf_blocks", "Mosaïque", "Formes", "blocks")
    # Zooms et mouvements
    # (« zoomin » d'xfade ne tombe pas au même pixel selon la taille de l'image :
    # zoom fait ici, identique dans l'aperçu et à l'export)
    items.append(XfadeTransition("xf_zoom_in", "Zoom avant", "Zooms et mouvements", "zoomin"))
    items.append(XfadeTransition("xf_zoom_through", "Zoom traversant", "Zooms et mouvements",
                                 "zoom"))
    items.append(XfadeTransition("xf_spin", "Tourbillon", "Zooms et mouvements", "spin"))
    xf("xf_whip", "Filé (flou horizontal)", "Zooms et mouvements", "hblur")
    xf("xf_squeeze_h", "Écrasement horizontal", "Zooms et mouvements", "squeezeh")
    xf("xf_squeeze_v", "Écrasement vertical", "Zooms et mouvements", "squeezev")
    # Effets
    xf("xf_pixelize", "Pixellisation", "Effets", "pixelize")
    items.append(XfadeTransition("cinema_shutter", "Obturateur cinéma", "Effets", "shutter"))
    items.append(XfadeTransition("xf_glitch", "Glitch", "Effets", "glitch"))
    # V0.20.1 : Lumière (façon CapCut) — une lumière passe par-dessus la coupe
    def light(kind, label, mode, texture=""):
        items.append(XfadeTransition(kind, label, "Lumière", mode, expr=texture))

    light("lt_leak_warm", "Fuite de lumière chaude", "leak", "warm")
    light("lt_leak_cold", "Fuite de lumière froide", "leak", "cold")
    light("lt_leak_rainbow", "Fuite de lumière arc-en-ciel", "leak", "rainbow")
    light("lt_film_burn", "Brûlure de pellicule", "burnlight")
    light("lt_sweep", "Balayage lumineux", "leak", "sweep")
    light("lt_lens_flare", "Reflet d'objectif", "leak", "flare")
    light("lt_glow", "Éclat lumineux", "glow")
    light("lt_overexpose", "Surexposition", "overexpose")
    light("lt_double_flash", "Double flash", "doubleflash")
    # V0.20.1 : Mouvement rapide — whip pan, zoom punch, tourbillon, secousse
    def motion(kind, label, mode, direction=""):
        items.append(XfadeTransition(kind, label, "Mouvement rapide", mode, ffmpeg=direction))

    motion("mv_whip_left", "Whip pan vers la gauche", "whip", "left")
    motion("mv_whip_right", "Whip pan vers la droite", "whip", "right")
    motion("mv_whip_up", "Whip pan vers le haut", "whip", "up")
    motion("mv_whip_down", "Whip pan vers le bas", "whip", "down")
    motion("mv_zoom_punch", "Zoom punch", "punch", "zoom")
    motion("mv_zoom_spin", "Zoom rotatif", "punch", "spin")
    motion("mv_spin_blur", "Tourbillon flou", "punch", "turn")
    motion("mv_shake", "Secousse", "shake")
    # V0.22 : transitions professionnelles (core/xfade_pro.py)
    from cuvio.core.xfade_pro import HEAVY_MODES, PRO_ENTRIES

    for kind, label, family, mode, option in PRO_ENTRIES:
        items.append(XfadeTransition(kind, label, family, mode, ffmpeg=option,
                                     heavy=mode in HEAVY_MODES))
    return items


XFADE_CATALOG: dict[str, XfadeTransition] = {item.kind: item for item in _entries()}
XFADE_KINDS = frozenset(XFADE_CATALOG)


def xfade_transition(kind: str) -> XfadeTransition | None:
    return XFADE_CATALOG.get(str(kind))


def combine_filters(kind: str, a: str, b: str, out: str, *, width: int, height: int,
                    fps: str, duration_s: float, prefix: str, params: dict | None = None,
                    matte: str | None = None) -> list[str]:
    """Chaînes FFmpeg qui mêlent ``[a]`` (image qui part) et ``[b]`` (image qui
    arrive), deux flux RGBA plein cadre de même durée, en ``[out]`` (RGBA).

    L'effet se termine une image avant la fin : la dernière image est B tel
    quel, à son instant réel (sinon l'image sautait à la fin de la transition)."""

    frame = _frame_seconds(fps)
    d = max(1e-3, float(duration_s))
    inner_d = max(frame, d - frame)
    lines = [f"[{b}]split[{prefix}bm][{prefix}bt]"]
    lines += _combine_inner(kind, a, f"{prefix}bm", f"{prefix}mix", width=width,
                            height=height, fps=fps, duration_s=inner_d, prefix=prefix,
                            params=params, matte=matte)
    lines.append(f"[{prefix}bt][{prefix}mix]overlay=0:0:format=rgb:eof_action=pass,"
                 f"format=rgba,trim=duration={d:.6f}[{out}]")
    return lines


def _combine_inner(kind: str, a: str, b: str, out: str, *, width: int, height: int,
                   fps: str, duration_s: float, prefix: str, params: dict | None = None,
                   matte: str | None = None) -> list[str]:
    item = XFADE_CATALOG[str(kind)]
    from cuvio.core.xfade_pro import PRO_MODES, pro_filters

    if item.mode in PRO_MODES:
        return pro_filters(item, a, b, out, width=width, height=height, fps=fps,
                           duration_s=duration_s, prefix=prefix, params=params, matte=matte)
    d = max(1e-3, float(duration_s))
    size = f"{width}x{height}"
    p = prefix
    lines: list[str] = []
    mode = item.mode
    # Après setpts / overlay, certaines versions de FFmpeg annoncent 1/0.
    # xfade exige une cadence constante explicite sur ses deux entrées.
    if mode in ("xfade", "expr"):
        name = item.ffmpeg if mode == "xfade" else "custom"
        extra = f":expr='{item.expr}'" if mode == "expr" else ""
        lines.append(f"[{a}]fps={fps},format=gbrap[{p}xa]")
        lines.append(f"[{b}]fps={fps},format=gbrap[{p}xb]")
        lines.append(f"[{p}xa][{p}xb]xfade=transition={name}:duration={d:.6f}:offset=0{extra},"
                     f"format=rgba[{out}]")
        return lines
    if mode in ("matte", "luma"):
        if mode == "matte":
            lines.append(f"color=c=black:s={size}:r={fps}:d={d:.6f},format=gray,"
                         f"trim=end_frame=1,geq=lum='{item.expr}',"
                         f"loop=loop=-1:size=1:start=0,fps={fps},"
                         f"trim=duration={d:.6f},setpts=PTS-STARTPTS,format=gbrap[{p}m]")
            source_a = a
        else:
            lines.append(f"[{a}]split[{p}la][{p}lm]")
            lines.append(f"[{p}lm]format=gray,format=gbrap[{p}m]")
            source_a = f"{p}la"
        lines.append(f"color=c=white:s={size}:r={fps}:d={d:.6f},format=gray,"
                     f"fade=t=in:st=0:d={d:.6f},format=gbrap[{p}q]")
        lines.append(f"[{source_a}]format=gbrap[{p}ta]")
        lines.append(f"[{b}]format=gbrap[{p}tb]")
        lines.append(f"[{p}m][{p}q][{p}tb][{p}ta]threshold,format=rgba[{out}]")
        return lines
    if mode == "flash":
        half = d / 2
        # coupe franche au milieu sous un éclair blanc
        _cut(lines, a, b, f"{p}fc", fps, d, p)
        lines.append(f"color=c=white:s={size}:r={fps}:d={d:.6f},format=rgba,"
                     f"fade=t=in:st=0:d={half:.6f}:alpha=1,"
                     f"fade=t=out:st={half:.6f}:d={half:.6f}:alpha=1[{p}fw]")
        lines.append(f"[{p}fc][{p}fw]overlay=0:0:format=rgb:eof_action=pass,"
                     f"format=rgba[{out}]")
        return lines
    if mode in _LIGHT_MODES or mode in _MOTION_MODES:
        return _energy_filters(item, a, b, out, width=width, height=height, fps=fps,
                               duration_s=d, prefix=p)
    if mode == "glitch":
        # coupe au milieu ; autour, l'image se dédouble en rouge / bleu et des
        # bandes glissent (filtres rapides, proportionnels à la taille)
        half = d / 2
        frame = _frame_seconds(fps)
        shift = max(2, int(round(width / 40)))
        _cut(lines, a, b, f"{p}gcut", fps, d, p)
        lines.append(f"[{p}gcut]split[{p}gc][{p}gd]")
        lines.append(f"[{p}gd]rgbashift=rh={shift}:bh={-shift}:edge=wrap,format=rgba,"
                     f"fade=t=in:st=0:d={half:.6f}:alpha=1,"
                     f"fade=t=out:st={half:.6f}:d={half:.6f}:alpha=1,split=3[{p}g0][{p}g1][{p}g2]")
        lines.append(f"[{p}g1]crop=iw:ih/7:0:ih*2/7[{p}b1]")
        lines.append(f"[{p}g2]crop=iw:ih/9:0:ih*6/9[{p}b2]")
        lines.append(f"[{p}g0][{p}b1]overlay=x=W/12:y=H*2/7:format=rgb[{p}g3]")
        lines.append(f"[{p}g3][{p}b2]overlay=x=-W/9:y=H*6/9:format=rgb[{p}gl]")
        lines.append(f"[{p}gc][{p}gl]overlay=0:0:format=rgb,format=rgba[{out}]")
        return lines
    if mode == "shutter":
        half = d / 2
        lines.append(f"[{a}]trim=duration={half:.6f},setpts=PTS-STARTPTS,fps={fps},format=gbrap[{p}s1a]")
        lines.append(f"color=c=black:s={size}:r={fps}:d={half:.6f},format=gbrap[{p}s1k]")
        lines.append(f"[{p}s1a][{p}s1k]xfade=transition=horzclose:duration={half:.6f}:offset=0,"
                     f"format=rgba[{p}s1]")
        lines.append(f"color=c=black:s={size}:r={fps}:d={d - half:.6f},format=gbrap[{p}s2k]")
        lines.append(f"[{b}]trim=start={half:.6f},setpts=PTS-STARTPTS,fps={fps},format=gbrap[{p}s2b]")
        lines.append(f"[{p}s2k][{p}s2b]xfade=transition=horzopen:duration={d - half:.6f}:"
                     f"offset=0,format=rgba[{p}s2]")
        lines.append(f"[{p}s1][{p}s2]concat=n=2:v=1:a=0,format=rgba[{out}]")
        return lines
    if mode in ("zoom", "spin", "zoomin"):
        if mode == "zoomin":
            grow_a = f"(1+1.2*t/{d:.6f})"
            chain_a = (f"scale=w='trunc(iw*{grow_a}/2)*2':h='trunc(ih*{grow_a}/2)*2':"
                       f"eval=frame,crop={width}:{height}")
            chain_b = "null"
        elif mode == "zoom":
            grow_a = f"(1+1.6*t/{d:.6f})"
            grow_b = f"(2.6-1.6*t/{d:.6f})"
            chain_a = (f"scale=w='trunc(iw*{grow_a}/2)*2':h='trunc(ih*{grow_a}/2)*2':"
                       f"eval=frame,crop={width}:{height}")
            chain_b = (f"scale=w='trunc(iw*{grow_b}/2)*2':h='trunc(ih*{grow_b}/2)*2':"
                       f"eval=frame,crop={width}:{height}")
        else:
            grow_a = f"(1+0.8*t/{d:.6f})"
            grow_b = f"(1.8-0.8*t/{d:.6f})"
            chain_a = (f"rotate=a='t/{d:.6f}*PI*0.9':c=black@1,"
                       f"scale=w='trunc(iw*{grow_a}/2)*2':h='trunc(ih*{grow_a}/2)*2':"
                       f"eval=frame,crop={width}:{height}")
            chain_b = (f"rotate=a='-(1-t/{d:.6f})*PI*0.9':c=black@1,"
                       f"scale=w='trunc(iw*{grow_b}/2)*2':h='trunc(ih*{grow_b}/2)*2':"
                       f"eval=frame,crop={width}:{height}")
        lines.append(f"[{a}]setpts=PTS-STARTPTS,{chain_a},setsar=1,fps={fps},format=gbrap[{p}za]")
        lines.append(f"[{b}]setpts=PTS-STARTPTS,{chain_b},setsar=1,fps={fps},format=gbrap[{p}zb]")
        lines.append(f"[{p}za][{p}zb]xfade=transition=fade:duration={d:.6f}:offset=0,"
                     f"format=rgba[{out}]")
        return lines
    raise ValueError(f"Transition inconnue : {kind}")


_LIGHT_MODES = {"leak", "burnlight", "glow", "overexpose", "doubleflash"}
_MOTION_MODES = {"whip", "punch", "shake"}


def _blob(cx: str, cy: str, size: str) -> str:
    return f"exp(-((X-({cx}))*(X-({cx}))+(Y-({cy}))*(Y-({cy})))/(2*({size})*({size})))"


def _light_texture(name: str) -> tuple[str, str, str]:
    """Texture de lumière (2 largeurs d'image, une seule image) : expressions geq
    r, g, b. Elle glisse ensuite devant l'image et s'ajoute en « écran »."""

    if name in ("warm", "cold", "rainbow"):
        b1 = _blob("W*0.28", "H*0.35", "H*0.42")
        b2 = _blob("W*0.55", "H*0.75", "H*0.36")
        b3 = _blob("W*0.8", "H*0.25", "H*0.5")
        if name == "warm":
            level = f"clip(1.15*({b1}+0.9*{b2}+{b3}),0,1)"
            return (f"255*{level}", f"255*pow({level},1.6)*0.62", f"255*pow({level},3)*0.25")
        if name == "cold":
            level = f"clip(1.15*({b1}+0.9*{b2}+{b3}),0,1)"
            return (f"255*pow({level},3)*0.35", f"255*pow({level},1.5)*0.75", f"255*{level}")
        return (f"255*clip(1.2*{b1}+0.4*{b3},0,1)", f"255*clip(1.1*{b2}+0.3*{b1},0,1)",
                f"255*clip(1.2*{b3}+0.3*{b2},0,1)")
    if name == "sweep":
        band = "exp(-pow((X-W/2)-(Y-H/2)*0.45,2)/(2*pow(H*0.09,2)))"
        halo = "exp(-pow((X-W/2)-(Y-H/2)*0.45,2)/(2*pow(H*0.35,2)))"
        level = f"clip({band}+0.45*{halo},0,1)"
        return (f"255*{level}", f"255*{level}*0.93", f"255*{level}*0.78")
    if name == "flare":
        core = _blob("W/2", "H*0.45", "H*0.07")
        glow = _blob("W/2", "H*0.45", "H*0.3")
        streak = "exp(-pow(Y-H*0.45,2)/(2*pow(H*0.012,2)))*exp(-pow(X-W/2,2)/(2*pow(W*0.22,2)))"
        ring = "exp(-pow(hypot(X-W*0.62,Y-H*0.6)-H*0.12,2)/(2*pow(H*0.012,2)))"
        r = f"255*clip({core}+0.5*{glow}+0.8*{streak}+0.25*{ring},0,1)"
        g = f"255*clip({core}+0.42*{glow}+0.9*{streak}+0.35*{ring},0,1)"
        bl = f"255*clip({core}+0.3*{glow}+1.0*{streak}+0.5*{ring},0,1)"
        return r, g, bl
    # brûlure : nuages orange
    clouds = ("clip(0.5+0.3*sin(X/W*9+2*sin(Y/H*5))*cos(Y/H*6+sin(X/W*5))"
              "+0.2*sin(X/W*23+Y/H*13),0,1)")
    level = f"clip(({clouds}-0.25)*1.6,0,1)"
    return (f"255*{level}", f"255*pow({level},1.8)*0.6", f"255*pow({level},4)*0.2")


def _pulse(d: float, *, peak: float = 0.5, rise: float = 0.45, fall: float = 0.45) -> str:
    """Fondus d'entrée / sortie (vers le noir ou l'alpha) autour de ``peak``."""

    top = d * peak
    up = max(0.02, d * rise)
    down = max(0.02, d * fall)
    return (f"fade=t=in:st={max(0.0, top - up):.6f}:d={up:.6f}{{alpha}},"
            f"fade=t=out:st={top:.6f}:d={down:.6f}{{alpha}}")


def _cut(lines: list[str], a: str, b: str, out: str, fps: str, d: float, p: str,
         *, at: float = 0.5, blend: float = 0.0) -> None:
    """A puis B, coupe à ``at`` (un fondu de ``blend`` s, au moins une image)."""

    frame = _frame_seconds(fps)
    span = max(frame, round(blend / frame) * frame)
    # xfade fait démarrer B à « offset » : B est donc d'abord avancé d'autant,
    # pour garder son image du moment (sinon B serait en retard)
    offset = max(0.0, round((d * at - span / 2) / frame) * frame)
    lines.append(f"[{a}]fps={fps},format=gbrap[{p}ca]")
    lines.append(f"[{b}]trim=start={offset:.6f},setpts=PTS-STARTPTS,fps={fps},format=gbrap[{p}cb]")
    lines.append(f"[{p}ca][{p}cb]xfade=transition=fade:duration={span:.6f}:"
                 f"offset={offset:.6f},format=rgba,"
                 f"trim=duration={d:.6f}[{out}]")


def _energy_filters(item: "XfadeTransition", a: str, b: str, out: str, *, width: int,
                    height: int, fps: str, duration_s: float, prefix: str) -> list[str]:
    d, p = duration_s, prefix
    size = f"{width}x{height}"
    lines: list[str] = []
    mode = item.mode
    if mode in ("leak", "burnlight"):
        # dessous : fondu (ou brûlure) ; dessus : la lumière glisse et culmine
        # au moment du passage
        if mode == "leak":
            _cut(lines, a, b, f"{p}base", fps, d, p, blend=d * 0.35)
            r, g, bl = _light_texture(item.expr)
        else:
            lines.extend(_combine_inner("xf_burn", a, b, f"{p}base", width=width,
                                         height=height, fps=fps, duration_s=d,
                                         prefix=f"{p}m"))
            r, g, bl = _light_texture("burn")
        lines.append(f"color=c=black:s={2 * width}x{height}:r={fps}:d={d:.6f},format=gbrp,"
                     f"trim=end_frame=1,geq=r='{r}':g='{g}':b='{bl}',"
                     f"loop=loop=-1:size=1:start=0,fps={fps},trim=duration={d:.6f},"
                     f"setpts=PTS-STARTPTS,"
                     f"crop={width}:{height}:x='(iw-ow)*(1-t/{d:.6f})':y=0,"
                     + _pulse(d, rise=0.5, fall=0.5).format(alpha="")
                     + f",format=gbrp[{p}light]")
        lines.append(f"[{p}base]format=gbrp[{p}bs]")
        lines.append(f"[{p}bs][{p}light]blend=all_mode=screen,format=rgba[{out}]")
        return lines
    if mode == "glow":
        _cut(lines, a, b, f"{p}base", fps, d, p, blend=d * 0.2)
        lines.append(f"[{p}base]split[{p}g1][{p}g2]")
        sigma = max(4.0, width / 45)
        lines.append(f"[{p}g2]gblur=sigma={sigma:.2f},eq=brightness=0.25:saturation=1.3,"
                     + _pulse(d, rise=0.5, fall=0.5).format(alpha="")
                     + f",format=gbrp[{p}gw]")
        lines.append(f"[{p}g1]format=gbrp[{p}gb]")
        lines.append(f"[{p}gb][{p}gw]blend=all_mode=screen,format=rgba[{out}]")
        return lines
    if mode == "overexpose":
        _cut(lines, a, b, f"{p}base", fps, d, p, blend=d * 0.15)
        pulse = f"pow(max(0,1-abs(2*t/{d:.6f}-1)),1.4)"
        lines.append(f"[{p}base]eq=brightness='0.85*{pulse}':contrast='1-0.35*{pulse}':"
                     f"saturation='1-0.5*{pulse}':eval=frame,format=rgba[{out}]")
        return lines
    if mode == "doubleflash":
        _cut(lines, a, b, f"{p}base", fps, d, p, at=0.62)
        lines.append(f"color=c=white:s={size}:r={fps}:d={d:.6f},format=rgba,"
                     + _pulse(d, peak=0.25, rise=0.12, fall=0.15).format(alpha=":alpha=1")
                     + f"[{p}f1]")
        lines.append(f"color=c=white:s={size}:r={fps}:d={d:.6f},format=rgba,"
                     + _pulse(d, peak=0.62, rise=0.1, fall=0.3).format(alpha=":alpha=1")
                     + f"[{p}f2]")
        lines.append(f"[{p}base][{p}f1]overlay=0:0:format=rgb[{p}fb]")
        lines.append(f"[{p}fb][{p}f2]overlay=0:0:format=rgb,format=rgba[{out}]")
        return lines
    ease = (f"if(lt(t/{d:.6f},0.5),4*pow(t/{d:.6f},3),1-pow(-2*t/{d:.6f}+2,3)/2)")
    if mode == "whip":
        direction = item.ffmpeg
        horizontal = direction in ("left", "right")
        stack = "hstack" if horizontal else "vstack"
        first, second = (a, b) if direction in ("left", "up") else (b, a)
        moving = ease if direction in ("left", "up") else f"(1-({ease}))"
        if horizontal:
            crop = f"crop={width}:{height}:x='ow*{moving}':y=0"
            radius = max(4, int(width / 10))
            blur = f"avgblur=sizeX={min(1024, radius)}:sizeY=1"
        else:
            crop = f"crop={width}:{height}:x=0:y='oh*{moving}'"
            radius = max(4, int(height / 7))
            blur = f"avgblur=sizeX=1:sizeY={min(1024, radius)}"
        lines.append(f"[{first}][{second}]{stack},{crop},setsar=1,"
                     f"tmix=frames=3:weights='1 2 1',format=rgba,split[{p}w1][{p}w2]")
        lines.append(f"[{p}w2]{blur},format=rgba,"
                     + _pulse(d, rise=0.32, fall=0.32).format(alpha=":alpha=1") + f"[{p}wb]")
        lines.append(f"[{p}w1][{p}wb]overlay=0:0:format=rgb,format=rgba[{out}]")
        return lines
    if mode == "punch":
        half = d / 2
        style = item.ffmpeg
        grow_a = f"(1+1.1*pow(min(t/{half:.6f},1),2))"
        grow_b = f"(1+1.1*pow(min(max(({d:.6f}-t)/{half:.6f},0),1),2))"
        if style == "zoom":
            turn_a = turn_b = ""
        else:
            angle = 0.7 if style == "spin" else 1.6
            angle_a = f"({angle}*pow(min(t/{half:.6f},1),2))"
            angle_b = f"({angle}*pow(min(max(({d:.6f}-t)/{half:.6f},0),1),2))"
            turn_a = f"rotate=a='{angle_a}':c=black@1,"
            turn_b = f"rotate=a='-{angle_b}':c=black@1,"
            if style == "turn":
                grow_a = f"(1+0.4*pow(min(t/{half:.6f},1),2))"
                grow_b = f"(1+0.4*pow(min(max(({d:.6f}-t)/{half:.6f},0),1),2))"
            # assez agrandi pour que les coins noirs de la rotation ne se voient pas
            aspect = max(width, height) / max(1, min(width, height))
            grow_a = (f"max({grow_a},abs(cos({angle_a}))+{aspect:.4f}*abs(sin({angle_a})))")
            grow_b = (f"max({grow_b},abs(cos({angle_b}))+{aspect:.4f}*abs(sin({angle_b})))")
        for side, grow, turn, label in ((a, grow_a, turn_a, "pa"), (b, grow_b, turn_b, "pb")):
            lines.append(f"[{side}]setpts=PTS-STARTPTS,{turn}"
                         f"scale=w='trunc(iw*{grow}/2)*2':h='trunc(ih*{grow}/2)*2':"
                         f"eval=frame,crop={width}:{height},setsar=1,format=rgba[{p}{label}]")
        _cut(lines, f"{p}pa", f"{p}pb", f"{p}pc", fps, d, p)
        sigma = max(3.0, width / 60)
        lines.append(f"[{p}pc]tmix=frames=3:weights='1 2 1',split[{p}p1][{p}p2]")
        lines.append(f"[{p}p2]gblur=sigma={sigma:.2f},format=rgba,"
                     + _pulse(d, rise=0.3, fall=0.3).format(alpha=":alpha=1") + f"[{p}pbl]")
        lines.append(f"[{p}p1][{p}pbl]overlay=0:0:format=rgb,format=rgba[{out}]")
        return lines
    if mode == "shake":
        _cut(lines, a, b, f"{p}base", fps, d, p)
        amount = f"(max(0,1-abs(2*t/{d:.6f}-1)))"
        lines.append(f"[{p}base]scale=w='trunc(iw*1.12/2)*2':h='trunc(ih*1.12/2)*2',"
                     f"crop={width}:{height}:"
                     f"x='(iw-ow)/2+(iw-ow)/2*0.95*sin(t*71)*{amount}':"
                     f"y='(ih-oh)/2+(ih-oh)/2*0.95*cos(t*57)*{amount}',setsar=1,"
                     f"format=rgba,split[{p}s1][{p}s2]")
        lines.append(f"[{p}s2]avgblur=sizeX={max(2, int(width / 60))}:"
                     f"sizeY={max(2, int(height / 60))},format=rgba,"
                     + _pulse(d, rise=0.3, fall=0.3).format(alpha=":alpha=1") + f"[{p}sb]")
        lines.append(f"[{p}s1][{p}sb]overlay=0:0:format=rgb,format=rgba[{out}]")
        return lines
    raise ValueError(item.kind)


def _frame_seconds(fps: str) -> float:
    try:
        num, den = str(fps).split("/", 1)
        return max(1e-3, int(den) / max(1, int(num)))
    except (TypeError, ValueError):
        return 1 / 25


__all__ = ["XfadeTransition", "XFADE_CATALOG", "XFADE_KINDS", "FAMILIES", "MAPS",
           "xfade_transition", "combine_filters"]
