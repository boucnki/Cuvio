"""Réseaux de détourage (V0.12.1).

* **MODNet** (Apache-2.0, 26 Mo) : détourage de portrait précis (cheveux,
  épaules, fond bien vide). Lu par ONNX Runtime, sur la carte graphique quand
  c'est possible (DirectML : NVIDIA, AMD et Intel sous Windows), sinon sur le
  processeur.
* **Selfie segmentation** (MediaPipe, 250 Ko) : secours quand ONNX Runtime
  manque, lu par OpenCV.

``open_segmenter()`` choisit le meilleur disponible et le dit dans le journal.
"""
from __future__ import annotations

import os
import threading
import time

from cuvio.engines.ai.segmentation import mask_frame, model_for, network_input
from cuvio.services.diagnostic_service import diagnostic_log

# V0.12.5 : DirectML ne supporte pas deux sessions qui calculent en même temps
# depuis deux fils (suivi de sujet + détourage lancés ensemble : perte du
# périphérique 887A0006 puis violation d'accès Windows). Un verrou unique pour
# tout le processus sérialise la création des sessions et chaque calcul GPU.
DML_LOCK = threading.RLock()


class GuardedSession:
    """Session ONNX dont les calculs GPU passent par ``DML_LOCK``."""

    def __init__(self, session, device: str) -> None:
        self._session = session
        self.device = device

    def run(self, names, feeds):
        if self.device == "gpu":
            with DML_LOCK:
                return self._session.run(names, feeds)
        return self._session.run(names, feeds)

    def __getattr__(self, name):
        return getattr(self._session, name)


def describe_error(exc: BaseException) -> str:
    """Texte lisible : les erreurs ONNX Windows sont en cp1252, pas en UTF-8."""

    try:
        return repr(exc)
    except Exception:  # noqa: BLE001
        return type(exc).__name__


MODNET_FILE = "modnet_portrait_matting.onnx"
# Petit côté de l'image donnée à MODNet (multiple de 32).
MODNET_SIDE_GPU = 384
MODNET_SIDE_CPU = 288


def _model_path(name: str):
    from cuvio.services.bundled_fonts import resource_root

    return resource_root() / "models" / name


def modnet_input_size(width: int, height: int, short_side: int) -> tuple[int, int]:
    """(largeur, hauteur) multiples de 32, petit côté = ``short_side``."""

    width, height = max(2, int(width)), max(2, int(height))
    if width >= height:
        h = short_side
        w = max(32, int(round(width * short_side / height / 32)) * 32)
    else:
        w = short_side
        h = max(32, int(round(height * short_side / width / 32)) * 32)
    return w, h


class ModnetSegmenter:
    name = "modnet"

    def __init__(self, width: int, height: int, *, allow_gpu: bool = True) -> None:
        import onnxruntime as ort  # type: ignore

        path = _model_path(MODNET_FILE)
        if not path.is_file():
            raise FileNotFoundError(path)
        available = list(ort.get_available_providers())
        self.device = "cpu"
        self.session = None
        if allow_gpu and "DmlExecutionProvider" in available \
                and os.environ.get("CUVIO_DETOURAGE_CPU") != "1":
            try:
                options = ort.SessionOptions()
                options.enable_mem_pattern = False   # exigé par DirectML
                options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
                with DML_LOCK:
                    session = _dml_session(ort, path, options)
                if session.get_providers()[0] == "DmlExecutionProvider":
                    self.device = "gpu"
                    self.session = GuardedSession(session, "gpu")
                else:
                    self.session = session
            except Exception as exc:  # noqa: BLE001 - carte refusée : processeur
                diagnostic_log("subject_cutout_gpu_refused", level="WARNING",
                               error=describe_error(exc))
                self.session = None
        if self.session is None:
            self.session = ort.InferenceSession(str(path),
                                                providers=["CPUExecutionProvider"])
        side = MODNET_SIDE_GPU if self.device == "gpu" else MODNET_SIDE_CPU
        self.input_size = modnet_input_size(width, height, side)
        self._input = self.session.get_inputs()[0].name
        self.providers = available

    def _blob(self, cv2, np, rgb):
        small = cv2.resize(rgb, self.input_size, interpolation=cv2.INTER_AREA)
        blob = small.astype(np.float32) * (2.0 / 255.0) - 1.0
        return blob.transpose(2, 0, 1)[None].copy()

    def warm_up(self, cv2, np, rgb) -> float:
        """Premier passage (compilation sur la carte). Repli processeur si la carte échoue."""

        started = time.perf_counter()
        try:
            self.session.run(None, {self._input: self._blob(cv2, np, rgb)})
        except Exception as exc:  # noqa: BLE001
            if self.device != "gpu":
                raise
            diagnostic_log("subject_cutout_gpu_failed", level="WARNING",
                           error=describe_error(exc))
            self.__init__(rgb.shape[1], rgb.shape[0], allow_gpu=False)  # noqa: PLC2801
            self.session.run(None, {self._input: self._blob(cv2, np, rgb)})
        return (time.perf_counter() - started) * 1000

    def _run(self, cv2, np, rgb):
        try:
            return self.session.run(None, {self._input: self._blob(cv2, np, rgb)})[0][0, 0]
        except Exception as exc:  # noqa: BLE001 - carte perdue en cours de route
            if self.device != "gpu":
                raise
            diagnostic_log("subject_cutout_gpu_failed", level="WARNING",
                           error=describe_error(exc))
            self.__init__(rgb.shape[1], rgb.shape[0], allow_gpu=False)  # noqa: PLC2801
            return self.session.run(None, {self._input: self._blob(cv2, np, rgb)})[0][0, 0]

    def mask(self, cv2, np, rgb, previous):
        out = self._run(cv2, np, rgb)
        return mask_frame(cv2, np, rgb, out, previous, refine=False)


class SelfieSegmenter:
    name = "selfie"
    device = "cpu"

    def __init__(self, width: int, height: int) -> None:
        import cv2  # type: ignore

        model_name, w, h = model_for(width, height)
        path = _model_path(model_name)
        if not path.is_file():
            raise FileNotFoundError(path)
        self.net = cv2.dnn.readNetFromTFLite(str(path))
        self.input_size = (w, h)
        self.name = model_name.removesuffix(".tflite")

    def warm_up(self, cv2, np, rgb) -> float:
        return 0.0

    def mask(self, cv2, np, rgb, previous):
        self.net.setInput(network_input(cv2, np, rgb, *self.input_size))
        return mask_frame(cv2, np, rgb, self.net.forward()[0, 0], previous, refine=True)


SAM_ENCODER_FILE = "mobile_sam_encoder.onnx"
SAM_DECODER_FILE = "sam_decoder.onnx"
SAM_SIZE = 1024
_SAM_MEAN = (0.485, 0.456, 0.406)
_SAM_STD = (0.229, 0.224, 0.225)


def _ort_session(path, *, allow_gpu: bool = True):
    """(session, "gpu"|"cpu") : DirectML si possible, sinon processeur."""

    import onnxruntime as ort  # type: ignore

    if allow_gpu and "DmlExecutionProvider" in ort.get_available_providers() \
            and os.environ.get("CUVIO_DETOURAGE_CPU") != "1":
        try:
            options = ort.SessionOptions()
            options.enable_mem_pattern = False
            options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
            with DML_LOCK:
                session = _dml_session(ort, path, options)
            if session.get_providers()[0] == "DmlExecutionProvider":
                return GuardedSession(session, "gpu"), "gpu"
        except Exception as exc:  # noqa: BLE001
            diagnostic_log("subject_cutout_gpu_refused", level="WARNING",
                           error=describe_error(exc))
    return ort.InferenceSession(str(path), providers=["CPUExecutionProvider"]), "cpu"


def object_crop(box_px, width: int, height: int, margin: float = 0.3, minimum: int = 96):
    """Zone analysée autour de l'objet : rectangle agrandi de 30 % de chaque côté."""

    x, y, w, h = box_px
    cx, cy = x + w / 2.0, y + h / 2.0
    half_w = max(minimum, w * (1 + 2 * margin)) / 2.0
    half_h = max(minimum, h * (1 + 2 * margin)) / 2.0
    left = int(max(0, min(width - 2, round(cx - half_w))))
    top = int(max(0, min(height - 2, round(cy - half_h))))
    right = int(max(left + 2, min(width, round(cx + half_w))))
    bottom = int(max(top + 2, min(height, round(cy + half_h))))
    return left, top, right, bottom


class SamPrompter:
    """MobileSAM : 4 masques candidats pour un rectangle (V0.12.4, partagé par
    le détourage d'objet et le suivi de sujet précis)."""

    def __init__(self, *, allow_gpu: bool = True) -> None:
        encoder, decoder = _model_path(SAM_ENCODER_FILE), _model_path(SAM_DECODER_FILE)
        for path in (encoder, decoder):
            if not path.is_file():
                raise FileNotFoundError(path)
        self.encoder, self.device = _ort_session(encoder, allow_gpu=allow_gpu)
        self.decoder, _ = _ort_session(decoder, allow_gpu=False)  # petit : processeur

    def fall_back_to_cpu(self) -> None:
        self.encoder, self.device = _ort_session(_model_path(SAM_ENCODER_FILE), allow_gpu=False)

    def encode(self, cv2, np, crop):
        h, w = crop.shape[:2]
        scale = SAM_SIZE / max(h, w)
        nh, nw = max(1, int(round(h * scale))), max(1, int(round(w * scale)))
        small = cv2.resize(crop, (nw, nh), interpolation=cv2.INTER_AREA if scale < 1
                           else cv2.INTER_LINEAR).astype(np.float32) / 255.0
        small = (small - np.array(_SAM_MEAN, np.float32)) / np.array(_SAM_STD, np.float32)
        padded = np.zeros((SAM_SIZE, SAM_SIZE, 3), np.float32)
        padded[:nh, :nw] = small
        feed = {"x": padded.transpose(2, 0, 1)[None]}
        try:
            embedding = self.encoder.run(None, feed)[0]
        except Exception as exc:  # noqa: BLE001 - carte perdue : on continue sur le processeur
            if self.device != "gpu":
                raise
            diagnostic_log("subject_cutout_gpu_failed", level="WARNING",
                           error=describe_error(exc))
            self.fall_back_to_cpu()
            embedding = self.encoder.run(None, feed)[0]
        return embedding, scale

    def candidates(self, cv2, np, rgb, box_px, *, margin: float = 0.3):
        """(logits k×h×w, scores k, (left, top, right, bottom)) autour du rectangle."""

        height, width = rgb.shape[:2]
        left, top, right, bottom = object_crop(box_px, width, height, margin)
        crop = np.ascontiguousarray(rgb[top:bottom, left:right])
        embedding, scale = self.encode(cv2, np, crop)
        x, y, w, h = box_px
        corners = np.array([[[(x - left) * scale, (y - top) * scale],
                             [(x + w - left) * scale, (y + h - top) * scale]]], np.float32)
        masks, scores, _low = self.decoder.run(None, {
            "image_embeddings": embedding,
            "point_coords": corners,
            "point_labels": np.array([[2, 3]], np.float32),
            "mask_input": np.zeros((1, 1, 256, 256), np.float32),
            "has_mask_input": np.zeros(1, np.float32),
            "orig_im_size": np.array(crop.shape[:2], np.float32),
        })
        return masks[0], scores[0], (left, top, right, bottom)


class SamObjectSegmenter:
    """Objet ou zone choisis par un rectangle (V0.12.3, revu en V0.12.4).

    Le rectangle suit l'objet (suiveur du « Suivi de sujet ») ; à chaque image,
    MobileSAM propose 4 masques et on garde celui qui prolonge le masque de
    l'image précédente (déplacé comme l'objet). Avant, on prenait toujours le
    premier : quand le rectangle glissait, le masque sautait sur le bras ou
    toute l'image.  Sur le processeur, une image sur deux reprend le masque
    précédent, décalé comme l'objet.
    """

    name = "sam-objet"
    LOST_FRAMES = 10

    def __init__(self, width: int, height: int, box_at, *, allow_gpu: bool = True) -> None:
        self.prompter = SamPrompter(allow_gpu=allow_gpu)
        self.device = self.prompter.device
        self.box_at = box_at            # temps source (µs) -> (x, y, w, h) normalisés
        self.input_size = (SAM_SIZE, SAM_SIZE)
        self.stride = 1 if self.device == "gpu" else 2
        self._count = 0
        self._last_box = None
        self._previous_mask = None      # masque booléen de l'image précédente
        self._previous_gray = None
        self._lost = 0

    @property
    def encoder(self):
        return self.prompter.encoder

    def warm_up(self, cv2, np, rgb) -> float:
        started = time.perf_counter()
        try:
            self.prompter.encode(cv2, np, rgb)
        except Exception as exc:  # noqa: BLE001
            if self.device != "gpu":
                raise
            diagnostic_log("subject_cutout_gpu_failed", level="WARNING", error=repr(exc))
            self.prompter.fall_back_to_cpu()
            self.device = self.prompter.device
            self.stride = 2
            self.prompter.encode(cv2, np, rgb)
        return (time.perf_counter() - started) * 1000

    def _encode(self, cv2, np, crop):   # compatibilité (tests V0.12.3)
        return self.prompter.encode(cv2, np, crop)

    def _box_px(self, time_us, width, height):
        x, y, w, h = self.box_at(time_us)
        return (x * width, y * height, max(2.0, w * width), max(2.0, h * height))

    @staticmethod
    def _alpha(np, probability):
        return (np.clip((probability - 0.15) / 0.7, 0.0, 1.0) * 255.0 + 0.5).astype(np.uint8)

    def mask(self, cv2, np, rgb, previous, *, time_us: int = 0):
        from cuvio.engines.ai.segmentation import (
            choose_candidate, keep_main_subjects, mask_box, object_motion, shift_mask)

        height, width = rgb.shape[:2]
        tracker_box = self._box_px(time_us, width, height)
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        self._count += 1
        # Déplacement de l'objet depuis l'image précédente.
        dx = dy = 0.0
        prev_box = None
        if self._previous_mask is not None:
            prev_box = mask_box(np, self._previous_mask)
        if prev_box is not None and self._previous_gray is not None:
            motion = object_motion(cv2, np, self._previous_gray, gray, prev_box)
            if motion is None and self._last_box is not None:
                motion = ((tracker_box[0] + tracker_box[2] / 2) - (self._last_box[0] + self._last_box[2] / 2),
                          (tracker_box[1] + tracker_box[3] / 2) - (self._last_box[1] + self._last_box[3] / 2))
            dx, dy = motion or (0.0, 0.0)
        self._last_box = tracker_box
        self._previous_gray = gray
        if previous is not None and self.stride > 1 and self._count % self.stride == 0 \
                and self._previous_mask is not None:
            # Image sautée : masque précédent décalé comme l'objet.
            matrix = np.float32([[1, 0, dx], [0, 1, dy]])
            moved = cv2.warpAffine(previous, matrix, (width, height))
            self._previous_mask = moved > 0.5
            return self._alpha(np, moved), moved
        shifted = None
        if prev_box is not None:
            shifted = shift_mask(cv2, np, self._previous_mask, dx, dy)
            x0, y0, x1, y1 = prev_box
            grow = 0.08
            pw, ph = x1 - x0, y1 - y0
            prompt = (x0 + dx - pw * grow, y0 + dy - ph * grow, pw * (1 + 2 * grow), ph * (1 + 2 * grow))
        else:
            prompt = tracker_box
        logits, scores, (left, top, right, bottom) = self.prompter.candidates(cv2, np, rgb, prompt)
        masks = logits > 0.0
        px, py, pw, ph = prompt
        crop_box = (int(px - left), int(py - top), int(px + pw - left), int(py + ph - top))
        previous_crop = shifted[top:bottom, left:right] if shifted is not None else None
        expected = int(np.count_nonzero(self._previous_mask)) if shifted is not None else None
        index = choose_candidate(np, masks, scores, previous=previous_crop,
                                 expected_area=expected, box=crop_box)
        if index < 0:
            # Aucun masque ne prolonge l'objet : il ne saute pas ailleurs, on
            # garde le précédent déplacé (quelques images au plus).
            self._lost += 1
            if self._lost <= self.LOST_FRAMES and shifted is not None and previous is not None:
                matrix = np.float32([[1, 0, dx], [0, 1, dy]])
                moved = cv2.warpAffine(previous, matrix, (width, height))
                self._previous_mask = shifted
                return self._alpha(np, moved), moved
            # Perdu trop longtemps : on repart du rectangle du suiveur.
            self._lost = 0
            self._previous_mask = None
            index = choose_candidate(np, masks, scores, box=crop_box)
            if index < 0:
                index = int(np.argmax(scores))
        else:
            self._lost = 0
        probability = np.zeros((height, width), np.float32)
        probability[top:bottom, left:right] = 1.0 / (1.0 + np.exp(-np.clip(logits[index], -30, 30)))
        probability = keep_main_subjects(cv2, np, probability, ratio=0.3)
        if previous is not None and previous.shape == probability.shape:
            moving = np.abs(probability - previous) > 0.45
            probability = np.where(moving, probability, 0.75 * probability + 0.25 * previous)
        self._previous_mask = probability > 0.5
        return self._alpha(np, probability), probability


def open_segmenter(width: int, height: int, *, fast: bool = False):
    """Le meilleur réseau disponible (MODNet, sinon MediaPipe) ; ``fast`` : MediaPipe."""

    if not fast and os.environ.get("CUVIO_DETOURAGE_RAPIDE") != "1":
        try:
            return ModnetSegmenter(width, height)
        except Exception as exc:  # noqa: BLE001 - ONNX Runtime absent ou modèle illisible
            diagnostic_log("subject_cutout_modnet_unavailable", level="WARNING", error=repr(exc))
    return SelfieSegmenter(width, height)


__all__ = ["MODNET_FILE", "ModnetSegmenter", "SamObjectSegmenter", "SamPrompter", "SelfieSegmenter",
           "modnet_input_size", "object_crop", "open_segmenter"]


def _dml_session(ort, path, options):
    """V1.6.0 : DirectML sur la carte « hautes performances » (NVIDIA/AMD d'un portable,
    au lieu de la carte n°0, souvent l'Intel intégrée). Si cette version d'ONNX Runtime
    ne connaît pas l'option, réglage habituel."""

    from cuvio.services.gpu_preference import directml_providers

    try:
        return ort.InferenceSession(str(path), options, providers=directml_providers())
    except Exception as exc:  # noqa: BLE001
        diagnostic_log("directml_high_performance_refused", level="WARNING",
                       error=describe_error(exc))
        return ort.InferenceSession(
            str(path), options, providers=["DmlExecutionProvider", "CPUExecutionProvider"])
