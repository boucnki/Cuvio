"""« Faux multicam » avec une seule caméra (V0.19.6).

Une seule prise (interview, podcast, vlog face caméra) devient une séquence
multicam dont les angles sont des **cadrages** de la même image :

- un plan **large** (l'image entière) ;
- un plan **serré** par personne (visage cadré au tiers haut, comme un cadreur) ;
- avec une seule personne, un plan **moyen** en plus (taille intermédiaire).

Les personnes sont trouvées par le détecteur de visages YuNet (fourni avec
Cuvio) sur des images réduites ; chaque visage est rattaché à une personne
d'après sa place dans l'image (une interview est filmée en plan fixe). Pour
chaque personne on mesure aussi **le mouvement de la bouche** (bas du visage,
d'une image à l'autre) : c'est ce qui permet ensuite de savoir quelle voix est
celle de quelle personne (``match_voices``).

Le montage automatique (``multicam_auto``) traite ensuite ces angles comme de
vraies caméras : qui parle (empreintes de voix), plan large pendant les rires et
les échanges rapides, coupes dans les pauses.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import numpy as np

SAMPLE_FPS = 6.0
LONG_SAMPLE_FPS = 3.0            # au-delà de 20 min
ANALYSIS_WIDTH = 480
MAX_PEOPLE = 4
MIN_PRESENCE = 0.15              # une personne est vue sur au moins 15 % des images
TIGHT_FACE_HEIGHT = 0.30         # serré : le visage fait ~30 % de la hauteur
MEDIUM_FACE_HEIGHT = 0.19
EYE_LINE = 0.40                  # centre du visage à 40 % du haut du cadre
MAX_ZOOM = 2.4                   # au-delà, l'image devient trop molle
SHARP_ZOOM = 1.8                 # agrandissement d'une source à la taille de la séquence

Progress = Callable[[int, str], None]


class VirtualMulticamError(RuntimeError):
    """Faux multicam impossible (pas de visage, pas de vidéo…)."""


@dataclass
class Person:
    cx: float                    # centre du visage, 0..1 de l'image source
    cy: float
    w: float                     # taille du visage, 0..1
    h: float
    presence: float              # part des images où on la voit
    activity: np.ndarray = field(default_factory=lambda: np.zeros(0, np.float32))
    # mouvement de la bouche par image analysée (nan : pas vue)


@dataclass
class PeopleAnalysis:
    fps: float
    frames: int
    people: list[Person]

    def mouth_at(self, rate: int, length: int) -> list[np.ndarray]:
        """Mouvement de bouche de chaque personne, rééchantillonné à ``rate``/s."""

        out = []
        for person in self.people:
            values = np.full(length, np.nan, np.float32)
            if person.activity.size:
                times = np.arange(length) / rate
                index = np.minimum(person.activity.size - 1,
                                   np.floor(times * self.fps).astype(np.int64))
                values = person.activity[index].astype(np.float32)
            out.append(values)
        return out


_PEOPLE: dict[str, PeopleAnalysis] = {}


def cached_people(media_id: str) -> PeopleAnalysis | None:
    return _PEOPLE.get(media_id)


def remember_people(media_id: str, people: PeopleAnalysis) -> None:
    _PEOPLE[media_id] = people
    while len(_PEOPLE) > 8:
        _PEOPLE.pop(next(iter(_PEOPLE)))


# -- détection ---------------------------------------------------------------------------


def _detector(width: int, height: int):
    import cv2

    from cuvio.services.face_blur_service import model_path

    path = Path(model_path())
    if not hasattr(cv2, "FaceDetectorYN") or not path.is_file():
        raise VirtualMulticamError("Détecteur de visages introuvable (YuNet).")
    return cv2.FaceDetectorYN.create(str(path), "", (width, height), 0.6, 0.3, 50)


def detect_faces(frame: np.ndarray, detector) -> list[tuple[float, float, float, float]]:
    """Visages (x, y, l, h) en 0..1 d'une image BGR."""

    height, width = frame.shape[:2]
    _ok, faces = detector.detect(frame)
    out = []
    if faces is None:
        return out
    for face in faces:
        x, y, w, h = (float(v) for v in face[:4])
        if w < 8 or h < 8:
            continue
        out.append((x / width, y / height, w / width, h / height))
    return out


def _groups(centres: list[float], gap: float = 0.12) -> list[list[float]]:
    values = sorted(centres)
    groups: list[list[float]] = []
    for value in values:
        if groups and value - groups[-1][-1] <= gap:
            groups[-1].append(value)
        else:
            groups.append([value])
    return groups


def people_from_detections(detections: list[list[tuple[float, float, float, float]]],
                           mouths: list[list[float | None]] | None = None,
                           fps: float = SAMPLE_FPS) -> PeopleAnalysis:
    """Regroupe les visages de chaque image en personnes (place dans l'image).

    ``mouths`` : pour chaque image, le mouvement de bouche de chaque visage (même
    ordre que ``detections``), ou None."""

    frames = len(detections)
    centres = [x + w / 2 for faces in detections for (x, _y, w, _h) in faces]
    if not frames or not centres:
        return PeopleAnalysis(fps, frames, [])
    groups = [g for g in _groups(centres) if len(g) >= MIN_PRESENCE * frames]
    groups.sort(key=len, reverse=True)
    groups = groups[:MAX_PEOPLE]
    groups.sort(key=lambda g: float(np.median(g)))           # de gauche à droite
    anchors = [float(np.median(g)) for g in groups]
    boxes: list[list[tuple[float, float, float, float]]] = [[] for _ in anchors]
    activity = [np.full(frames, np.nan, np.float32) for _ in anchors]
    seen = [0 for _ in anchors]
    for k, faces in enumerate(detections):
        taken: set[int] = set()
        for j, (x, y, w, h) in enumerate(faces):
            centre = x + w / 2
            options = [(abs(centre - a), i) for i, a in enumerate(anchors)
                       if i not in taken and abs(centre - a) <= max(0.15, w)]
            if not options:
                continue
            _d, person = min(options)
            taken.add(person)
            boxes[person].append((x, y, w, h))
            seen[person] += 1
            if mouths is not None and k < len(mouths) and j < len(mouths[k]):
                value = mouths[k][j]
                if value is not None:
                    activity[person][k] = float(value)
    people = []
    for i, items in enumerate(boxes):
        if not items:
            continue
        arr = np.asarray(items, np.float64)
        x, y, w, h = (float(v) for v in np.median(arr, axis=0))
        act = activity[i]
        known = ~np.isnan(act)
        if known.sum() >= 5:
            scale = float(np.percentile(act[known], 75)) or 1.0
            act = (act / scale).astype(np.float32)
        people.append(Person(cx=x + w / 2, cy=y + h / 2, w=w, h=h,
                             presence=seen[i] / frames, activity=act))
    return PeopleAnalysis(fps, frames, people)


def _mouth_patch(gray: np.ndarray, box: tuple[float, float, float, float]) -> np.ndarray | None:
    import cv2

    height, width = gray.shape[:2]
    x, y, w, h = box
    x0, x1 = int((x + w * 0.2) * width), int((x + w * 0.8) * width)
    y0, y1 = int((y + h * 0.6) * height), int((y + h * 1.0) * height)
    if x1 - x0 < 4 or y1 - y0 < 3:
        return None
    patch = gray[max(0, y0):min(height, y1), max(0, x0):min(width, x1)]
    if patch.size == 0:
        return None
    return cv2.resize(patch, (24, 12), interpolation=cv2.INTER_AREA).astype(np.float32)


def analyze_people(media, *, ffmpeg: str, progress: Progress | None = None,
                   cancel: Callable[[], bool] | None = None,
                   frames: Callable[[float], object] | None = None) -> PeopleAnalysis:
    """Personnes visibles dans la prise ``media`` (MediaAsset), avec le
    mouvement de leur bouche. ``frames`` (tests) : remplace FFmpeg, renvoie un
    itérable d'images BGR pour un nombre d'images par seconde donné."""

    import cv2

    duration = max(0.0, float(getattr(media, "duration_us", 0)) / 1e6)
    fps = SAMPLE_FPS if duration <= 20 * 60 else LONG_SAMPLE_FPS
    src_w = max(2, int(getattr(media, "width", 0) or 1920))
    src_h = max(2, int(getattr(media, "height", 0) or 1080))
    width = ANALYSIS_WIDTH
    height = max(2, int(round(src_h * width / src_w / 2)) * 2)
    if frames is not None:
        source = frames(fps)
    else:
        source = _ffmpeg_frames(ffmpeg, media.source_path, fps, width, height, cancel)
    detector = None
    detections: list[list[tuple[float, float, float, float]]] = []
    mouths: list[list[float | None]] = []
    previous: list[tuple[tuple[float, float, float, float], np.ndarray]] = []
    expected = max(1, int(duration * fps))
    for k, frame in enumerate(source):
        if cancel is not None and cancel():
            break
        if detector is None:
            h, w = frame.shape[:2]
            detector = _detector(w, h)
        faces = detect_faces(frame, detector)
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        current = []
        values: list[float | None] = []
        for box in faces:
            patch = _mouth_patch(gray, box)
            value = None
            if patch is not None and previous:
                centre = box[0] + box[2] / 2
                near = min(previous, key=lambda item: abs(item[0][0] + item[0][2] / 2 - centre))
                if abs(near[0][0] + near[0][2] / 2 - centre) < max(0.1, box[2]):
                    value = float(np.mean(np.abs(patch - near[1])))
            values.append(value)
            if patch is not None:
                current.append((box, patch))
        previous = current
        detections.append(faces)
        mouths.append(values)
        if progress is not None and k % 30 == 0:
            progress(min(95, int(95 * k / expected)), f"Je cherche les visages… {int(k / fps)} s")
    return people_from_detections(detections, mouths, fps)


def _ffmpeg_frames(ffmpeg: str, path: str, fps: float, width: int, height: int,
                   cancel: Callable[[], bool] | None):
    import subprocess

    command = [ffmpeg, "-v", "error", "-i", str(path), "-an", "-vf",
               f"fps={fps},scale={width}:{height}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               creationflags=flags)
    size = width * height * 3
    try:
        assert process.stdout is not None
        while True:
            if cancel is not None and cancel():
                break
            data = process.stdout.read(size)
            if len(data) < size:
                break
            yield np.frombuffer(data, np.uint8).reshape(height, width, 3)
    finally:
        try:
            process.kill()
        except OSError:
            pass
        process.wait()


# -- cadrages ----------------------------------------------------------------------------


MIN_PUNCH = 1.3                  # un cadrage serré agrandit au moins de 30 %


def framing(person_box: tuple[float, float, float, float] | None, face_height: float,
            src_w: int, src_h: int, seq_w: int, seq_h: int,
            min_zoom: float = 1.0) -> tuple[float, float, float]:
    """(agrandissement %, position x, position y) en pixels de séquence pour que
    le visage (cx, cy, l, h en 0..1 de la source) fasse ``face_height`` de la
    hauteur du cadre, centré, les yeux au tiers haut. ``person_box`` None :
    l'image entière (remplie)."""

    from cuvio.core.transform_geometry import fitted_size

    disp_w, disp_h = fitted_size(src_w, src_h, seq_w, seq_h)
    fill = max(seq_w / disp_w, seq_h / disp_h, 1.0)
    if person_box is None:
        return round(100.0 * fill, 3), 0.0, 0.0
    cx, cy, _w, h = person_box
    zoom = face_height / max(1e-3, h * disp_h * fill / seq_h)
    # au-delà de ~1,8× l'image d'origine, ça devient flou : une source 4K dans
    # une séquence HD peut être agrandie davantage qu'une source HD
    cap = min(MAX_ZOOM, SHARP_ZOOM * max(1.0, src_h / max(1.0, disp_h * fill)))
    zoom = max(min_zoom, 1.0, min(cap, zoom))
    scale = fill * zoom
    shown_w, shown_h = disp_w * scale, disp_h * scale
    pos_x = -(cx - 0.5) * shown_w
    pos_y = EYE_LINE * seq_h - seq_h / 2 - (cy - 0.5) * shown_h
    limit_x = max(0.0, (shown_w - seq_w) / 2)
    limit_y = max(0.0, (shown_h - seq_h) / 2)
    pos_x = max(-limit_x, min(limit_x, pos_x))
    pos_y = max(-limit_y, min(limit_y, pos_y))
    return round(100.0 * scale, 3), round(pos_x, 2), round(pos_y, 2)


def virtual_angles(media, people: list[Person], seq_w: int, seq_h: int) -> list[dict]:
    """Les angles (cadrages) du faux multicam : large, puis un serré par personne
    (et un plan moyen s'il n'y a qu'une personne)."""

    src_w = int(getattr(media, "width", 0) or seq_w)
    src_h = int(getattr(media, "height", 0) or seq_h)
    base = {"media_id": media.id, "start_us": 0, "duration_us": int(media.duration_us),
            "confidence": 99.0, "method": "virtuel", "video": True, "virtual": True}
    angles = []
    scale, px, py = framing(None, 0, src_w, src_h, seq_w, seq_h)
    angles.append({**base, "name": f"Large — {media.filename}", "scale_percent": scale,
                   "position_x": px, "position_y": py, "person": -1, "shot": "large"})
    if len(people) == 1:
        person = people[0]
        box = (person.cx, person.cy, person.w, person.h)
        # personne déjà filmée de près : le serré est un « punch-in » (+30 % au
        # moins, comme les vlogs) et le plan moyen n'existe que s'il diffère
        tight = framing(box, TIGHT_FACE_HEIGHT, src_w, src_h, seq_w, seq_h, MIN_PUNCH)
        medium = framing(box, MEDIUM_FACE_HEIGHT, src_w, src_h, seq_w, seq_h)
        wide_scale = angles[0]["scale_percent"]
        if (medium[0] >= wide_scale * 1.2 and tight[0] >= medium[0] * 1.2):
            scale, px, py = medium
            angles.append({**base, "name": f"Moyen — {media.filename}", "scale_percent": scale,
                           "position_x": px, "position_y": py, "person": 0, "shot": "moyen"})
        scale, px, py = tight
        angles.append({**base, "name": f"Serré — {media.filename}", "scale_percent": scale,
                       "position_x": px, "position_y": py, "person": 0, "shot": "serre"})
    else:
        for index, person in enumerate(people):
            box = (person.cx, person.cy, person.w, person.h)
            scale, px, py = framing(box, TIGHT_FACE_HEIGHT, src_w, src_h, seq_w, seq_h,
                                    MIN_PUNCH)
            side = _side(person.cx, len(people), index)
            angles.append({**base, "name": f"Serré personne {index + 1} ({side})",
                           "scale_percent": scale, "position_x": px, "position_y": py,
                           "person": index, "shot": "serre"})
    for number, angle in enumerate(angles, 1):
        angle["label"] = f"Angle {number}"
    # un cadrage qui n'agrandit presque pas ressemble au plan large : inutile
    kept = [angles[0]] + [a for a in angles[1:]
                          if a["scale_percent"] > angles[0]["scale_percent"] * 1.15]
    for number, angle in enumerate(kept, 1):
        angle["label"] = f"Angle {number}"
    return kept


def _side(cx: float, count: int, index: int) -> str:
    if count == 2:
        return "gauche" if index == 0 else "droite"
    return "gauche" if cx < 0.4 else ("droite" if cx > 0.6 else "centre")


def match_voices(mouths: list[np.ndarray], voices: np.ndarray) -> dict[int, int]:
    """Voix → personne : la voix dont les moments de parole font le plus bouger
    la bouche d'une personne. ``mouths`` : mouvement par personne (même cadence
    que ``voices`` ; nan : pas vue) ; ``voices`` : numéro de voix (−1 : silence).
    Renvoie {voix: personne} (une personne par voix au plus)."""

    labels = sorted(int(v) for v in np.unique(voices) if v >= 0)
    if not labels or not mouths:
        return {}
    score = np.zeros((len(labels), len(mouths)))
    for a, voice in enumerate(labels):
        speaking = voices == voice
        other = (voices >= 0) & ~speaking
        for b, mouth in enumerate(mouths):
            m = mouth[: voices.size]
            known = ~np.isnan(m)
            on, off = speaking[: m.size] & known, other[: m.size] & known
            if on.sum() < 5:
                continue
            base = float(np.mean(m[off])) if off.sum() >= 5 else float(np.nanmean(m))
            score[a, b] = float(np.mean(m[on])) - base
    out: dict[int, int] = {}
    # appariement glouton du meilleur au moins bon (peu de personnes)
    pairs = sorted(((score[a, b], a, b) for a in range(len(labels))
                    for b in range(len(mouths))), reverse=True)
    used_a, used_b = set(), set()
    for value, a, b in pairs:
        if value <= 0.05 or a in used_a or b in used_b:
            continue
        out[labels[a]] = b
        used_a.add(a)
        used_b.add(b)
    return out


__all__ = ["cached_people", "remember_people", "Person", "PeopleAnalysis", "VirtualMulticamError", "analyze_people",
           "people_from_detections", "framing", "virtual_angles", "match_voices",
           "detect_faces"]

