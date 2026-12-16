"""Calques (V0.10.7) : filtres partagés par le lecteur et l'export.

* ``apply_clip_frame_style`` : bordure et coins arrondis d'un clip. Le masque
  et l'anneau de bordure sont calculés UNE fois (une image ``geq``) puis
  répétés : le coût par image se limite à une superposition et un produit.
* ``TrackLayers`` : construit le flux d'une piste. Les clips en mode Normal
  restent superposés comme avant (aucun changement de rendu) ; chaque autre
  mode de fusion a son propre flux, fusionné avec les pistes du dessous par
  le filtre ``blend``, la transparence du clip dosant le résultat.
"""

from __future__ import annotations

from cuvio.core.layers import BLEND_MODES, blend_mode
from cuvio.core.models import TimelineClip


def _sdf(width: int, height: int, radius: float, inset: float) -> str:
    """Distance signée au rectangle arrondi (négative à l'intérieur), en px."""

    r = max(0.0, radius - inset)
    cx, cy = width / 2.0, height / 2.0
    ax = max(0.0, cx - inset - r)
    ay = max(0.0, cy - inset - r)
    qx = f"(abs(X+0.5-{cx:.3f})-{ax:.3f})"
    qy = f"(abs(Y+0.5-{cy:.3f})-{ay:.3f})"
    return (
        f"(hypot(max({qx},0),max({qy},0))+min(max({qx},{qy}),0)-{r:.3f})"
    )


def _mask_shape_alpha(mask, width: int, height: int) -> str:
    """Opacité (0..1) d'une forme de masque, bord adouci par la distance."""

    short = max(2, min(width, height))
    feather = max(1.0, short * float(mask.feather_percent) / 100.0)
    cx = (mask.x + mask.w / 2.0) * width
    cy = (mask.y + mask.h / 2.0) * height
    rx = max(0.5, mask.w * width / 2.0)
    ry = max(0.5, mask.h * height / 2.0)
    if mask.shape == "ellipse":
        # Distance approchée (exacte pour un cercle) : assez juste pour un
        # bord adouci, et calculée une seule fois par masque.
        k = f"hypot((X+0.5-{cx:.3f})/{rx:.3f},(Y+0.5-{cy:.3f})/{ry:.3f})"
        distance = f"(({k})-1)*{min(rx, ry):.3f}"
    else:
        radius = min(rx, ry) * (0.5 if mask.shape == "rounded" else 0.0)
        qx = f"(abs(X+0.5-{cx:.3f})-{rx - radius:.3f})"
        qy = f"(abs(Y+0.5-{cy:.3f})-{ry - radius:.3f})"
        distance = f"(hypot(max({qx},0),max({qy},0))+min(max({qx},{qy}),0)-{radius:.3f})"
    alpha = f"clip(0.5-({distance})/{feather:.3f},0,1)"
    return f"(1-{alpha})" if mask.invert else alpha


def masks_alpha(masks, width: int, height: int) -> str:
    """Combinaison des masques, dans l'ordre : Ajouter = union, Retirer =
    soustraction. Un premier masque « Retirer » part de l'image entière."""

    expression = ""
    for index, mask in enumerate(masks):
        shape = _mask_shape_alpha(mask, width, height)
        if index == 0:
            expression = shape if mask.mode == "add" else f"(1-{shape})"
        elif mask.mode == "add":
            expression = f"max({expression},{shape})"
        else:
            expression = f"min({expression},1-{shape})"
    return expression


def frame_style_sizes(clip: TimelineClip, width: int, height: int) -> tuple[float, float]:
    """Rayon des coins et épaisseur de bordure, en pixels de l'image du clip."""

    short = max(2, min(int(width), int(height)))
    radius = short / 2.0 * max(0.0, min(100.0, clip.corner_radius_percent)) / 100.0
    border = short * max(0.0, min(20.0, clip.border_percent)) / 100.0
    return radius, border


def apply_clip_frame_style(
    graph: list[str],
    chain: list[str],
    clip: TimelineClip,
    *,
    width: int,
    height: int,
    namespace: str,
    fps: float,
) -> list[str]:
    """Bordure et coins arrondis, sur l'image du clip (avant mise à l'échelle).

    L'image est forcée à ``width`` x ``height`` (taille calculée par le
    moteur ; un écart d'arrondi d'un pixel ne casse ainsi jamais le graphe).
    """

    if not clip.has_frame_style:
        return chain
    width, height = max(2, int(width)), max(2, int(height))
    radius, border = frame_style_sizes(clip, width, height)
    masks = list(getattr(clip, "masks", []) or [])
    if radius < 0.25 and border < 0.25 and not masks:
        return chain
    rate = f"{max(1.0, float(fps)):.6f}"
    chain.append(f"scale={width}:{height},format=rgba")
    if border >= 0.25:
        colour = clip.border_color.lstrip("#")
        ring = f"{namespace}_ring"
        outer = _sdf(width, height, radius, 0.0)
        inner = _sdf(width, height, radius, border)
        graph.append(
            f"color=c=0x{colour}:s={width}x{height}:r={rate},trim=end_frame=1,"
            "format=rgba,geq=r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':"
            f"a='255*(clip(0.5-{outer},0,1)-clip(0.5-{inner},0,1))',"
            f"loop=loop=-1:size=1[{ring}]"
        )
        body = f"{namespace}_body"
        graph.append(",".join(chain) + f"[{body}]")
        chain = [
            f"[{body}][{ring}]overlay=x=0:y=0:format=rgb:shortest=1:eof_action=endall",
            "format=rgba",
        ]
    if radius >= 0.25 or masks:
        mask = f"{namespace}_mask"
        parts = []
        if radius >= 0.25:
            parts.append(f"clip(0.5-{_sdf(width, height, radius, 0.0)},0,1)")
        if masks:
            parts.append(f"({masks_alpha(masks, width, height)})")
        graph.append(
            f"color=c=white:s={width}x{height}:r={rate},trim=end_frame=1,"
            f"format=gray,geq=lum='255*{'*'.join(parts)}',"
            f"loop=loop=-1:size=1[{mask}]"
        )
        keep, alpha, cut = (f"{namespace}_k", f"{namespace}_a", f"{namespace}_m")
        graph.append(",".join(chain) + f",split=2[{keep}][{namespace}_s]")
        graph.append(f"[{namespace}_s]alphaextract[{alpha}]")
        graph.append(
            f"[{alpha}][{mask}]blend=all_mode=multiply:shortest=1[{cut}]"
        )
        chain = [f"[{keep}][{cut}]alphamerge", "format=rgba"]
    return chain


# --- Fond vert et transparence (V0.10.9) ------------------------------------

def clip_keeps_alpha(clip: TimelineClip, media) -> bool:
    """Le clip a une transparence propre (fond vert, PNG ou vidéo alpha)."""

    return bool(
        clip.chroma_enabled
        or getattr(media, "has_alpha", False)
        # V0.12.0 : détourage avec fond transparent.
        or (getattr(clip, "subject_mode", "") == "transparent" and clip.subject_key
            and not clip.is_freeze_frame and not getattr(media, "is_image", False))
    )


def chroma_key_filters(clip: TimelineClip) -> list[str]:
    """Incrustation : la couleur clé devient transparente.

    ``chromakey`` mesure l'écart de teinte (plans U/V), pas de luminosité :
    un fond vert mal éclairé part en entier. Réglages mesurés sur une scène
    de test (``test_fond_vert_v0109``) : au-delà de ~0,2 la peau disparaît.
    """

    if not clip.chroma_enabled:
        return []
    colour = clip.chroma_color.lstrip("#")
    similarity = 0.01 + max(0.0, min(100.0, clip.chroma_tolerance)) / 100.0 * 0.24
    blend = max(0.0, min(100.0, clip.chroma_softness)) / 100.0 * 0.2
    filters = [
        "format=yuva444p",
        f"chromakey=color=0x{colour}:similarity={similarity:.4f}:blend={blend:.4f}",
    ]
    spill = max(0.0, min(100.0, clip.chroma_spill)) / 100.0
    if spill > 0.0:
        r, g, b = (int(colour[i:i + 2], 16) for i in (0, 2, 4))
        kind = "blue" if b > g else "green"
        filters += [
            "format=gbrap",
            f"despill=type={kind}:mix={0.25 + 0.5 * spill:.3f}:expand={0.5 * spill:.3f}",
        ]
    filters.append("format=rgba")
    return filters


# Effets qui déplacent l'image : appliqués aussi à la transparence.
_GEOMETRIC_EFFECTS = frozenset({"zoom_point", "tremblement", "flou_mouvement", "pixels"})


def apply_effects_keeping_alpha(
    graph: list[str], chain: list[str], clip: TimelineClip, media, *,
    apply_effects, namespace: str, out_width: int, out_height: int, **options,
) -> list[str]:
    """Pile d'effets d'un clip transparent.

    La plupart des effets travaillent en YUV et perdent la transparence. Elle
    est donc mise de côté, passée seulement dans les effets qui déplacent
    l'image (zoom, tremblement, traînée, pixels), puis remise.
    """

    from copy import copy

    from cuvio.engines.clip_effect_filters import active_effects

    effects = active_effects(clip)
    if not effects or not clip_keeps_alpha(clip, media):
        return apply_effects(graph, chain, clip, out_width=out_width, out_height=out_height,
                             namespace=namespace, media=media, **options)
    colour, alpha = f"{namespace}_rgb", f"{namespace}_alpha"
    graph.append(",".join(chain) + f",format=rgba,split=2[{colour}][{alpha}]")
    colour_chain = apply_effects(graph, [f"[{colour}]null"], clip, out_width=out_width,
                                 out_height=out_height, namespace=namespace, media=media,
                                 **options)
    shape = copy(clip)
    shape.effects = [e for e in clip.effects if e.kind in _GEOMETRIC_EFFECTS]
    alpha_chain = [f"[{alpha}]alphaextract,format=gbrp"]
    if active_effects(shape):
        alpha_chain = apply_effects(graph, alpha_chain, shape, out_width=out_width,
                                    out_height=out_height, namespace=f"{namespace}a",
                                    media=media, **options)
    if any(e.kind == "fond_flou" for e in effects):
        w, h = max(2, int(out_width) // 2 * 2), max(2, int(out_height) // 2 * 2)
        alpha_chain.append(f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black")
    done_colour, done_alpha = f"{namespace}_rgbd", f"{namespace}_alphad"
    graph.append(",".join(colour_chain) + f",format=rgba[{done_colour}]")
    graph.append(",".join(alpha_chain) + f",format=gray[{done_alpha}]")
    return [f"[{done_colour}][{done_alpha}]alphamerge", "format=rgba"]


def clip_frame_size(
    clip: TimelineClip, media, out_width: int, out_height: int
) -> tuple[int, int]:
    """Taille de l'image du clip à la fin de sa pile d'effets."""

    from cuvio.engines.clip_effect_filters import _fitted_size, active_effects

    if any(effect.kind == "fond_flou" for effect in active_effects(clip)):
        return max(2, int(out_width) // 2 * 2), max(2, int(out_height) // 2 * 2)
    return _fitted_size(clip, media, out_width, out_height)


def scaled_frame_size(width: int, height: int, scale: float) -> tuple[int, int]:
    """Taille après ``scale='max(2,trunc(iw*s/2)*2)'`` (même arrondi que le rendu)."""

    s = float(scale)
    if abs(s - 1.0) <= 0.000001:
        return int(width), int(height)
    return (max(2, int(width * s / 2) * 2), max(2, int(height * s / 2) * 2))


class TrackLayers:
    """Segments d'une piste, regroupés par mode de fusion."""

    def __init__(self, *, width: int, height: int, fps: str, prefix: str) -> None:
        self.width = int(width)
        self.height = int(height)
        self.fps = fps
        self.prefix = prefix
        self._lists: dict[str, list[str]] = {}
        self._cursors: dict[str, int] = {}
        self._spans: dict[str, list[tuple[int, int]]] = {}
        self._gaps = 0

    def _gap(self, filters: list[str], frames: int) -> str:
        label = f"{self.prefix}lg{self._gaps}"
        self._gaps += 1
        filters.append(
            f"color=c=black@0:s={self.width}x{self.height}:r={self.fps},"
            f"format=rgba,trim=end_frame={max(1, int(frames))},setsar=1[{label}]"
        )
        return label

    def add(
        self, filters: list[str], label: str, mode: str, start_frame: int, end_frame: int
    ) -> None:
        mode = blend_mode(mode).key
        items = self._lists.setdefault(mode, [])
        cursor = self._cursors.get(mode, 0)
        if start_frame > cursor:
            items.append(self._gap(filters, start_frame - cursor))
        items.append(label)
        self._cursors[mode] = max(cursor, int(end_frame))
        self._spans.setdefault(mode, []).append((int(start_frame), int(end_frame)))

    @property
    def empty(self) -> bool:
        return not self._lists

    def _enable(self, mode: str) -> str:
        from fractions import Fraction

        try:
            rate = float(Fraction(str(self.fps)))
        except (ValueError, ZeroDivisionError):
            return ""
        spans = self._spans.get(mode) or []
        if not spans or len(spans) > 40 or rate <= 0:
            return ""
        half = 0.5 / rate
        terms = "+".join(
            f"between(t,{start / rate - half:.6f},{end / rate - half:.6f})"
            for start, end in spans
        )
        return f":enable='{terms}'"

    def compose(self, filters: list[str], current: str, track: int,
                visibility_label: str | None = None) -> str:
        """Pose la piste sur ``current`` ; renvoie le nouveau label.

        ``visibility_label`` (V0.12.2, piste « personne » du lecteur) : sort
        aussi 255 - alpha de la piste (là où un titre derrière reste visible).
        """

        order = [mode.key for mode in BLEND_MODES if mode.key in self._lists]
        for mode_key in order:
            items = list(self._lists[mode_key])
            mode = blend_mode(mode_key)
            if mode.key != "normal":
                # Dernière image transparente : ``blend`` répète la dernière
                # image d'un flux terminé ; elle ne doit rien dessiner.
                items.append(self._gap(filters, 1))
            suffix = "" if mode.key == "normal" else f"_{mode.key}"
            layer = f"{self.prefix}trk{track}{suffix}"
            # Hors mode Normal : temps recalculés image par image. ``concat``
            # ne décale pas le segment suivant après un segment d'UNE image
            # (mesuré avec FFmpeg 8.1) : deux images au même instant, et la
            # dernière image du clip remplacée par la transparente.
            restamp = "" if mode.key == "normal" else f",setpts=N/({self.fps})/TB"
            filters.append(
                "".join(f"[{label}]" for label in items)
                + f"concat=n={len(items)}:v=1:a=0{restamp}[{layer}]"
            )
            result = f"{self.prefix}vtrk{track}{suffix}"
            if mode.key == "normal" and visibility_label:
                kept = f"{layer}_k"
                filters.append(f"[{layer}]split=2[{kept}][{layer}_a]")
                filters.append(f"[{layer}_a]alphaextract,negate[{visibility_label}]")
                layer = kept
                visibility_label = None
            if mode.key == "normal":
                filters.append(
                    f"[{current}][{layer}]overlay=x=0:y=0:eval=init:"
                    f"eof_action=pass:repeatlast=0:shortest=0[{result}]"
                )
            else:
                base_a, base_b = f"{result}_b0", f"{result}_b1"
                top = f"{result}_l"
                mixed = f"{result}_m"
                filters.append(f"[{current}]format=gbrap,split=2[{base_a}][{base_b}]")
                filters.append(f"[{layer}]format=gbrap[{top}]")
                planes = ":".join(f"c{index}_mode={mode.ffmpeg}" for index in range(3))
                enable = ""
                if mode.layer_on_top:
                    # Alpha de l'entrée du haut = alpha du clip.
                    pair = f"[{top}][{base_b}]"
                    alpha = "c3_mode=normal"
                else:
                    # Fond opaque en haut : 1 x alpha du clip.
                    pair = f"[{base_b}][{top}]"
                    alpha = "c3_mode=multiply"
                    # Hors des clips de ce mode, ``blend`` est coupé et rend
                    # le fond tel quel (entrée du haut) : aucun calcul.
                    enable = self._enable(mode.key)
                filters.append(
                    f"{pair}blend={planes}:{alpha}:shortest=0:repeatlast=1{enable}[{mixed}]"
                )
                filters.append(
                    f"[{base_a}][{mixed}]overlay=x=0:y=0:format=rgb:eof_action=pass:"
                    f"repeatlast=0:shortest=0,format=rgba[{result}]"
                )
            current = result
        return current


__all__ = [
    "TrackLayers",
    "apply_effects_keeping_alpha",
    "chroma_key_filters",
    "clip_keeps_alpha",
    "apply_clip_frame_style",
    "clip_frame_size",
    "frame_style_sizes",
    "masks_alpha",
    "scaled_frame_size",
]
