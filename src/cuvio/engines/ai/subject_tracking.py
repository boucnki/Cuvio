"""Suivi de sujet (V0.8.3) : maths pures.

Un « suivi » est la trajectoire d'un rectangle dans les images d'un média
(coordonnées normalisées 0..1 de l'image source).  On la convertit en
position dans la fenêtre du projet (pixels depuis le centre), puis en
keyframes de position pour le texte ou l'image qui doit suivre le sujet.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from cuvio.core.transform_geometry import cropped_media_size, fitted_size

# Amplitude minimale de l'erreur gardée quand on réduit les keyframes (pixels du projet).
THIN_TOLERANCE_PX = 0.6
MAX_KEYFRAMES = 240            # V0.8.3.2 : expressions FFmpeg équilibrées, coût négligeable
KEYFRAME_STEP_US = 1_000_000 // 24
# Le suiveur d'images (hors visage) retarde d'environ une image sur un mouvement rapide
# (mesuré sur une main : 0,5 à 1 image) ; on le compense.
TRACKER_LEAD_US = 0


@dataclass(frozen=True, slots=True)
class SubjectSample:
    time_us: int      # temps dans le média source
    x: float          # rectangle normalisé (coin haut-gauche)
    y: float
    w: float
    h: float

    @property
    def cx(self) -> float:
        return self.x + self.w / 2.0

    @property
    def cy(self) -> float:
        return self.y + self.h / 2.0


@dataclass(frozen=True, slots=True)
class SubjectTrack:
    key: str
    ref_time_us: int
    samples: tuple[SubjectSample, ...]
    lost_before: bool = False   # le sujet était déjà perdu avant le début suivi
    lost_after: bool = False    # le sujet est perdu après la fin suivie
    reason: str = ""
    # V0.8.3.1 : sujet = personne (rectangle ancré sur son visage) ; ``focus_y``
    # est la hauteur du visage dans le rectangle (0 = haut, 1 = bas).
    person: bool = False
    focus_y: float = 0.5
    focus_x: float = 0.5

    @property
    def start_us(self) -> int:
        return self.samples[0].time_us

    @property
    def end_us(self) -> int:
        return self.samples[-1].time_us

    def point_at(self, time_us: float) -> tuple[float, float]:
        """Point suivi (coordonnées de l'image source) : le visage d'une personne,
        sinon le centre du rectangle. L'élément qui suit reste ainsi collé à la tête,
        pas au centre du corps. Le suiveur d'images est avancé d'une fraction
        d'image pour compenser son retard."""

        t = time_us if self.person else time_us + TRACKER_LEAD_US
        box = self.box_at(t)
        if self.person:
            return box.x + box.w * self.focus_x, box.y + box.h * self.focus_y
        return box.x + box.w / 2.0, box.y + box.h / 2.0

    def box_at(self, time_us: float) -> SubjectSample:
        """Rectangle interpolé ; hors de la zone suivie, on garde le plus proche."""

        samples = self.samples
        if time_us <= samples[0].time_us:
            return samples[0]
        if time_us >= samples[-1].time_us:
            return samples[-1]
        low, high = 0, len(samples) - 1
        while high - low > 1:
            mid = (low + high) // 2
            if samples[mid].time_us <= time_us:
                low = mid
            else:
                high = mid
        a, b = samples[low], samples[high]
        span = max(1, b.time_us - a.time_us)
        f = (time_us - a.time_us) / span
        return SubjectSample(
            int(time_us),
            a.x + (b.x - a.x) * f, a.y + (b.y - a.y) * f,
            a.w + (b.w - a.w) * f, a.h + (b.h - a.h) * f,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key, "ref_time_us": self.ref_time_us,
            "lost_before": self.lost_before, "lost_after": self.lost_after,
            "reason": self.reason, "person": self.person, "focus_y": round(self.focus_y, 4),
            "focus_x": round(self.focus_x, 4),
            "samples": [[s.time_us, round(s.x, 5), round(s.y, 5), round(s.w, 5), round(s.h, 5)]
                        for s in self.samples],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SubjectTrack":
        samples = tuple(SubjectSample(int(a), float(b), float(c), float(d), float(e))
                        for a, b, c, d, e in data["samples"])
        if not samples:
            raise ValueError("empty track")
        return cls(str(data["key"]), int(data["ref_time_us"]), samples,
                   bool(data.get("lost_before", False)), bool(data.get("lost_after", False)),
                   str(data.get("reason", "")), bool(data.get("person", False)),
                   min(1.0, max(0.0, float(data.get("focus_y", 0.5)))),
                   min(1.0, max(0.0, float(data.get("focus_x", 0.5)))))


def smooth_samples(samples: list[SubjectSample], sigma: float = 1.3) -> list[SubjectSample]:
    """Lissage léger (le suiveur tremble d'un pixel) ; les extrémités restent fixes."""

    count = len(samples)
    if count < 3 or sigma < 0.3:
        return list(samples)
    radius = max(1, int(sigma * 3))
    kernel = [math.exp(-0.5 * (i / sigma) ** 2) for i in range(-radius, radius + 1)]
    out: list[SubjectSample] = []
    for index, sample in enumerate(samples):
        sums = [0.0, 0.0, 0.0, 0.0]
        weight = 0.0
        for offset, k in zip(range(-radius, radius + 1), kernel):
            other = samples[min(count - 1, max(0, index + offset))]
            sums[0] += other.x * k
            sums[1] += other.y * k
            sums[2] += other.w * k
            sums[3] += other.h * k
            weight += k
        out.append(SubjectSample(sample.time_us, *(v / weight for v in sums)))
    return out


# ------------------------------------------------------- ancrage visage
FACE_MAX_GAP_US = 600_000     # trou maximal comblé entre deux visages détectés
FACE_EDGE_US = 150_000        # tolérance avant le premier / après le dernier visage
FACE_DECAY_US = 1_000_000     # la correction visage s'efface en 1 s dans les trous
FACE_SEARCH_US = 2_000_000    # recherche du visage de référence autour de l'image dessinée


def _face_at(faces: list[tuple[int, float, float, float, float]], time_us: float):
    """Visage (cx, cy, w, h) interpolé à ``time_us`` ou None (trou trop long)."""

    if not faces:
        return None
    low, high = 0, len(faces)
    while low < high:
        mid = (low + high) // 2
        if faces[mid][0] < time_us:
            low = mid + 1
        else:
            high = mid
    if low < len(faces) and faces[low][0] == time_us:
        return faces[low][1:]
    if low == 0 or low == len(faces):
        edge = faces[0] if low == 0 else faces[-1]
        return edge[1:] if abs(edge[0] - time_us) <= FACE_EDGE_US else None
    a, b = faces[low - 1], faces[low]
    if b[0] - a[0] > FACE_MAX_GAP_US:
        return None
    f = (time_us - a[0]) / max(1, b[0] - a[0])
    return tuple(a[k] + (b[k] - a[k]) * f for k in range(1, 5))


def anchor_on_faces(
    samples: list[SubjectSample], faces: list[tuple[int, float, float, float, float]],
    ref_time_us: int, ref_rect: tuple[float, float, float, float],
) -> tuple[list[SubjectSample], float, float] | None:
    """Ancre le rectangle suivi sur le visage de la personne.

    Le suiveur d'images (ViT) se trompe parfois de personne ; le visage, lui,
    est reconnu. Le rectangle garde son décalage et sa taille *en largeurs de
    visage* (la personne s'approche : il grandit). Dans les trous (tête
    tournée), on reprend le suiveur, corrigé du dernier écart connu.
    Renvoie (échantillons, position x puis y du visage dans le rectangle) ou None.
    """

    if not samples or not faces:
        return None
    faces = sorted(faces)
    by_time = {s.time_us: s for s in samples}
    times = sorted(by_time)
    # Référence : le visage le plus proche de l'image dessinée.
    ref_face, ref_box = None, None
    candidates = sorted(times, key=lambda t: abs(t - ref_time_us))
    for t in candidates:
        if abs(t - ref_time_us) > FACE_SEARCH_US:
            break
        face = _face_at(faces, t)
        if face is not None:
            ref_face = face
            if abs(t - ref_time_us) < 1:
                x, y, w, h = ref_rect
            else:
                box = by_time[t]
                x, y, w, h = box.x, box.y, box.w, box.h
            ref_box = (x + w / 2.0, y + h / 2.0, w, h)
            break
    if ref_face is None or ref_box is None:
        return None
    fcx, fcy, fw, _fh = ref_face
    fw = max(1e-4, fw)
    dx, dy = (ref_box[0] - fcx) / fw, (ref_box[1] - fcy) / fw
    sw, sh = ref_box[2] / fw, ref_box[3] / fw
    focus_y = min(1.0, max(0.0, 0.5 + (fcy - ref_box[1]) / max(1e-4, ref_box[3])))
    focus_x = min(1.0, max(0.0, 0.5 + (fcx - ref_box[0]) / max(1e-4, ref_box[2])))
    raw = {t: _face_at(faces, t) for t in times}
    known = [t for t in times if raw[t] is not None]
    if not known:
        return None
    # Largeur du visage lissée (médiane glissante) : la détection tremble.
    widths: dict[int, float] = {}
    for i, t in enumerate(known):
        window = sorted(raw[k][2] for k in known[max(0, i - 5): i + 6])
        widths[t] = window[len(window) // 2]
    anchored: dict[int, tuple[float, float, float, float]] = {}
    for t in known:
        cx, cy, _w, _h = raw[t]
        w = widths[t]
        bw, bh = sw * w, sh * w
        anchored[t] = (cx + dx * w - bw / 2.0, cy + dy * w - bh / 2.0, bw, bh)
    out: list[SubjectSample] = []
    for t in times:
        if t in anchored:
            out.append(SubjectSample(t, *anchored[t]))
            continue
        # Trou : suiveur + écart au visage le plus proche, qui s'efface.
        index = _bisect(known, t)
        best = None
        for k in (index - 1, index):
            if 0 <= k < len(known):
                distance = abs(known[k] - t)
                if best is None or distance < best[0]:
                    best = (distance, known[k])
        distance, near = best
        weight = max(0.0, 1.0 - distance / FACE_DECAY_US)
        v, a = by_time[t], by_time[near]
        corr = [anchored[near][i] - (a.x, a.y, a.w, a.h)[i] for i in range(4)]
        out.append(SubjectSample(t, v.x + corr[0] * weight, v.y + corr[1] * weight,
                                 max(1e-4, v.w + corr[2] * weight),
                                 max(1e-4, v.h + corr[3] * weight)))
    return out, focus_x, focus_y


def _bisect(values: list[int], value: float) -> int:
    low, high = 0, len(values)
    while low < high:
        mid = (low + high) // 2
        if values[mid] < value:
            low = mid + 1
        else:
            high = mid
    return low


# --------------------------------------------------------------- géométrie
def source_to_canvas(
    clip, media, project_width: int, project_height: int, timeline_time_us: float,
    fx: float, fy: float,
) -> tuple[float, float]:
    """Point (fx, fy) de l'image source -> pixels du projet depuis le centre."""

    cl, cr = clip.crop_left_percent / 100.0, clip.crop_right_percent / 100.0
    ct, cb = clip.crop_top_percent / 100.0, clip.crop_bottom_percent / 100.0
    u = (fx - cl) / max(0.01, 1.0 - cl - cr) - 0.5
    v = (fy - ct) / max(0.01, 1.0 - ct - cb) - 0.5
    crop_w, crop_h = cropped_media_size(
        media.width, media.height, clip.crop_left_percent, clip.crop_right_percent,
        clip.crop_top_percent, clip.crop_bottom_percent,
    )
    t = int(timeline_time_us)
    scale = clip.property_value_at("scale_percent", t)
    shown_w, shown_h = fitted_size(crop_w, crop_h, project_width, project_height, scale)
    x, y = u * shown_w, v * shown_h
    angle = math.radians(clip.property_value_at("rotation_degrees", t))
    if angle:
        x, y = (x * math.cos(angle) - y * math.sin(angle),
                x * math.sin(angle) + y * math.cos(angle))
    return (x + clip.property_value_at("position_x", t),
            y + clip.property_value_at("position_y", t))


def canvas_to_source(
    clip, media, project_width: int, project_height: int, timeline_time_us: float,
    px: float, py: float,
) -> tuple[float, float]:
    """Inverse de ``source_to_canvas`` (pour convertir le rectangle dessiné)."""

    t = int(timeline_time_us)
    x = px - clip.property_value_at("position_x", t)
    y = py - clip.property_value_at("position_y", t)
    angle = math.radians(clip.property_value_at("rotation_degrees", t))
    if angle:
        x, y = (x * math.cos(-angle) - y * math.sin(-angle),
                x * math.sin(-angle) + y * math.cos(-angle))
    crop_w, crop_h = cropped_media_size(
        media.width, media.height, clip.crop_left_percent, clip.crop_right_percent,
        clip.crop_top_percent, clip.crop_bottom_percent,
    )
    scale = clip.property_value_at("scale_percent", t)
    shown_w, shown_h = fitted_size(crop_w, crop_h, project_width, project_height, scale)
    u, v = x / max(1.0, shown_w) + 0.5, y / max(1.0, shown_h) + 0.5
    cl, cr = clip.crop_left_percent / 100.0, clip.crop_right_percent / 100.0
    ct, cb = clip.crop_top_percent / 100.0, clip.crop_bottom_percent / 100.0
    return cl + u * (1.0 - cl - cr), ct + v * (1.0 - ct - cb)


def source_time(clip, timeline_time_us: float) -> float:
    elapsed = min(max(0.0, timeline_time_us - clip.timeline_start_us), float(clip.duration_us))
    return clip.source_in_us + elapsed * (clip.speed_percent / 100.0)


def timeline_time(clip, source_time_us: float) -> float:
    speed = max(0.01, clip.speed_percent / 100.0)
    return clip.timeline_start_us + (source_time_us - clip.source_in_us) / speed


# -------------------------------------------------------------- keyframes
def thin_points(points: list[tuple[int, float, float]], tolerance: float = THIN_TOLERANCE_PX,
                limit: int = MAX_KEYFRAMES) -> list[tuple[int, float, float]]:
    """Douglas-Peucker sur (temps, x, y) avec interpolation linéaire dans le temps."""

    if len(points) <= 2:
        return list(points)

    def reduce(tol: float) -> list[tuple[int, float, float]]:
        keep = {0, len(points) - 1}
        stack = [(0, len(points) - 1)]
        while stack:
            a, b = stack.pop()
            ta, xa, ya = points[a]
            tb, xb, yb = points[b]
            span = max(1, tb - ta)
            worst, index = -1.0, -1
            for i in range(a + 1, b):
                t, x, y = points[i]
                f = (t - ta) / span
                err = math.hypot(x - (xa + (xb - xa) * f), y - (ya + (yb - ya) * f))
                if err > worst:
                    worst, index = err, i
            if worst > tol and index > 0:
                keep.add(index)
                stack.append((a, index))
                stack.append((index, b))
        return [points[i] for i in sorted(keep)]

    result = reduce(tolerance)
    while len(result) > limit:
        tolerance *= 1.5
        result = reduce(tolerance)
    return result


def subject_canvas_point(track: SubjectTrack, clip, media, project_width: int,
                         project_height: int, timeline_time_us: float) -> tuple[float, float]:
    """Position du point suivi dans la fenêtre du projet (pixels depuis le centre)."""

    fx, fy = track.point_at(source_time(clip, timeline_time_us))
    return source_to_canvas(clip, media, project_width, project_height, timeline_time_us, fx, fy)


def follow_offset(
    track: SubjectTrack, tracked_clip, media, project_width: int, project_height: int,
    reference_time_us: int, target_position: tuple[float, float],
) -> tuple[float, float]:
    """Décalage (pixels du projet) entre l'élément et le sujet à ``reference_time_us``."""

    ref_x, ref_y = subject_canvas_point(track, tracked_clip, media, project_width,
                                        project_height, reference_time_us)
    return target_position[0] - ref_x, target_position[1] - ref_y


def follow_points(
    track: SubjectTrack, tracked_clip, media, project_width: int, project_height: int,
    reference_time_us: int, target_position: tuple[float, float] | None,
    target_start_us: int, target_duration_us: int,
    offset: tuple[float, float] | None = None,
) -> list[tuple[int, float, float]]:
    """Positions (temps relatif à l'élément, x, y) pour que l'élément suive le sujet.

    Le décalage actuel entre l'élément et le sujet (à ``reference_time_us``)
    est conservé : l'utilisateur place le texte à côté du sujet, puis valide.
    ``offset`` permet de rejouer un suivi déjà posé (après un recadrage).
    """

    if offset is None:
        offset = follow_offset(track, tracked_clip, media, project_width, project_height,
                               reference_time_us, target_position)
    offset_x, offset_y = offset
    points: list[tuple[int, float, float]] = []
    step = KEYFRAME_STEP_US
    time_rel = 0
    while True:
        timeline_t = target_start_us + time_rel
        x, y = subject_canvas_point(track, tracked_clip, media, project_width,
                                    project_height, timeline_t)
        points.append((time_rel, x + offset_x, y + offset_y))
        if time_rel >= target_duration_us:
            break
        time_rel = min(target_duration_us, time_rel + step)
    return thin_points(points)


# --------------------------------------------------------- cadrage (zoom)
FRAME_SMOOTH_SECONDS = 0.2    # lissage « caméra » du cadrage (mesuré : suit sans trembler)
FRAME_DEAD_ZONE = 0.01        # zone morte (fraction de la largeur affichée)
PERSON_FOCUS_HEIGHT = 0.38    # le visage se place à 38 % de la hauteur du cadre
ZOOM_CHOICES = (1.0, 1.25, 1.5, 2.0)
MAX_SCALE_PERCENT = 400.0


def _gaussian(values: list[float], sigma: float) -> list[float]:
    if len(values) < 3 or sigma < 0.3:
        return list(values)
    radius = max(1, int(sigma * 3))
    kernel = [math.exp(-0.5 * (i / sigma) ** 2) for i in range(-radius, radius + 1)]
    out = []
    for index in range(len(values)):
        total = weight = 0.0
        for offset, k in zip(range(-radius, radius + 1), kernel):
            j = min(len(values) - 1, max(0, index + offset))
            total += values[j] * k
            weight += k
        out.append(total / weight)
    return out


def cover_scale_percent(clip, media, project_width: int, project_height: int) -> float:
    """Échelle (en %) où le clip remplit tout le cadre du projet."""

    crop_w, crop_h = cropped_media_size(
        media.width, media.height, clip.crop_left_percent, clip.crop_right_percent,
        clip.crop_top_percent, clip.crop_bottom_percent,
    )
    shown_w, shown_h = fitted_size(crop_w, crop_h, project_width, project_height, 100.0)
    return 100.0 * max(project_width / max(1.0, shown_w), project_height / max(1.0, shown_h))


def frame_on_subject(
    track: SubjectTrack, clip, media, project_width: int, project_height: int,
    zoom: float = 1.5,
) -> tuple[float, list[tuple[int, float, float]]]:
    """Cadre le clip sur le sujet : (échelle %, [(temps relatif, x, y)]).

    L'image est agrandie (``zoom`` × « remplir le cadre ») puis déplacée pour
    garder le sujet au centre — sans jamais montrer de bord noir. Pour une
    personne, son visage est placé un peu au-dessus du centre (règle des
    tiers) pour ne pas couper la tête.
    """

    cover = cover_scale_percent(clip, media, project_width, project_height)
    scale = min(MAX_SCALE_PERCENT, cover * max(1.0, float(zoom)))
    crop_w, crop_h = cropped_media_size(
        media.width, media.height, clip.crop_left_percent, clip.crop_right_percent,
        clip.crop_top_percent, clip.crop_bottom_percent,
    )
    shown_w, shown_h = fitted_size(crop_w, crop_h, project_width, project_height, scale)
    limit_x = max(0.0, (shown_w - project_width) / 2.0)
    limit_y = max(0.0, (shown_h - project_height) / 2.0)
    cl, cr = clip.crop_left_percent / 100.0, clip.crop_right_percent / 100.0
    ct, cb = clip.crop_top_percent / 100.0, clip.crop_bottom_percent / 100.0
    target_y = (PERSON_FOCUS_HEIGHT - 0.5) * project_height if track.person else 0.0
    times: list[int] = []
    xs: list[float] = []
    ys: list[float] = []
    step = KEYFRAME_STEP_US
    duration = int(clip.duration_us)
    time_rel = 0
    while True:
        fx, fy = track.point_at(source_time(clip, clip.timeline_start_us + time_rel))
        u = (fx - cl) / max(0.01, 1.0 - cl - cr) - 0.5
        v = (fy - ct) / max(0.01, 1.0 - ct - cb) - 0.5
        times.append(time_rel)
        xs.append(-u * shown_w)
        ys.append(target_y - v * shown_h)
        if time_rel >= duration:
            break
        time_rel = min(duration, time_rel + step)
    sigma = FRAME_SMOOTH_SECONDS * 1_000_000 / step
    dead = FRAME_DEAD_ZONE * shown_w

    def steady(values: list[float], limit: float) -> list[float]:
        values = [min(limit, max(-limit, v)) for v in _gaussian(values, sigma)]
        held = values[0]
        out = []
        for v in values:
            if v - held > dead:
                held = v - dead
            elif held - v > dead:
                held = v + dead
            out.append(held)
        return [min(limit, max(-limit, v)) for v in _gaussian(out, sigma)]

    xs, ys = steady(xs, limit_x), steady(ys, limit_y)
    points = [(t, x, y) for t, x, y in zip(times, xs, ys)]
    return scale, thin_points(points)


__all__ = [
    "SubjectSample", "SubjectTrack", "anchor_on_faces", "cover_scale_percent",
    "frame_on_subject", "canvas_to_source", "follow_points", "follow_offset",
    "subject_canvas_point",
    "smooth_samples", "source_time", "source_to_canvas", "thin_points", "timeline_time",
]
