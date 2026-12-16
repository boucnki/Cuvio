from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping


# V0.9.2 : courbes d'accélération. Le mode porte sa force dans la même chaîne
# (« ease_in:80 ») : toutes les copies d'images-clés la conservent sans
# changement de format. Sans suffixe, la force vaut DEFAULT_EASE_STRENGTH.
INTERPOLATION_BASE_MODES = ("smooth", "linear", "hold", "ease_in", "ease_out", "ease_in_out")
EASE_MODES = ("ease_in", "ease_out", "ease_in_out")
DEFAULT_EASE_STRENGTH = 50


def parse_interpolation(mode: object) -> tuple[str, int]:
    """(mode de base, force 0–100) ; mode inconnu -> (\"\", 0)."""

    text = str(mode).strip().lower()
    base, _, strength = text.partition(":")
    if base not in INTERPOLATION_BASE_MODES:
        return "", 0
    if base not in EASE_MODES:
        return (base, 0) if not strength else ("", 0)
    if not strength:
        return base, DEFAULT_EASE_STRENGTH
    try:
        value = int(round(float(strength)))
    except ValueError:
        return "", 0
    return base, max(0, min(100, value))


def make_interpolation(base: str, strength: int = DEFAULT_EASE_STRENGTH) -> str:
    if base not in EASE_MODES:
        return base
    strength = max(0, min(100, int(round(strength))))
    return base if strength == DEFAULT_EASE_STRENGTH else f"{base}:{strength}"


def canonical_interpolation(mode: object) -> str:
    base, strength = parse_interpolation(mode)
    return make_interpolation(base, strength) if base else "smooth"


def ease_exponent(strength: int) -> float:
    """Force 0–100 -> exposant 1 (aucun effet) à 4 (très marqué)."""

    return 1.0 + 3.0 * max(0, min(100, int(strength))) / 100.0


class _InterpolationModes:
    """Ensemble des modes valides, suffixe de force compris (« ease_in:80 »)."""

    def __contains__(self, mode: object) -> bool:
        return bool(parse_interpolation(mode)[0])

    def __iter__(self):
        return iter(INTERPOLATION_BASE_MODES)

    def __len__(self) -> int:
        return len(INTERPOLATION_BASE_MODES)


INTERPOLATION_MODES = _InterpolationModes()

# Choix proposés dans l'interface (inspecteur des clips, panneau texte).
INTERPOLATION_CHOICES: tuple[tuple[str, str], ...] = (
    ("Douce (accélère puis ralentit)", "smooth"),
    ("Linéaire (vitesse constante)", "linear"),
    ("Fixe (saut au point suivant)", "hold"),
    ("Accélère — léger", "ease_in:25"),
    ("Accélère", "ease_in"),
    ("Accélère — fort", "ease_in:90"),
    ("Ralentit — léger", "ease_out:25"),
    ("Ralentit", "ease_out"),
    ("Ralentit — fort", "ease_out:90"),
    ("Lent – rapide – lent", "ease_in_out"),
    ("Lent – rapide – lent — fort", "ease_in_out:90"),
)


def interpolation_label(mode: str) -> str:
    mode = canonical_interpolation(mode)
    for label, value in INTERPOLATION_CHOICES:
        if value == mode:
            return label
    base, strength = parse_interpolation(mode)
    names = {"ease_in": "Accélère", "ease_out": "Ralentit", "ease_in_out": "Lent – rapide – lent"}
    return f"{names.get(base, base)} — force {strength}"


def select_interpolation(combo, mode: str) -> None:
    """Sélectionne ``mode`` dans une liste déroulante Qt (ajoute la force
    personnalisée si elle n'est pas proposée)."""

    mode = canonical_interpolation(mode)
    index = combo.findData(mode)
    if index < 0:
        combo.addItem(interpolation_label(mode), mode)
        index = combo.count() - 1
    combo.setCurrentIndex(index)

# Central registry for every property that can be animated. Future effects
# (crop, colour, text...) only have to register their numeric property here;
# the timeline, serialization and interpolation code remain unchanged.
class _AnimatableLimits(dict):
    """Propriétés animables. V0.10.0 : en plus de la liste fixe, toute
    intensité d'effet ``effect:<id>`` (0 à 100) est animable. L'itération ne
    parcourt que la liste fixe."""

    _EFFECT_PREFIX = "effect:"
    _EFFECT_LIMITS = (0.0, 100.0)

    def _is_effect(self, key: object) -> bool:
        return isinstance(key, str) and key.startswith(self._EFFECT_PREFIX) and len(key) > len(self._EFFECT_PREFIX)

    def __contains__(self, key: object) -> bool:
        return dict.__contains__(self, key) or self._is_effect(key)

    def __getitem__(self, key):
        if not dict.__contains__(self, key) and self._is_effect(key):
            return self._EFFECT_LIMITS
        return dict.__getitem__(self, key)

    def get(self, key, default=None):
        if not dict.__contains__(self, key) and self._is_effect(key):
            return self._EFFECT_LIMITS
        return dict.get(self, key, default)


ANIMATABLE_PROPERTY_LIMITS: dict[str, tuple[float, float]] = _AnimatableLimits({
    "position_x": (-10_000.0, 10_000.0),
    "position_y": (-10_000.0, 10_000.0),
    "scale_percent": (1.0, 400.0),
    "rotation_degrees": (-180.0, 180.0),
    "opacity_percent": (0.0, 100.0),
    "volume_db": (-60.0, 6.0),
    "exposure_ev": (-3.0, 3.0),
    "contrast_percent": (-100.0, 100.0),
    "highlights_percent": (-100.0, 100.0),
    "shadows_percent": (-100.0, 100.0),
    "whites_percent": (-100.0, 100.0),
    "blacks_percent": (-100.0, 100.0),
    "saturation_percent": (0.0, 200.0),
    "vibrance_percent": (-100.0, 100.0),
    "temperature_percent": (-100.0, 100.0),
    "tint_percent": (-100.0, 100.0),
    "fade_percent": (0.0, 100.0),
})


@dataclass(slots=True)
class PropertyKeyframe:
    """One value of one independently animated clip property."""

    time_us: int
    value: float
    interpolation: str = "smooth"

    def normalized(
        self,
        property_name: str,
        duration_us: int | None = None,
        *,
        limits: Mapping[str, tuple[float, float]] | None = None,
        keep_time: bool = False,
    ) -> PropertyKeyframe:
        active_limits = limits or ANIMATABLE_PROPERTY_LIMITS
        if property_name not in active_limits:
            raise ValueError(f"Unsupported animated property: {property_name}")
        maximum = max(0, int(duration_us)) if duration_us is not None else None
        if keep_time:
            # V0.9.1 : image-clé voisine hors du clip (avant 0 ou après la fin).
            time_us = int(self.time_us)
        else:
            time_us = max(0, int(self.time_us))
            if maximum is not None:
                time_us = min(time_us, maximum)
        low, high = active_limits[property_name]
        mode = canonical_interpolation(self.interpolation)
        return PropertyKeyframe(
            time_us=time_us,
            value=max(low, min(high, float(self.value))),
            interpolation=mode,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "time_us": int(self.time_us),
            "value": float(self.value),
            "interpolation": self.interpolation,
        }

    @classmethod
    def from_dict(
        cls,
        data: dict[str, Any],
        property_name: str,
        *,
        limits: Mapping[str, tuple[float, float]] | None = None,
    ) -> PropertyKeyframe:
        return cls(
            time_us=int(data.get("time_us", 0)),
            value=float(data.get("value", 0.0)),
            interpolation=str(data.get("interpolation", "smooth")),
        ).normalized(property_name, limits=limits, keep_time=True)


def normalized_property_keyframes(
    property_name: str,
    keyframes: Iterable[PropertyKeyframe],
    duration_us: int,
    *,
    limits: Mapping[str, tuple[float, float]] | None = None,
) -> list[PropertyKeyframe]:
    """Clamp, sort and deduplicate one property's animation curve.

    V0.9.1 : l'image-clé la plus proche *avant* le début du clip et la plus
    proche *après* sa fin sont gardées à leur vrai temps (négatif ou au-delà
    de la durée). Après un rognage ou une coupe, la courbe garde ainsi
    exactement sa forme au bord du clip (une transition douce n'est plus
    « redémarrée » à la coupe). Les autres images-clés hors du clip sont
    écartées ici ; ``keyframe_reserve`` les conserve.
    """

    by_time: dict[int, PropertyKeyframe] = {}
    for keyframe in keyframes:
        normalized = keyframe.normalized(
            property_name,
            duration_us,
            limits=limits,
            keep_time=True,
        )
        by_time[normalized.time_us] = normalized
    return keep_edge_neighbours(
        [by_time[time_us] for time_us in sorted(by_time)], duration_us
    )


def keep_edge_neighbours(ordered: list, duration_us: int) -> list:
    """Images-clés dans [0, durée] + la plus proche de chaque côté au-dehors."""

    maximum = max(0, int(duration_us))
    before = [item for item in ordered if item.time_us < 0]
    inside = [item for item in ordered if 0 <= item.time_us <= maximum]
    after = [item for item in ordered if item.time_us > maximum]
    result = list(inside)
    if before:
        result.insert(0, before[-1])
    if after:
        result.append(after[0])
    return result


def property_value_at(
    keyframes: Iterable[PropertyKeyframe],
    time_us: int,
    *,
    fallback: float,
) -> float:
    ordered = sorted(keyframes, key=lambda item: item.time_us)
    if not ordered:
        return float(fallback)
    time_us = int(time_us)
    if time_us <= ordered[0].time_us:
        return ordered[0].value
    if time_us >= ordered[-1].time_us:
        return ordered[-1].value
    for left, right in zip(ordered, ordered[1:]):
        if time_us >= right.time_us and right is not ordered[-1]:
            continue
        span = max(1, right.time_us - left.time_us)
        ratio = max(0.0, min(1.0, (time_us - left.time_us) / span))
        factor = interpolation_factor(left.interpolation, ratio)
        return left.value + (right.value - left.value) * factor
    return ordered[-1].value


def slice_property_keyframes(
    property_name: str,
    keyframes: Iterable[PropertyKeyframe],
    start_us: int,
    end_us: int,
    *,
    fallback: float,
    limits: Mapping[str, tuple[float, float]] | None = None,
) -> list[PropertyKeyframe]:
    """Preserve one continuous property curve after trimming or splitting."""

    ordered = sorted(keyframes, key=lambda item: item.time_us)
    if not ordered or int(end_us) <= int(start_us):
        return []
    start_us = int(start_us)
    end_us = int(end_us)
    duration_us = end_us - start_us
    result = [
        PropertyKeyframe(
            0,
            property_value_at(ordered, start_us, fallback=fallback),
            _property_outgoing_mode_at(ordered, start_us),
        )
    ]
    result.extend(
        PropertyKeyframe(
            item.time_us - start_us,
            item.value,
            item.interpolation,
        )
        for item in ordered
        if start_us < item.time_us < end_us
    )
    result.append(
        PropertyKeyframe(
            duration_us,
            property_value_at(ordered, end_us, fallback=fallback),
            _property_outgoing_mode_at(ordered, end_us),
        )
    )
    normalized = normalized_property_keyframes(
        property_name,
        result,
        duration_us,
        limits=limits,
    )
    if normalized and all(
        abs(item.value - normalized[0].value) < 0.000001
        for item in normalized[1:]
    ):
        return [PropertyKeyframe(0, normalized[0].value, normalized[0].interpolation)]
    return normalized


def _property_outgoing_mode_at(
    keyframes: list[PropertyKeyframe],
    time_us: int,
) -> str:
    mode = keyframes[0].interpolation
    for keyframe in keyframes:
        if keyframe.time_us > time_us:
            break
        mode = keyframe.interpolation
    return canonical_interpolation(mode)


@dataclass(slots=True)
class TransformKeyframe:
    """A clip-relative transform keyframe.

    ``interpolation`` describes the outgoing segment leading to the next
    keyframe. Times are relative to the beginning of the edited clip, not to
    the source media, so moving a clip never changes its animation.
    """

    time_us: int
    position_x: float = 0.0
    position_y: float = 0.0
    scale_percent: float = 100.0
    interpolation: str = "smooth"

    def normalized(
        self, duration_us: int | None = None, *, keep_time: bool = False
    ) -> TransformKeyframe:
        maximum = max(0, int(duration_us)) if duration_us is not None else None
        if keep_time:
            time_us = int(self.time_us)
        else:
            time_us = max(0, int(self.time_us))
            if maximum is not None:
                time_us = min(time_us, maximum)
        interpolation = canonical_interpolation(self.interpolation)
        return TransformKeyframe(
            time_us=time_us,
            position_x=max(-10_000.0, min(10_000.0, float(self.position_x))),
            position_y=max(-10_000.0, min(10_000.0, float(self.position_y))),
            scale_percent=max(1.0, min(400.0, float(self.scale_percent))),
            interpolation=interpolation,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "time_us": int(self.time_us),
            "position_x": float(self.position_x),
            "position_y": float(self.position_y),
            "scale_percent": float(self.scale_percent),
            "interpolation": self.interpolation,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TransformKeyframe:
        return cls(
            time_us=int(data.get("time_us", 0)),
            position_x=float(data.get("position_x", 0.0)),
            position_y=float(data.get("position_y", 0.0)),
            scale_percent=float(data.get("scale_percent", 100.0)),
            interpolation=str(data.get("interpolation", "smooth")),
        ).normalized(keep_time=True)


def normalized_keyframes(
    keyframes: Iterable[TransformKeyframe],
    duration_us: int,
) -> list[TransformKeyframe]:
    """Clamp, sort and deduplicate keyframes, keeping the last at each time."""

    by_time: dict[int, TransformKeyframe] = {}
    for keyframe in keyframes:
        normalized = keyframe.normalized(duration_us, keep_time=True)
        by_time[normalized.time_us] = normalized
    return keep_edge_neighbours(
        [by_time[time_us] for time_us in sorted(by_time)], duration_us
    )


def transform_values_at(
    keyframes: Iterable[TransformKeyframe],
    time_us: int,
    *,
    fallback: tuple[float, float, float] = (0.0, 0.0, 100.0),
) -> tuple[float, float, float]:
    ordered = sorted(keyframes, key=lambda item: item.time_us)
    if not ordered:
        return fallback
    time_us = int(time_us)
    if time_us <= ordered[0].time_us:
        first = ordered[0]
        return first.position_x, first.position_y, first.scale_percent
    if time_us >= ordered[-1].time_us:
        last = ordered[-1]
        return last.position_x, last.position_y, last.scale_percent
    for left, right in zip(ordered, ordered[1:]):
        if time_us >= right.time_us and right is not ordered[-1]:
            continue
        span = max(1, right.time_us - left.time_us)
        ratio = max(0.0, min(1.0, (time_us - left.time_us) / span))
        factor = interpolation_factor(left.interpolation, ratio)
        return (
            left.position_x + (right.position_x - left.position_x) * factor,
            left.position_y + (right.position_y - left.position_y) * factor,
            left.scale_percent
            + (right.scale_percent - left.scale_percent) * factor,
        )
    last = ordered[-1]
    return last.position_x, last.position_y, last.scale_percent


def interpolation_factor(mode: str, ratio: float) -> float:
    ratio = max(0.0, min(1.0, float(ratio)))
    base, strength = parse_interpolation(mode)
    if base == "hold":
        return 0.0
    if base == "linear":
        return ratio
    if base in EASE_MODES:
        power = ease_exponent(strength)
        if base == "ease_in":  # départ lent : accélère
            return ratio ** power
        if base == "ease_out":  # arrivée lente : ralentit
            return 1.0 - (1.0 - ratio) ** power
        if ratio < 0.5:  # lent – rapide – lent
            return 0.5 * (2.0 * ratio) ** power
        return 1.0 - 0.5 * (2.0 - 2.0 * ratio) ** power
    return ratio * ratio * (3.0 - 2.0 * ratio)


def slice_transform_keyframes(
    keyframes: Iterable[TransformKeyframe],
    start_us: int,
    end_us: int,
) -> list[TransformKeyframe]:
    """Return the continuous keyframe animation for one retained clip range."""

    ordered = sorted(keyframes, key=lambda item: item.time_us)
    if not ordered or int(end_us) <= int(start_us):
        return []
    start_us = int(start_us)
    end_us = int(end_us)
    duration_us = end_us - start_us
    fallback = (
        ordered[0].position_x,
        ordered[0].position_y,
        ordered[0].scale_percent,
    )
    start_values = transform_values_at(ordered, start_us, fallback=fallback)
    result = [
        TransformKeyframe(
            time_us=0,
            position_x=start_values[0],
            position_y=start_values[1],
            scale_percent=start_values[2],
            interpolation=_outgoing_mode_at(ordered, start_us),
        )
    ]
    for keyframe in ordered:
        if start_us < keyframe.time_us < end_us:
            result.append(
                TransformKeyframe(
                    time_us=keyframe.time_us - start_us,
                    position_x=keyframe.position_x,
                    position_y=keyframe.position_y,
                    scale_percent=keyframe.scale_percent,
                    interpolation=keyframe.interpolation,
                )
            )
    end_values = transform_values_at(ordered, end_us, fallback=fallback)
    result.append(
        TransformKeyframe(
            time_us=duration_us,
            position_x=end_values[0],
            position_y=end_values[1],
            scale_percent=end_values[2],
            interpolation=_outgoing_mode_at(ordered, end_us),
        )
    )
    normalized = normalized_keyframes(result, duration_us)
    # Cutting a tiny tail out of an animated clip used to produce two
    # identical diamonds a few frames apart. One constant keyframe preserves
    # the exact framing while avoiding a useless animated filter segment.
    if normalized and all(
        abs(item.position_x - normalized[0].position_x) < 0.01
        and abs(item.position_y - normalized[0].position_y) < 0.01
        and abs(item.scale_percent - normalized[0].scale_percent) < 0.005
        for item in normalized[1:]
    ):
        first = normalized[0]
        return [
            TransformKeyframe(
                time_us=0,
                position_x=first.position_x,
                position_y=first.position_y,
                scale_percent=first.scale_percent,
                interpolation=first.interpolation,
            )
        ]
    return normalized


def _outgoing_mode_at(
    keyframes: list[TransformKeyframe], time_us: int
) -> str:
    mode = keyframes[0].interpolation
    for keyframe in keyframes:
        if keyframe.time_us > time_us:
            break
        mode = keyframe.interpolation
    return canonical_interpolation(mode)
