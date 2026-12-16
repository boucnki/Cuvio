"""Détourage de personne (V0.12.0) : calculs purs.

L'analyse passe une fois sur le passage source du clip : chaque image est
réduite, donnée au réseau « selfie segmentation » de MediaPipe (Apache-2.0,
lu par OpenCV DNN), puis le masque obtenu (256 px) est affiné sur l'image
elle-même (filtre guidé : les bords suivent les cheveux et les épaules) et
lissé dans le temps (moins de scintillement).

Les masques sont rangés dans une petite vidéo grise à cadence fixe ``R``
(le double de la cadence de la source).  La case ``k`` couvre les temps
``[(k - 0,25) / R ; (k + 0,75) / R[`` : au rendu, ``alphamerge`` prend le
dernier masque dont l'horodatage précède l'image, donc celui de sa case,
même pour une vidéo de téléphone à cadence variable.
"""
from __future__ import annotations

import math

MODEL_SQUARE = "selfie_segmentation.tflite"           # entrée 256x256
MODEL_LANDSCAPE = "selfie_segmentation_landscape.tflite"  # entrée 256x144
MASK_LONG_SIDE = 960
SLOT_SHIFT = 0.25

SUBJECT_MODES: dict[str, str] = {
    "flou": "Fond flou",
    "couleur": "Fond de couleur",
    "transparent": "Fond transparent (pistes du dessous)",
    "original": "Fond d'origine (titre derrière la personne)",
}


def model_for(width: int, height: int) -> tuple[str, int, int]:
    """(fichier, largeur, hauteur) du réseau adapté à la forme de l'image."""

    if width >= height * 1.4:
        return MODEL_LANDSCAPE, 256, 144
    return MODEL_SQUARE, 256, 256


def mask_size(width: int, height: int, long_side: int = MASK_LONG_SIDE) -> tuple[int, int]:
    """Taille du masque rangé (paire, au plus ``long_side`` sur le grand côté)."""

    width, height = max(2, int(width)), max(2, int(height))
    factor = min(1.0, long_side / max(width, height))
    return (max(2, int(round(width * factor / 2)) * 2),
            max(2, int(round(height * factor / 2)) * 2))


def slot_rate(source_fps: float) -> int:
    """Cadence des masques : double de la source (cases assez fines pour une
    cadence variable), entre 30 et 120."""

    fps = float(source_fps) if source_fps and source_fps > 1 else 30.0
    return int(max(30, min(120, round(fps * 2))))


def slot_of(time_s: float, rate: int) -> int:
    return int(math.floor(float(time_s) * rate + SLOT_SHIFT + 1e-9))


def fill_slots(times_s: list[float], rate: int) -> list[int]:
    """Pour chaque case 0..n, l'indice de l'image analysée à montrer.

    ``times_s`` : temps des images depuis le début du masque (croissants).
    Une case sans image garde l'image précédente.
    """

    if not times_s:
        return []
    last_slot = slot_of(times_s[-1], rate)
    result: list[int] = []
    frame = 0
    for slot in range(max(0, last_slot) + 1):
        while frame + 1 < len(times_s) and slot_of(times_s[frame + 1], rate) <= slot:
            frame += 1
        result.append(frame)
    return result


# --- traitement d'image (numpy / OpenCV, passés par l'appelant) --------------

def network_input(cv2, np, rgb, model_w: int, model_h: int):
    small = cv2.resize(rgb, (model_w, model_h), interpolation=cv2.INTER_AREA)
    blob = small.astype(np.float32) / 255.0
    return blob.transpose(2, 0, 1)[None].copy()


def guided_refine(cv2, np, guide_gray, probability, radius: int = 6, eps: float = 2e-3):
    """Filtre guidé (He et al.) : le masque grossier prend les bords de l'image."""

    i = guide_gray.astype(np.float32) / 255.0
    p = probability.astype(np.float32)
    size = (2 * radius + 1, 2 * radius + 1)

    def box(x):
        return cv2.boxFilter(x, -1, size, borderType=cv2.BORDER_REFLECT)

    mean_i, mean_p = box(i), box(p)
    var_i = box(i * i) - mean_i * mean_i
    cov_ip = box(i * p) - mean_i * mean_p
    a = cov_ip / (var_i + eps)
    b = mean_p - a * mean_i
    return box(a) * i + box(b)


def keep_main_subjects(cv2, np, probability, ratio: float = 0.12):
    """Retire les petites taches isolées (reflets, objets du décor).

    On garde les zones « sujet » dont la surface atteint ``ratio`` de la plus
    grande (plusieurs personnes restent), avec une marge autour pour les bords
    doux et les cheveux.
    """

    solid = (probability > 0.5).astype(np.uint8)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(solid, connectivity=8)
    if count <= 2:
        return probability
    areas = stats[1:, cv2.CC_STAT_AREA]
    keep = np.flatnonzero(areas >= max(4, areas.max() * ratio)) + 1
    region = np.isin(labels, keep).astype(np.uint8)
    margin = max(3, int(round(max(probability.shape) / 64)))
    region = cv2.dilate(region, cv2.getStructuringElement(
        cv2.MORPH_ELLIPSE, (2 * margin + 1, 2 * margin + 1)))
    region = cv2.GaussianBlur(region.astype(np.float32), (0, 0), margin / 2)
    return probability * np.clip(region * 1.5, 0.0, 1.0)


def mask_frame(cv2, np, rgb, raw_probability, previous=None, *, temporal: float = 0.3,
               refine: bool = True):
    """Masque final (uint8, taille de ``rgb``) depuis la sortie brute du réseau.

    ``refine`` : affinage des bords par filtre guidé (réseau grossier, 256 px).
    MODNet donne déjà un détourage fin : on garde sa transparence telle quelle.
    """

    height, width = rgb.shape[:2]
    probability = np.clip(raw_probability.astype(np.float32), 0.0, 1.0)
    probability = keep_main_subjects(cv2, np, probability)
    if previous is not None and previous.shape == probability.shape:
        # Lissage dans le temps, sauf là où la personne a vraiment bougé.
        moving = np.abs(probability - previous) > 0.45
        smoothed = (1.0 - temporal) * probability + temporal * previous
        probability = np.where(moving, probability, smoothed)
    low = probability
    up = cv2.resize(low, (width, height), interpolation=cv2.INTER_LINEAR)
    if not refine:
        alpha = np.clip((up - 0.04) / 0.92, 0.0, 1.0)
        return (alpha * 255.0 + 0.5).astype(np.uint8), low
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    radius = max(2, int(round(max(width, height) / 160)))
    refined = guided_refine(cv2, np, gray, up, radius=radius)
    # Le filtre guidé ne fait que déplacer les bords : il ne peut pas trouer
    # le sujet (zones sombres ou brillantes) ni allumer le fond.
    refined = np.clip(refined, up - 0.3, up + 0.3)
    # Courbe douce : le sujet bien plein, le fond bien vide, bords gardés.
    alpha = np.clip((refined - 0.3) / 0.4, 0.0, 1.0)
    return (alpha * 255.0 + 0.5).astype(np.uint8), low


# --- graphe FFmpeg ------------------------------------------------------------

def blur_radius_divisor(strength: float) -> int:
    """Flou du fond : rayon = petit côté / diviseur (indépendant de la taille)."""

    s = max(0.0, min(100.0, float(strength)))
    return int(round(60 - s * 0.5))  # 0 % -> 1/60 ; 100 % -> 1/10


def softness_sigma(softness: float, mask_long_side: int = MASK_LONG_SIDE) -> float:
    s = max(0.0, min(100.0, float(softness)))
    return round(s / 100.0 * 6.0 * mask_long_side / MASK_LONG_SIDE, 3)


def colour_lut(colour: str) -> str:
    text = str(colour or "#101418").lstrip("#")
    if len(text) != 6:
        text = "101418"
    r, g, b = (int(text[i:i + 2], 16) for i in (0, 2, 4))
    return f"lutrgb=r={r}:g={g}:b={b}"


__all__ = [
    "MASK_LONG_SIDE",
    "MODEL_LANDSCAPE",
    "MODEL_SQUARE",
    "SLOT_SHIFT",
    "SUBJECT_MODES",
    "blur_radius_divisor",
    "colour_lut",
    "fill_slots",
    "guided_refine",
    "mask_frame",
    "mask_size",
    "model_for",
    "network_input",
    "slot_of",
    "slot_rate",
    "softness_sigma",
]


# ---------------------------------------------------------------- V0.12.4
# Objet suivi par MobileSAM : choix du bon masque parmi les 4 proposés.

def mask_iou(np, a, b) -> float:
    inter = np.count_nonzero(a & b)
    union = np.count_nonzero(a | b)
    return float(inter) / union if union else 0.0


def choose_candidate(np, masks, scores, *, previous=None, expected_area=None,
                     box=None, min_consistency: float = 0.25) -> int:
    """Indice du masque retenu (``masks`` : k masques booléens de même taille),
    ou -1 si aucun ne ressemble à l'objet de l'image précédente.

    * Avec l'image précédente (``previous``, décalée comme l'objet) : le masque
      qui la recouvre le mieux, à surface comparable. Un objet ne saute pas
      d'un coup sur le bras qui le tient (Clément : haltère, V0.12.3).
    * Sinon : le meilleur score du réseau, à surface proche de celle attendue
      (objet dessiné) et sans déborder largement du rectangle.
    """

    best, best_value = -1, -1.0
    for index, mask in enumerate(masks):
        area = int(np.count_nonzero(mask))
        if area < 4:
            continue
        score = float(scores[index])
        value = score
        if expected_area:
            ratio = area / float(expected_area)
            value *= min(ratio, 1.0 / ratio) ** 0.5
        if box is not None:
            x0, y0, x1, y1 = box
            inside = int(np.count_nonzero(mask[max(0, y0):max(0, y1), max(0, x0):max(0, x1)]))
            value *= (inside / float(area)) ** 2
        if previous is not None:
            consistency = mask_iou(np, mask, previous)
            if consistency < min_consistency:
                continue
            value = 0.75 * consistency + 0.25 * value
        if value > best_value:
            best, best_value = index, value
    return best


def mask_box(np, mask):
    """(x0, y0, x1, y1) des pixels allumés, ou None."""

    ys, xs = np.nonzero(mask)
    if xs.size == 0:
        return None
    return int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1


def shift_mask(cv2, np, mask, dx: float, dy: float):
    if abs(dx) < 0.01 and abs(dy) < 0.01:
        return mask
    matrix = np.float32([[1, 0, dx], [0, 1, dy]])
    moved = cv2.warpAffine(mask.astype(np.uint8), matrix, (mask.shape[1], mask.shape[0]),
                           flags=cv2.INTER_NEAREST)
    return moved.astype(bool)


def object_motion(cv2, np, previous_gray, gray, box, *, search: float = 0.6):
    """Déplacement (dx, dy) de l'objet entre deux images : on cherche le
    contenu de son rectangle autour de l'ancienne place (corrélation). None si
    la ressemblance est trop faible."""

    height, width = gray.shape[:2]
    x0, y0, x1, y1 = (int(round(v)) for v in box)
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(width, x1), min(height, y1)
    w, h = x1 - x0, y1 - y0
    if w < 8 or h < 8:
        return None
    pad_x, pad_y = int(w * search) + 4, int(h * search) + 4
    sx0, sy0 = max(0, x0 - pad_x), max(0, y0 - pad_y)
    sx1, sy1 = min(width, x1 + pad_x), min(height, y1 + pad_y)
    template = previous_gray[y0:y1, x0:x1]
    region = gray[sy0:sy1, sx0:sx1]
    if region.shape[0] < h or region.shape[1] < w:
        return None
    result = cv2.matchTemplate(region, template, cv2.TM_CCOEFF_NORMED)
    _min, best, _loc, (bx, by) = cv2.minMaxLoc(result)
    if best < 0.45:
        return None
    return float(sx0 + bx - x0), float(sy0 + by - y0)
