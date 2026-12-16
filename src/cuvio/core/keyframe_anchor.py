"""Images-clés attachées à l'image source (V0.9.1).

Les images-clés d'un clip restent stockées en temps du clip (0 = début du
clip dans la timeline) : c'est ce que lisent le lecteur, l'export et
l'interface. Jusqu'ici, rogner ou couper un clip *découpait* la courbe :

* les images-clés hors de la partie gardée étaient perdues (rallonger le clip
  ensuite donnait une animation plate) ;
* une image-clé était recréée au bord, ce qui « redémarrait » une transition
  douce : à chaque coupe, un zoom ralentissait puis repartait.

Désormais, avant chaque rognage, coupe ou changement de vitesse, la courbe
complète est reconstruite en temps de la source (µs dans le fichier) à partir
des images-clés du clip et de celles mises de côté (``keyframe_reserve``).
Après l'opération, le clip reçoit les images-clés de sa partie visible plus,
de chaque côté, l'image-clé voisine hors du clip, à son vrai temps (négatif
ou au-delà de la fin) : la courbe garde exactement sa forme au bord. Le reste
est remis de côté, si bien que rogner puis rallonger redonne l'animation
d'origine.
"""

from __future__ import annotations

from cuvio.core.keyframes import (
    ANIMATABLE_PROPERTY_LIMITS,
    PropertyKeyframe,
    normalized_property_keyframes,
)

SourceCurves = dict[str, list[PropertyKeyframe]]


def _to_source(clip, relative_us: int) -> int:
    if relative_us >= 0:
        return int(clip.source_in_us) + clip.timeline_to_source_offset_us(relative_us)
    return int(clip.source_in_us) - clip.timeline_to_source_offset_us(-relative_us)


def _to_relative(clip, source_us: int) -> int:
    offset = int(source_us) - int(clip.source_in_us)
    if offset >= 0:
        return clip.source_to_timeline_offset_us(offset)
    return -clip.source_to_timeline_offset_us(-offset)


def source_curves(clip) -> SourceCurves:
    """Courbes complètes du clip, en temps de la source."""

    if clip.is_freeze_frame:
        return {}
    start, end = int(clip.source_in_us), int(clip.source_out_us)
    reserve: SourceCurves = getattr(clip, "keyframe_reserve", {}) or {}
    result: SourceCurves = {}
    for name in set(clip.property_keyframes) | set(reserve):
        if name not in ANIMATABLE_PROPERTY_LIMITS:
            continue
        visible = [
            PropertyKeyframe(_to_source(clip, int(k.time_us)), float(k.value), k.interpolation)
            for k in clip.keyframes_for(name)
        ]
        low = min([start, *(k.time_us for k in visible)])
        high = max([end, *(k.time_us for k in visible)])
        # Le visible fait foi entre ses bornes (modifications de l'utilisateur) ;
        # la réserve complète au-delà.
        hidden = [
            PropertyKeyframe(int(k.time_us), float(k.value), k.interpolation)
            for k in reserve.get(name, [])
            if int(k.time_us) < low or int(k.time_us) > high
        ]
        by_time = {k.time_us: k for k in hidden}
        by_time.update({k.time_us: k for k in visible})
        curve = [by_time[t] for t in sorted(by_time)]
        if curve:
            result[name] = curve
    return result


def apply_source_curves(clip, curves: SourceCurves) -> None:
    """Donne au clip (déjà rogné / coupé / accéléré) les images-clés de sa
    partie visible et met le reste de côté."""

    if clip.is_freeze_frame:
        return
    duration = int(clip.duration_us)
    visible: SourceCurves = {}
    reserve: SourceCurves = {}
    for name, curve in curves.items():
        if not curve:
            continue
        ordered = sorted(curve, key=lambda k: k.time_us)
        relative = [
            PropertyKeyframe(_to_relative(clip, int(k.time_us)), float(k.value), k.interpolation)
            for k in ordered
        ]
        values = normalized_property_keyframes(name, relative, duration)
        if values:
            visible[name] = values
        if len(values) < len(ordered):
            reserve[name] = [
                PropertyKeyframe(int(k.time_us), float(k.value), k.interpolation)
                for k in ordered
            ]
    clip.property_keyframes = visible
    clip.keyframe_reserve = reserve


__all__ = ["SourceCurves", "apply_source_curves", "source_curves"]
