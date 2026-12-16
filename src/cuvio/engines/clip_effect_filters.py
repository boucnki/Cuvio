"""Filtres FFmpeg de la pile d'effets d'un clip (V0.10.0).

Une seule fonction, partagée par le lecteur et l'export : les effets sont
appliqués juste après la mise à la taille de sortie (480x270 dans le lecteur,
taille d'export à l'export). Tous les réglages sont exprimés en proportion de
la hauteur de sortie, si bien que les deux images se ressemblent.

Intensité :
- 100 % : effet complet ;
- entre 0 et 100 % : mélange avec l'image d'origine (``blend``), sauf pour les
  effets qui ont un réglage d'intensité natif (noir et blanc, vignette, halo…) ;
- animée (images-clés ``effect:<id>``) : l'expression est évaluée à chaque
  image (temps du clip).
"""

from __future__ import annotations

import math

from cuvio.core.clip_effects import ClipEffect
from cuvio.core.models import TimelineClip
from cuvio.engines.keyframe_expression import property_keyframe_expression

# Pseudo-hasard déterministe du tremblement (sommes de sinus incommensurables).
# V0.10.1 : mouvement de caméra à l'épaule (1 à 3 oscillations par seconde)
# au lieu d'une vibration de 7 à 13 Hz, jugée bien trop nerveuse.
_SHAKE_X = "(0.55*sin(T*7.3)+0.30*sin(T*11.9+1.7)+0.15*sin(T*19.1+0.4))"
_SHAKE_Y = "(0.55*sin(T*6.1+2.1)+0.30*sin(T*13.7+0.3)+0.15*sin(T*17.3+2.9))"
# Marge maximale (100 %) en part de l'image, et courbe de l'intensité :
# le curseur est progressif (4 % = à peine perceptible).
SHAKE_MAX_MARGIN = 0.035
SHAKE_CURVE = 1.6


AUDIO_EFFECT_KINDS = frozenset({"voix_sous_leau"})


def active_effects(clip: TimelineClip) -> list[ClipEffect]:
    """Effets d'IMAGE actifs (les effets audio passent par ``clip_audio_filters``)."""

    return [
        item for item in getattr(clip, "effects", [])
        if item.enabled and item.kind not in AUDIO_EFFECT_KINDS
        and (item.amount > 0.0 or clip.has_property_animation(item.property_name))
    ]


def clip_audio_filters(clip: TimelineClip) -> str:
    """V0.10.5 : filtres audio des effets du clip (suffixe « ,f1,f2 »).

    Même chaîne dans le lecteur et l'export, juste après l'amélioration de
    la voix.
    """

    parts: list[str] = []
    for item in getattr(clip, "effects", []):
        if not item.enabled or item.kind not in AUDIO_EFFECT_KINDS or item.amount <= 0.0:
            continue
        if item.kind == "voix_sous_leau":
            # V0.10.6 : beaucoup plus marqué (Clément n'entendait pas la
            # différence) : voix très étouffée, qui ondule et « glougloute ».
            a = max(0.0, min(1.0, float(item.amount) / 100.0))
            cut = 2800.0 - 2300.0 * a
            parts += [
                "highpass=f=110",
                f"lowpass=f={cut:.0f}",
                f"lowpass=f={cut * 1.2:.0f}",
                f"vibrato=f=6.5:d={0.2 + 0.5 * a:.3f}",
                f"tremolo=f=8:d={0.15 + 0.35 * a:.3f}",
                f"flanger=delay=6:depth={2 + 6 * a:.1f}:regen=35:width=70:speed=0.35",
                "aecho=0.8:0.75:24|47:0.45|0.3",
                f"volume={1.5 + 2.3 * a:.3f}",
                "alimiter=limit=0.95",
            ]
    return ("," + ",".join(parts)) if parts else ""


def effects_are_time_dependent(clip: TimelineClip) -> bool:
    """Vrai si une image fixe doit être recalculée à chaque image."""

    for effect in active_effects(clip):
        if effect.kind in ("grain", "tremblement", "vhs", "fuite_lumiere"):
            return True
        if clip.property_changes_over_time(effect.property_name):
            return True
    return False


def _amount_expression(clip: TimelineClip, effect: ClipEffect, time: str) -> str | None:
    """Intensité 0..1 animée (expression), ou None si constante."""

    if not clip.property_changes_over_time(effect.property_name):
        return None
    expression = property_keyframe_expression(
        clip.keyframes_for(effect.property_name),
        time_expression=time,
        value_scale=0.01,
    )
    return f"clip({expression},0,1)"


def _static_amount(clip: TimelineClip, effect: ClipEffect) -> float:
    keyframes = clip.keyframes_for(effect.property_name)
    value = float(keyframes[0].value) if keyframes else float(effect.amount)
    return max(0.0, min(1.0, value / 100.0))


def _full_filter(effect: ClipEffect, out_width: int, out_height: int) -> list[str]:
    """Chaîne de l'effet à pleine intensité (sans branche)."""

    h = max(2, int(out_height))
    w = max(2, int(out_width))
    scale = h / 1080.0
    kind = effect.kind
    if kind == "sepia":
        return [
            "colorchannelmixer=.393:.769:.189:0:.349:.686:.168:0:.272:.534:.131"
        ]
    if kind == "flou":
        return [_blur(max(0.3, 14.0 * scale), steps=2)]
    if kind == "nettete":
        size = 5 if h < 720 else 9
        return [f"unsharp={size}:{size}:2.0:{size}:{size}:0"]
    if kind == "grain":
        return ["noise=alls=28:allf=t+u:all_seed=19"]
    if kind == "decalage_rvb":
        shift = max(1, round(14.0 * w / 1920.0))
        return [f"rgbashift=rh=-{shift}:bh={shift}"]
    if kind == "flash":
        return ["colorlevels=romin=1:gomin=1:bomin=1"]
    if kind == "pixels":
        block = max(2, round(36.0 * scale))
        return [f"pixelize=w={block}:h={block}:m=avg"]
    if kind == "vhs":
        shift = max(1, round(5.0 * w / 1920.0))
        line = max(2, round(4.0 * scale))
        return [
            "hue=s=0.7",
            "colorbalance=rs=0.06:bs=-0.04:rm=0.04:bm=-0.03",
            f"gblur=sigma={max(0.3, 1.6 * scale):.4f}:sigmaV=0.3",
            f"rgbashift=rh=-{shift}:bh={shift}",
            "noise=alls=16:allf=t+u:all_seed=7",
            # Assombrissement MOYEN identique à toute taille : une ligne d'un
            # pixel toutes les 2 lignes (lecteur 270p) ou toutes les 4 (1080p).
            f"drawgrid=w=iw:h={line}:t=1:c=black@{min(1.0, 0.075 * line):.3f}",
        ]
    if kind == "bandes_cinema":
        # Hauteur visible pour 2,39:1 ; arrondie à l'image paire.
        bar = max(0, round((h - w / 2.39) / 2))
        chain = ["colorbalance=rs=0.05:bs=-0.04:rh=0.04:bh=-0.05",
                 "eq=contrast=1.08:saturation=1.08"]
        if bar > 0:
            chain += [f"drawbox=x=0:y=0:w=iw:h={bar}:color=black:t=fill",
                      f"drawbox=x=0:y=ih-{bar}:w=iw:h={bar}:color=black:t=fill"]
        return chain
    if kind == "sous_leau":
        return [
            "colorchannelmixer=rr=0.45:rg=0.08:rb=0.0:gr=0.04:gg=0.78:gb=0.1:"
            "br=0.04:bg=0.22:bb=0.72",
            f"gblur=sigma={max(0.3, 3.0 * scale):.4f}",
            "eq=contrast=0.95:brightness=-0.03:saturation=1.1",
        ]
    # V0.10.4 : looks couleur en un clic (l'intensité mélange avec l'origine).
    if kind == "look_cine":
        return ["colorbalance=rs=-0.08:gs=-0.02:bs=0.12:rm=0.03:bm=-0.03:"
                "rh=0.10:gh=0.03:bh=-0.08",
                "eq=contrast=1.1:saturation=1.12"]
    if kind == "look_chaud":
        return ["colorbalance=rs=0.06:bs=-0.07:rm=0.07:gm=0.02:bm=-0.07:rh=0.05:bh=-0.05",
                "eq=saturation=1.08:brightness=0.01"]
    if kind == "look_froid":
        return ["colorbalance=rs=-0.06:bs=0.08:rm=-0.05:bm=0.07:rh=-0.03:bh=0.05",
                "eq=contrast=1.05:saturation=0.95"]
    if kind == "look_desature":
        return ["eq=saturation=0.55:contrast=1.06",
                "colorbalance=gs=0.03:bs=0.02:rh=0.02"]
    if kind == "look_nb_contraste":
        return ["hue=s=0", "eq=contrast=1.35:brightness=-0.03",
                "curves=all='0/0 0.25/0.15 0.75/0.88 1/1'"]
    if kind == "look_pastel":
        return ["eq=saturation=0.78:contrast=0.84:brightness=0.05",
                "colorbalance=rh=0.04:bh=0.03:gs=0.02"]
    if kind == "flou_mouvement":
        # Traînée : chaque image mélangée aux deux précédentes.
        return ["tmix=frames=3:weights='1 2 3'"]
    if kind == "cadre_photo":
        border = max(2, round(0.035 * h))
        return [f"drawbox=x=0:y=0:w=iw:h=ih:color=0xF4F1EA:t={border}"]
    raise ValueError(kind)



# V0.12.6 : un grand flou gaussien est calculé sur une image réduite au quart
# puis agrandie à la taille exacte (même résultat à 1 niveau près, 2 à 2,5
# fois moins de calcul en 1080p/4K). Les petits flous (lecteur) ne changent pas.
REDUCED_BLUR_SIGMA = 12.0
_BLUR_TOKEN = "@flou:"


def _blur(sigma: float, steps: int = 1) -> str:
    return f"{_BLUR_TOKEN}{sigma:.4f}:{int(steps)}"


def _gblur_text(sigma: float, steps: int) -> str:
    return f"gblur=sigma={sigma:.4f}" + (f":steps={steps}" if steps != 1 else "")


def _emit_linear(graph: list[str], head: str, filters: list[str], name: str,
                 *, reduce: bool = True) -> str:
    """Écrit ``head`` (étiquettes « [a] » ou début de chaîne) + ``filters`` ;
    renvoie la chaîne à poursuivre.

    Un grand flou devient : split → (réduction, flou, agrandissement à la
    taille de la référence). ``reduce=False`` garde le flou ordinaire (un
    effet coupé hors de sa plage doit rendre l'image intacte).
    """

    if head.endswith("]"):
        prefix, items = head, []
    else:
        prefix, items = "", ([head] if head else [])
    count = 0
    for item in filters:
        if not item.startswith(_BLUR_TOKEN):
            items.append(item)
            continue
        body = item[len(_BLUR_TOKEN):]
        enable = body[body.index(":enable="):] if ":enable=" in body else ""
        sigma_text, steps_text = body.split(":")[:2]
        sigma, steps = float(sigma_text), int(steps_text)
        if not reduce or enable or sigma < REDUCED_BLUR_SIGMA:
            items.append(_gblur_text(sigma, steps) + enable)
            continue
        small, ref, blurred = f"{name}_r{count}a", f"{name}_r{count}r", f"{name}_r{count}s"
        count += 1
        graph.append(prefix + ",".join(items + [f"split=2[{small}][{ref}]"]))
        graph.append(f"[{small}]scale=iw/4:ih/4:flags=area,"
                     f"{_gblur_text(sigma / 4.0, steps)}[{blurred}]")
        prefix, items = f"[{blurred}][{ref}]", ["scale=w=rw:h=rh:flags=bicubic"]
    return prefix + ",".join(items)


def _active_spans(clip: TimelineClip, effect: ClipEffect, fps: float) -> list[tuple[float, float]] | None:
    """Plages (temps du clip, s) où l'intensité animée n'est pas nulle.

    None : toujours actif (ou trop de plages) — rien à couper.
    """

    step = 1.0 / max(1.0, float(fps))
    count = max(1, int(round(clip.duration_us / 1_000_000 / step)) + 1)
    spans: list[list[float]] = []
    active_frames = 0
    for index in range(count):
        seconds = index * step
        value = clip.property_value_at(
            effect.property_name, clip.timeline_start_us + round(seconds * 1_000_000)
        )
        if value > 0.05:
            active_frames += 1
            if spans and seconds - spans[-1][1] <= 1.5 * step:
                spans[-1][1] = seconds
            else:
                spans.append([seconds, seconds])
    if active_frames >= count or len(spans) > 30:
        return None
    return [(max(0.0, a - 1.5 * step), b + 1.5 * step) for a, b in spans]


def _enable_option(spans: list[tuple[float, float]] | None) -> str:
    if spans is None:
        return ""
    if not spans:
        return ":enable='0'"
    return ":enable='" + "+".join(f"between(t,{a:.4f},{b:.4f})" for a, b in spans) + "'"


def _with_enable(item: str, enable: str) -> str:
    if not enable:
        return item
    if item.startswith(_BLUR_TOKEN):
        return item + enable
    return item + (enable if "=" in item else "=" + enable.lstrip(":"))


def _opacity_commands(
    clip: TimelineClip, effect: ClipEffect, blend_name: str, fps: float
) -> str:
    """``sendcmd`` qui règle l'opacité du mélange image par image.

    Une expression évaluée à chaque pixel (``blend=all_expr``) coûtait ~0,3 s
    par image en 1080p ; une opacité réglée par commande ne coûte rien.
    FFmpeg ignore une opacité de 1,0 envoyée par commande : on plafonne à
    0,9999 (identique en 8 bits).
    """

    step = 1.0 / max(1.0, float(fps))
    count = max(1, int(round(clip.duration_us / 1_000_000 / step)) + 1)
    commands: list[str] = []
    last = None
    for index in range(count):
        seconds = index * step
        value = clip.property_value_at(
            effect.property_name, clip.timeline_start_us + round(seconds * 1_000_000)
        ) / 100.0
        value = round(max(0.0, min(0.9999, value)), 4)
        if last is None or abs(value - last) >= 0.002:
            # Un peu avant l'image : la commande s'applique dès son arrivée.
            when = max(0.0, seconds - step / 2)
            commands.append(f"{when:.4f} {blend_name} all_opacity {value}")
            last = value
    return "sendcmd=c='" + ";".join(commands) + "'"


def _mixed(
    graph: list[str],
    chain: list[str],
    full: list[str],
    *,
    opacity: float,
    commands: str | None,
    namespace: str,
    enable: str = "",
) -> list[str]:
    """Mélange image traitée / image d'origine (opacité fixe ou animée)."""

    original = f"{namespace}_o"
    source = f"{namespace}_s"
    styled = f"{namespace}_f"
    prefix = (commands + ",") if commands else ""
    graph.append(",".join(chain) + f",{prefix}format=gbrp,split=2[{original}][{source}]")
    # V0.12.6 : hors des plages où l'intensité animée est non nulle, l'effet
    # et le mélange sont coupés (``enable``) : l'image passe telle quelle.
    styled_chain = [_with_enable(item, enable) for item in full]
    graph.append(_emit_linear(graph, f"[{source}]", styled_chain, namespace, reduce=not enable)
                 + f",format=gbrp[{styled}]")
    return [
        f"[{styled}][{original}]blend@{namespace}=all_mode=normal:"
        f"all_opacity={min(0.9999, opacity):.4f}{enable}"
    ]


def _source_time(clip: TimelineClip, variable: str = "t") -> str:
    """Temps de la SOURCE (lecteur découpé = export). ``geq`` nomme le
    temps ``T``, les autres filtres ``t``."""

    return (
        f"({variable}*{float(clip.speed_percent) / 100.0:.9f}"
        f"+{int(clip.source_in_us) / 1_000_000:.6f})"
    )


def _fitted_size(clip: TimelineClip, media, out_width: int, out_height: int) -> tuple[int, int]:
    """Taille de l'image après l'ajustement au cadre (comme
    ``force_original_aspect_ratio=decrease``)."""

    out_width, out_height = max(2, int(out_width)), max(2, int(out_height))
    if media is None or not getattr(media, "width", 0) or not getattr(media, "height", 0):
        return out_width, out_height
    from cuvio.engines.visual_effects import cropped_source_size

    sw, sh = cropped_source_size(clip, int(media.width), int(media.height))
    sw, sh = max(1.0, float(sw)), max(1.0, float(sh))
    if out_width * sh > out_height * sw:
        return max(2, int(round(sw * out_height / sh))), out_height
    return out_width, max(2, int(round(sh * out_width / sw)))


def _background_blur(
    graph: list[str], chain: list[str], effect: ClipEffect,
    out_width: int, out_height: int, name: str,
) -> list[str]:
    """Image ajustée posée sur une copie floue qui remplit tout le cadre.

    L'intensité règle le flou ; l'effet ne s'anime pas (la taille de l'image
    change : un mélange image par image n'aurait pas de sens).
    """

    w = max(2, int(out_width) // 2 * 2)
    h = max(2, int(out_height) // 2 * 2)
    amount = max(0.0, min(1.0, float(effect.amount) / 100.0))
    sigma = max(1.0, (6.0 + 44.0 * amount) * h / 1080.0)
    fg, bg0, bg = f"{name}_ff", f"{name}_fb0", f"{name}_fb"
    graph.append(",".join(chain) + f",split=2[{fg}][{bg0}]")
    graph.append(
        f"[{bg0}]scale={w}:{h}:force_original_aspect_ratio=increase:flags=bilinear,"
        f"crop={w}:{h},gblur=sigma={sigma:.3f}:steps=2,"
        f"eq=brightness=-0.05:saturation=0.9[{bg}]"
    )
    return [f"[{bg}][{fg}]overlay=x=(main_w-overlay_w)/2:y=(main_h-overlay_h)/2:format=auto"]


# Fuite de lumière : deux taches chaudes qui glissent (calculées en 64x36,
# puis agrandies : une lumière diffuse n'a pas besoin de plus).
_LEAK_A = ("exp(-(pow(X/W-(0.5+0.55*sin(T*0.55+1.0)),2)"
           "+pow(Y/H-(0.4+0.3*sin(T*0.43)),2)*1.6)/0.16)")
_LEAK_B = ("exp(-(pow(X/W-(0.5+0.6*sin(T*0.37+4.0)),2)*0.8"
           "+pow(Y/H-(0.6+0.3*sin(T*0.61+2.0)),2)*1.4)/0.10)")


def _light_leak(
    graph: list[str], chain: list[str], clip: TimelineClip, effect: ClipEffect,
    out_width: int, out_height: int, name: str,
    animated_t: str | None, amount: float, fps: float,
) -> list[str]:
    time = _source_time(clip, "T")
    a = _LEAK_A.replace("T", time)
    b = _LEAK_B.replace("T", time)
    pulse = f"(0.75+0.25*sin({time}*1.7))"
    base, src, leak = f"{name}_lb", f"{name}_ls", f"{name}_ll"
    commands = _opacity_commands(clip, effect, f"blend@{name}", fps) if animated_t else None
    prefix = (commands + ",") if commands else ""
    w = max(2, int(out_width))
    h = max(2, int(out_height))
    graph.append(",".join(chain) + f",{prefix}format=gbrp,split=2[{base}][{src}]")
    graph.append(
        f"[{src}]scale=64:36:flags=area,format=gbrp,"
        f"geq=r='255*min(1,1.3*({a})*{pulse}+1.0*({b}))':"
        f"g='255*min(1,0.7*({a})*{pulse}+0.38*({b}))':"
        f"b='255*min(1,0.25*({a})*{pulse}+0.32*({b}))',"
        f"scale={w}:{h}:flags=bicubic,format=gbrp[{leak}]"
    )
    return [
        f"[{base}][{leak}]blend@{name}=all_mode=screen:"
        f"all_opacity={min(0.9999, 0.0 if animated_t else amount):.4f}"
    ]


def _censor_zone(
    graph: list[str], chain: list[str], clip: TimelineClip, effect: ClipEffect,
    out_height: int, name: str, animated_t: str | None, amount: float, fps: float,
) -> list[str]:
    p = effect.params or {}
    x = max(0.0, min(0.95, float(p.get("x", 0.35))))
    y = max(0.0, min(0.95, float(p.get("y", 0.25))))
    w = max(0.02, min(1.0 - x, float(p.get("w", 0.3))))
    h = max(0.02, min(1.0 - y, float(p.get("h", 0.4))))
    block = max(2, round(28.0 * max(2, int(out_height)) / 1080.0))
    orig, base, region, px, done = (f"{name}_{k}" for k in ("co", "cb", "cr", "cp", "cd"))
    commands = _opacity_commands(clip, effect, f"blend@{name}", fps) if animated_t else None
    prefix = (commands + ",") if commands else ""
    full = animated_t is None and amount >= 0.999999
    if full:
        graph.append(",".join(chain) + f",format=gbrp,split=2[{base}][{region}]")
    else:
        graph.append(
            ",".join(chain) + f",{prefix}format=gbrp,split=3[{orig}][{base}][{region}]"
        )
    graph.append(
        f"[{region}]crop=w='max(2,trunc(iw*{w:.5f}))':h='max(2,trunc(ih*{h:.5f}))':"
        f"x='trunc(iw*{x:.5f})':y='trunc(ih*{y:.5f})',"
        f"pixelize=w={block}:h={block}:m=avg[{px}]"
    )
    graph.append(
        f"[{base}][{px}]overlay=x='trunc(main_w*{x:.5f})':y='trunc(main_h*{y:.5f})',"
        f"format=gbrp[{done}]"
    )
    if full:
        return [f"[{done}]null"]
    return [
        f"[{done}][{orig}]blend@{name}=all_mode=normal:"
        f"all_opacity={min(0.9999, 0.0 if animated_t else amount):.4f}"
    ]


def apply_clip_effects(
    graph: list[str],
    chain: list[str],
    clip: TimelineClip,
    *,
    out_width: int,
    out_height: int,
    namespace: str,
    fps: float = 30.0,
    media=None,
) -> list[str]:
    """Ajoute la pile d'effets du clip à ``chain`` (renvoie la chaîne à suivre).

    ``media`` (V0.10.4) donne la taille de l'image ajustée, nécessaire au
    « Zoom vers un point » (le zoom garde la taille de l'image).
    """

    for index, effect in enumerate(active_effects(clip)):
        name = f"{namespace}fx{index}"
        animated_t = _amount_expression(clip, effect, "t")
        amount = _static_amount(clip, effect)
        kind = effect.kind
        # V0.12.6 : intensité animée → effet coupé là où elle vaut 0.
        enable = _enable_option(_active_spans(clip, effect, fps)) if animated_t else ""
        if kind == "noir_blanc":
            weight = animated_t or f"{amount:.6f}"
            chain.append(f"hue=s='1-({weight})'{enable}")
            continue
        if kind == "vignette":
            if animated_t:
                chain.append(f"vignette=angle='({animated_t})*PI/2.6':eval=frame{enable}")
                continue
            # V0.12.6 : vignette fixe = masque calculé UNE fois (sur la
            # première image, donc à la bonne taille) puis multiplié : 4 à
            # 12 fois plus rapide que ``vignette`` recalculé à chaque image.
            base, first, mask = f"{name}_vb", f"{name}_v1", f"{name}_vm"
            graph.append(",".join(chain) + f",format=gbrp,split=2[{base}][{first}]")
            graph.append(
                f"[{first}]trim=end_frame=1,lutrgb=r=255:g=255:b=255,"
                f"vignette=angle='({amount:.6f})*PI/2.6':eval=init:dither=0[{mask}]"
            )
            # Une seule image de masque, réutilisée (repeatlast) pour toutes.
            chain = [f"[{base}][{mask}]blend=all_mode=multiply:repeatlast=1"]
            continue
        if kind == "zoom_point":
            width, height = _fitted_size(clip, media, out_width, out_height)
            # Temps = numéro de l'image d'entrée / cadence : exact et identique
            # dans le lecteur (projet découpé) et à l'export.
            level = _amount_expression(clip, effect, f"(in/{fps:.6f})") or f"{amount:.6f}"
            params = effect.params or {}
            cx = max(0.0, min(1.0, float(params.get("cx", 0.5))))
            cy = max(0.0, min(1.0, float(params.get("cy", 0.5))))
            # V0.10.5 (Ken Burns) : le centre glisse de from_cx/from_cy vers
            # cx/cy à mesure que le zoom monte (jusqu'à « peak »). Tout se
            # fait DANS l'image : jamais de bord noir, contrairement à un
            # déplacement par la position du clip.
            peak = max(0.01, float(params.get("peak", 0.0) or 0.0))
            if "from_cx" in params:
                fx = float(params["from_cx"])
                fy = float(params.get("from_cy", 0.5))
                progress = f"min(1,({level})/{peak:.5f})"
                centre_x = f"({fx:.5f}+({cx - fx:.5f})*{progress})"
                centre_y = f"({fy:.5f}+({cy - fy:.5f})*{progress})"
            else:
                centre_x, centre_y = f"{cx:.5f}", f"{cy:.5f}"
            # RVB plein (gbrp) : en YUV 4:2:0, zoompan aligne le recadrage sur
            # 2 pixels, soit 2 px d'écart dans le lecteur (480x270) contre
            # 0,5 px à l'export (mesuré : 1 à 1,5 px de décalage).
            chain.append("format=gbrp")
            if height < 720:
                # Petite image (lecteur) : zoompan recadre au pixel entier ;
                # en travaillant à 2x, l'erreur tombe sous le demi-pixel.
                chain.append("scale=iw*2:ih*2:flags=bicubic")
            chain.append(
                f"zoompan=z='1+0.5*({level})':"
                f"x='max(0,min(iw-iw/zoom,{centre_x}*iw-iw/zoom/2))':"
                f"y='max(0,min(ih-ih/zoom,{centre_y}*ih-ih/zoom/2))':"
                f"d=1:s={width}x{height}:fps={fps:.6f}"
            )
            continue
        if kind == "fond_flou":
            chain = _background_blur(graph, chain, effect, out_width, out_height, name)
            continue
        if kind == "fuite_lumiere":
            chain = _light_leak(
                graph, chain, clip, effect, out_width, out_height, name,
                animated_t, amount, fps,
            )
            continue
        if kind == "censure_zone":
            chain = _censor_zone(
                graph, chain, clip, effect, out_height, name, animated_t, amount, fps,
            )
            continue
        if kind == "halo":
            glow_source = f"{name}_hs"
            glow_base = f"{name}_hb"
            glow = f"{name}_hg"
            sigma = max(1.0, 34.0 * max(2, int(out_height)) / 1080.0)
            commands = (
                _opacity_commands(clip, effect, f"blend@{name}", fps) if animated_t else None
            )
            prefix = (commands + ",") if commands else ""
            graph.append(",".join(chain) + f",{prefix}format=gbrp,split=2[{glow_base}][{glow_source}]")
            graph.append(
                _emit_linear(graph, f"[{glow_source}]",
                             [f"curves=all='0/0 0.35/0.1 0.8/0.9 1/1'{enable}",
                              _with_enable(_blur(sigma), enable)], name)
                + f"[{glow}]"
            )
            # V0.10.1 : l'image d'origine en PREMIER. FFmpeg calcule
            # « haut + (fusion - haut) × opacité » : avec la lueur en haut,
            # une intensité partielle montrait surtout la lueur floue et
            # sombre (l'image s'assombrissait au lieu de briller).
            chain = [
                f"[{glow_base}][{glow}]blend@{name}=all_mode=screen:"
                f"all_opacity={min(0.9999, 0.0 if animated_t else amount):.4f}{enable}"
            ]
            continue
        if kind == "tremblement":
            # V0.10.3 : plus de zoom. L'image est bordée en miroir d'une marge
            # FIXE (proportionnelle à la hauteur de sortie), puis une fenêtre
            # de la taille d'origine s'y promène. Avant, la marge dépendait de
            # l'intensité : une intensité animée zoomait l'export autrement
            # que le lecteur (qui ne voit qu'un morceau de la courbe).
            strength = (
                f"pow({animated_t},{SHAKE_CURVE})" if animated_t
                else f"{amount ** SHAKE_CURVE:.6f}"
            )
            if animated_t is None and amount <= 0.0:
                continue
            margin = max(2, 2 * math.ceil(SHAKE_MAX_MARGIN * max(2, int(out_height)) / 2))
            # Temps de la SOURCE : le lecteur, qui démarre au milieu d'un clip
            # (projet découpé à la tête de lecture), tremble comme l'export.
            source_time = (
                f"(t*{float(clip.speed_percent) / 100.0:.9f}"
                f"+{int(clip.source_in_us) / 1_000_000:.6f})"
            )
            sx = _SHAKE_X.replace("T", source_time)
            sy = _SHAKE_Y.replace("T", source_time)
            chain.extend([
                "format=gbrp",
                f"pad=w=iw+{2 * margin}:h=ih+{2 * margin}:x={margin}:y={margin}",
                f"fillborders=left={margin}:right={margin}:top={margin}:"
                f"bottom={margin}:mode=mirror",
                f"crop=w=iw-{2 * margin}:h=ih-{2 * margin}:"
                f"x='{margin}+{margin}*({strength})*{sx}':"
                f"y='{margin}+{margin}*({strength})*{sy}'",
            ])
            continue
        full = _full_filter(effect, out_width, out_height)
        if animated_t is None and amount >= 0.999999:
            # Même format que le mélange : lecteur et export traitent les
            # mêmes plans de couleur (sinon la pixellisation ou le décalage
            # RVB tombaient sur des plans sous-échantillonnés différents).
            chain = [_emit_linear(graph, ",".join(chain), ["format=gbrp", *full], name)]
            continue
        chain = _mixed(
            graph, chain, full,
            opacity=0.0 if animated_t else amount,
            commands=_opacity_commands(clip, effect, f"blend@{name}", fps) if animated_t else None,
            namespace=name,
            enable=enable,
        )
    return chain


__all__ = [
    "AUDIO_EFFECT_KINDS",
    "active_effects",
    "apply_clip_effects",
    "clip_audio_filters",
    "effects_are_time_dependent",
]
