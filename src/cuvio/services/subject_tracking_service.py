"""Suivi d'un sujet dessiné dans le lecteur (V0.8.3, revu en V0.8.3.1).

Le média est décodé en petites images (512 px, depuis le proxy d'aperçu quand
il existe), le suiveur OpenCV (VitTrack, avec repli sur CSRT) est initialisé
sur le rectangle dessiné puis suit vers l'avant et vers l'arrière.

V0.8.3.1 : le score du suiveur ne dit pas s'il s'est trompé de sujet (mesuré
sur vidéos réelles) ; on ne coupe donc plus le suivi sur un score moyen.  Il
s'arrête seulement si le sujet sort du cadre ou si le rectangle dérive
durablement.  Quand le sujet est une personne (un visage dans le rectangle),
le rectangle est ancré sur son visage, reconnu sur tout le clip.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

from cuvio.core.exceptions import AnalysisCancelled, AnalysisError
from cuvio.core.models import MediaAsset, TimelineClip
from cuvio.engines.ai.subject_tracking import (
    SubjectSample,
    SubjectTrack,
    anchor_on_faces,
    smooth_samples,
)
from cuvio.services.analysis_source import analysis_input
from cuvio.infrastructure.ffmpeg_tools import FFmpegTools, spawn_ffmpeg_process
from cuvio.services.diagnostic_service import diagnostic_log

CACHE_VERSION = "cutdeck-suivi-v5"
TRACK_WIDTH = 512
TRACK_FPS = 24
VIT_FILE = "object_tracking_vittrack_2023sep.onnx"
LOST_SCORE = 0.2           # score ViT très bas ...
MAX_GROWTH = 4.0           # ... ou rectangle 4 fois plus grand/petit que le sujet dessiné ...
LOST_SECONDS = 1.0         # ... pendant 1 s : le suiveur a perdu le sujet
FACE_MIN_WIDTH = 0.02      # visage minimal (fraction de la largeur) pour ancrer sur une personne
FACE_MIN_RATIO = 0.2       # le visage doit faire au moins 20 % de la largeur du rectangle (sinon : objet, main…)
BACK_CHUNK_US = 8_000_000
MIN_BOX_PX = 12
REFINE_EVERY_GPU = 2       # V0.12.4 : MobileSAM recale le rectangle toutes les 2 images (carte)
REFINE_EVERY_CPU = 4       # ... ou toutes les 4 (processeur)


def tracking_kind(object_mode) -> str:
    """« auto » (personne si un visage est dans le rectangle), « person » ou « object »."""

    if object_mode is True or object_mode == "object":
        return "object"
    if object_mode == "person":
        return "person"
    return "auto"


class _SamRefiner:
    """V0.12.4 : recale le rectangle du suiveur sur l'objet lui-même.

    Le suiveur ViT glisse vers ce qui ressemble au sujet et grandit (une main
    devenait toute la personne).  MobileSAM détoure régulièrement l'objet dans
    le rectangle ; le masque qui prolonge le précédent donne un rectangle
    serré, et le suiveur repart de là.
    """

    def __init__(self, prompter) -> None:
        self.prompter = prompter
        self.every = REFINE_EVERY_GPU if prompter.device == "gpu" else REFINE_EVERY_CPU
        self.reference_area = 0
        self._previous = None
        self._previous_box = None
        self._previous_gray = None

    def start(self, cv2, np, frame_bgr, box):
        """Masque de l'image dessinée : rectangle serré autour de l'objet."""

        from cuvio.engines.ai.segmentation import choose_candidate, mask_box

        self._previous, self._previous_box = None, None
        rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
        logits, scores, (left, top, right, bottom) = self.prompter.candidates(cv2, np, rgb, box)
        masks = logits > 0.0
        x, y, w, h = box
        crop_box = (int(x - left), int(y - top), int(x + w - left), int(y + h - top))
        index = choose_candidate(np, masks, scores, box=crop_box)
        if index < 0:
            return None
        full = np.zeros(frame_bgr.shape[:2], bool)
        full[top:bottom, left:right] = masks[index]
        tight = mask_box(np, full)
        if tight is None:
            return None
        area = int(np.count_nonzero(full))
        if area < (w * h) * 0.03:
            return None
        self.reference_area = area
        self._previous = full
        self._previous_gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)
        x0, y0, x1, y1 = tight
        self._previous_box = (float(x0), float(y0), float(x1 - x0), float(y1 - y0))
        return self._previous_box

    def refine(self, cv2, np, frame_bgr, box):
        from cuvio.engines.ai.segmentation import (
            choose_candidate, mask_box, object_motion, shift_mask)

        if self._previous is None:
            return None
        rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
        gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)
        old = self._previous_box
        # Déplacement de l'objet lui-même (son contenu retrouvé dans l'image),
        # sinon celui du suiveur.
        motion = None
        if self._previous_gray is not None:
            motion = object_motion(cv2, np, self._previous_gray, gray,
                                   (old[0], old[1], old[0] + old[2], old[1] + old[3]),
                                   search=1.2)
        if motion is None:
            motion = ((box[0] + box[2] / 2) - (old[0] + old[2] / 2),
                      (box[1] + box[3] / 2) - (old[1] + old[3] / 2))
        dx, dy = motion
        box = (old[0] + dx, old[1] + dy, old[2], old[3])
        shifted = shift_mask(cv2, np, self._previous, dx, dy)
        # Rectangle donné au réseau : centre du suiveur, taille du dernier
        # masque (le suiveur, lui, a tendance à grandir).
        cx, cy = box[0] + box[2] / 2, box[1] + box[3] / 2
        pw, ph = old[2] * 1.12, old[3] * 1.12
        box = (cx - pw / 2, cy - ph / 2, pw, ph)
        logits, scores, (left, top, right, bottom) = self.prompter.candidates(cv2, np, rgb, box)
        masks = logits > 0.0
        x, y, w, h = box
        crop_box = (int(x - left), int(y - top), int(x + w - left), int(y + h - top))
        index = choose_candidate(np, masks, scores, previous=shifted[top:bottom, left:right],
                                 expected_area=self.reference_area,
                                 box=crop_box, min_consistency=0.2)
        if index < 0:
            return None
        full = np.zeros(frame_bgr.shape[:2], bool)
        full[top:bottom, left:right] = masks[index]
        area = int(np.count_nonzero(full))
        if not self.reference_area or not (self.reference_area / 2.5 <= area <= self.reference_area * 2.5):
            return None
        tight = mask_box(np, full)
        if tight is None:
            return None
        self._previous = full
        self._previous_gray = gray
        x0, y0, x1, y1 = tight
        refined = (float(x0), float(y0), float(x1 - x0), float(y1 - y0))
        self._previous_box = refined
        return refined


def _sam_refiner():
    try:
        from cuvio.services.segmentation_models import SamPrompter

        return _SamRefiner(SamPrompter())
    except Exception as exc:  # noqa: BLE001 - sans ONNX Runtime : suivi seul
        diagnostic_log("subject_track_sam_unavailable", level="WARNING", error=repr(exc)[-300:])
        return None


def default_cache_root() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
        return base / "Cuvio" / "AI" / "Suivi"
    return Path.home() / ".cache" / "Cuvio" / "ai" / "suivi"


def vit_model_path() -> Path:
    from cuvio.services.bundled_fonts import resource_root

    return resource_root() / "models" / VIT_FILE


def _read_exactly(stream, size: int) -> bytes:
    chunks, remaining = [], size
    while remaining > 0:
        data = stream.read(remaining)
        if not data:
            break
        chunks.append(data)
        remaining -= len(data)
    return b"".join(chunks)


class _Follower:
    """Un suiveur OpenCV avec son score de confiance (1.0 si indisponible)."""

    def __init__(self, cv2, frame, box) -> None:
        self.name = "csrt"
        self._tracker = None
        model = vit_model_path()
        if model.is_file() and hasattr(cv2, "TrackerVit_create"):
            try:
                params = cv2.TrackerVit_Params()
                params.net = str(model)
                tracker = cv2.TrackerVit_create(params)
                tracker.init(frame, box)
                self._tracker, self.name = tracker, "vit"
            except Exception as exc:  # noqa: BLE001 - repli sur CSRT
                diagnostic_log("subject_vit_unavailable", level="WARNING", error=repr(exc)[-300:])
        if self._tracker is None:
            tracker = cv2.TrackerCSRT_create()
            tracker.init(frame, box)
            self._tracker = tracker

    def update(self, frame):
        ok, box = self._tracker.update(frame)
        score = 1.0
        if self.name == "vit":
            try:
                score = float(self._tracker.getTrackingScore())
            except Exception:  # noqa: BLE001
                score = 1.0
        return bool(ok), box, score


class SubjectTrackingService:
    def __init__(self, tools: FFmpegTools | None = None, cache_root: str | Path | None = None) -> None:
        self.tools = tools or FFmpegTools.locate()
        self.cache_root = Path(cache_root) if cache_root is not None else default_cache_root()
        self._lock = threading.Lock()
        self._process: subprocess.Popen[bytes] | None = None

    def cancel(self) -> None:
        with self._lock:
            process = self._process
        if process is not None and process.poll() is None:
            try:
                process.kill()
            except OSError:
                pass

    # ------------------------------------------------------------- cache
    def cache_key(self, media: MediaAsset, start_us: int, end_us: int, ref_us: int,
                  rect: tuple[float, float, float, float], object_mode=False) -> str:
        source = Path(media.source_path)
        try:
            stat = source.stat()
            identity = f"{source.resolve()}|{stat.st_size}|{stat.st_mtime_ns}"
        except OSError:
            identity = f"{source}|missing"
        text = (f"{CACHE_VERSION}|{identity}|{start_us}|{end_us}|{ref_us}|"
                + ",".join(f"{v:.4f}" for v in rect) + {"object": "|objet", "person": "|personne",
                                                         "auto": ""}[tracking_kind(object_mode)])
        return hashlib.sha256(text.encode("utf-8")).hexdigest()[:40]

    def _path(self, key: str) -> Path:
        return self.cache_root / f"{key}.suivi.json"

    def load(self, key: str) -> SubjectTrack | None:
        try:
            return SubjectTrack.from_dict(json.loads(self._path(key).read_text(encoding="utf-8")))
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _store(self, track: SubjectTrack) -> None:
        path = self._path(track.key)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(".tmp")
            temporary.write_text(json.dumps(track.to_dict(), separators=(",", ":")), encoding="utf-8")
            os.replace(temporary, path)
        except OSError as exc:
            diagnostic_log("subject_cache_write_failed", level="WARNING", error=repr(exc))

    # ------------------------------------------------------------ décodage
    def _command(self, media: MediaAsset, start_us: int, duration_us: int,
                 hardware: bool | None = None) -> list[str]:
        source = analysis_input(media, max(TRACK_WIDTH, self._height(media)))
        return [
            self.tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
            "-ss", f"{max(0, start_us) / 1_000_000:.6f}",
            "-t", f"{max(1, duration_us) / 1_000_000:.6f}",
            *source.input_args(hardware), "-an", "-sn",
            "-vf", f"fps={TRACK_FPS},scale={TRACK_WIDTH}:{self._height(media)}:flags=area",
            "-pix_fmt", "bgr24", "-f", "rawvideo", "pipe:1",
        ]

    @staticmethod
    def _height(media: MediaAsset) -> int:
        ratio = media.height / max(1, media.width)
        return max(2, int(round(TRACK_WIDTH * ratio / 2.0)) * 2)

    def _stream(self, media, start_us, duration_us, cancel):
        """Génère (index, image) depuis ffmpeg, sans garder les images."""

        import numpy as np  # type: ignore

        height = self._height(media)
        size = TRACK_WIDTH * height * 3
        index = 0
        for hardware in (None, False):
            process = spawn_ffmpeg_process(self._command(media, start_us, duration_us, hardware))
            with self._lock:
                self._process = process
            try:
                assert process.stdout is not None
                while True:
                    if cancel.is_set():
                        raise AnalysisCancelled()
                    data = _read_exactly(process.stdout, size)
                    if len(data) < size:
                        break
                    yield index, np.frombuffer(data, dtype=np.uint8).reshape(height, TRACK_WIDTH, 3)
                    index += 1
            finally:
                self._close(process, cancel)
            # Décodage matériel refusé (aucune image) : on relance en logiciel.
            if index > 0 or not analysis_input(media, max(TRACK_WIDTH, height)).hardware:
                break
            diagnostic_log("subject_track_hardware_fallback", media=media.filename)

    def _close(self, process, cancel) -> None:
        if process.poll() is None:
            try:
                process.kill()
            except OSError:
                pass
        try:
            process.wait(timeout=3)
        except subprocess.SubprocessError:
            pass
        for stream in (process.stdout, process.stderr):
            if stream is not None:
                stream.close()
        with self._lock:
            if self._process is process:
                self._process = None
        if cancel.is_set():
            raise AnalysisCancelled()

    # ------------------------------------------------------------ suivi
    def track(
        self,
        media: MediaAsset,
        clip: TimelineClip,
        ref_source_us: int,
        rect: tuple[float, float, float, float],
        *,
        progress: Callable[[int], None] | None = None,
        cancel_event: threading.Event | None = None,
        object_mode=False,
    ) -> SubjectTrack:
        """``object_mode`` : True / « object » suit le contenu du rectangle tel
        quel (main, objet), même s'il contient un visage ; « person » : une
        personne entière ; False / « auto » : personne si un visage est dans le
        rectangle, sinon objet."""

        report = progress or (lambda _v: None)
        cancel = cancel_event or threading.Event()
        if not media.has_video or media.is_image or clip.is_freeze_frame:
            raise AnalysisError("Le suivi demande un clip vidéo.")
        if not media.is_online:
            raise AnalysisError(f"Le fichier source est introuvable : {media.filename}")
        if not self.tools.ffmpeg:
            raise AnalysisError("FFmpeg est introuvable. Relancez INSTALLER_CUVIO.bat.")
        try:
            import cv2  # type: ignore  # noqa: F401
            import numpy  # type: ignore  # noqa: F401
        except (ImportError, OSError) as exc:
            raise AnalysisError("OpenCV est indisponible : relancez INSTALLER_CUVIO.bat.") from exc
        start_us, end_us = int(clip.source_in_us), int(clip.source_out_us)
        ref_us = min(max(int(ref_source_us), start_us), max(start_us, end_us - 1))
        x, y, w, h = (min(1.0, max(0.0, float(v))) for v in rect)
        key = self.cache_key(media, start_us, end_us, ref_us, (x, y, w, h), object_mode)
        cached = self.load(key)
        if cached is not None:
            report(100)
            diagnostic_log("subject_track_cache_hit", clip_id=clip.id)
            return cached
        started = time.monotonic()
        diagnostic_log("subject_track_start", clip_id=clip.id, media=media.filename,
                       ref_us=ref_us, rect=[round(v, 3) for v in (x, y, w, h)],
                       start_us=start_us, end_us=end_us, kind=tracking_kind(object_mode))
        track = self._run(media, clip, key, start_us, end_us, ref_us, (x, y, w, h), report, cancel,
                          object_mode)
        self._store(track)
        report(100)
        diagnostic_log(
            "subject_track_complete", clip_id=clip.id, samples=len(track.samples),
            start_us=track.start_us, end_us=track.end_us, lost_before=track.lost_before,
            lost_after=track.lost_after, reason=track.reason, person=track.person,
            duration_ms=round((time.monotonic() - started) * 1000),
        )
        return track

    def _run(self, media, clip, key, start_us, end_us, ref_us, rect, report, cancel,
             object_mode=False) -> SubjectTrack:
        import cv2  # type: ignore
        import numpy as np  # type: ignore

        kind = tracking_kind(object_mode)

        height = self._height(media)
        box = (rect[0] * TRACK_WIDTH, rect[1] * height, rect[2] * TRACK_WIDTH, rect[3] * height)
        if box[2] < MIN_BOX_PX or box[3] < MIN_BOX_PX:
            raise AnalysisError("Le rectangle est trop petit : dessinez-le un peu plus grand.")
        interval = 1_000_000 / TRACK_FPS
        total = max(1, end_us - start_us)

        def sample(t_us: float, b) -> SubjectSample:
            return SubjectSample(int(t_us), b[0] / TRACK_WIDTH, b[1] / height,
                                 b[2] / TRACK_WIDTH, b[3] / height)

        reference = None
        for _i, frame in self._stream(media, ref_us, int(interval * 1.5), cancel):
            reference = frame.copy()
            break
        if reference is None:
            raise AnalysisError("Impossible de lire l’image du sujet.")
        person = False if kind == "object" else self._face_inside(cv2, reference, rect)
        # V0.12.4 : objet, main, partie du corps : MobileSAM recale le rectangle.
        refiner = _sam_refiner() if not person and kind != "person" else None
        if refiner is not None:
            tight = refiner.start(cv2, np, reference, box)
            if tight is not None and tight[2] >= MIN_BOX_PX / 2 and tight[3] >= MIN_BOX_PX / 2:
                box = tight
            else:
                refiner = None
        ibox = tuple(int(round(v)) for v in box)
        first = sample(ref_us, box)
        share = 45 if person else 90   # part du suiveur dans la progression

        lost_frames = max(2, int(round(LOST_SECONDS * TRACK_FPS)))

        def pass_run(frames, direction: int, offset_pct: tuple[int, int]):
            follower = _Follower(cv2, reference, ibox)
            reference_area = max(1.0, ibox[2] * ibox[3])
            if refiner is not None:
                refiner.start(cv2, np, reference, box)
            out: list[SubjectSample] = []
            lost = False
            reason = ""
            doubtful = 0
            for number, (t_us, frame) in enumerate(frames, start=1):
                ok, b, score = follower.update(frame)
                if refiner is not None and ok and number % refiner.every == 0:
                    refined = refiner.refine(cv2, np, frame, tuple(float(v) for v in b))
                    if refined is not None:
                        b = refined
                        ok, score = True, 1.0
                        try:
                            follower = _Follower(cv2, frame, tuple(int(round(v)) for v in b))
                        except Exception:  # noqa: BLE001 - on garde l'ancien suiveur
                            pass
                grown = max(1.0, b[2] * b[3]) / reference_area
                bad = (not ok or score < LOST_SCORE
                       or grown > MAX_GROWTH or grown < 1.0 / MAX_GROWTH
                       or b[2] < MIN_BOX_PX / 2 or b[3] < MIN_BOX_PX / 2)
                doubtful = doubtful + 1 if bad else 0
                if doubtful >= lost_frames:
                    lost, reason = True, "le sujet n’est plus reconnaissable"
                    del out[max(0, len(out) - doubtful + 1):]
                    break
                cx, cy = b[0] + b[2] / 2.0, b[1] + b[3] / 2.0
                if cx < 0 or cy < 0 or cx > TRACK_WIDTH or cy > height:
                    lost, reason = True, "le sujet est sorti du cadre"
                    break
                out.append(sample(t_us, b))
                if number % 12 == 0:
                    pct = offset_pct[0] + int(offset_pct[1] * min(1.0, abs(t_us - ref_us) / total))
                    report(min(95, pct))
            # Fin du clip pendant une série douteuse : ces images ne sont pas le sujet.
            if not lost and doubtful >= max(2, lost_frames // 4):
                lost, reason = True, "le sujet n’est plus reconnaissable"
                del out[max(0, len(out) - doubtful):]
            return out, lost, reason

        # Vers l'avant : flux continu depuis l'image du sujet.
        def forward_frames():
            for index, frame in self._stream(media, ref_us, end_us - ref_us, cancel):
                if index == 0:
                    continue
                yield ref_us + index * interval, frame

        forward, lost_after, reason_after = pass_run(forward_frames(), 1, (2, share // 2))

        # Vers l'arrière : morceaux de 8 s relus à l'envers.
        backward: list[SubjectSample] = []
        lost_before, reason_before = False, ""
        if ref_us > start_us:
            follower_frames = self._backward_frames(media, start_us, ref_us, interval, cancel)
            backward, lost_before, reason_before = pass_run(follower_frames, -1, (2 + share // 2, share // 2))
        samples = list(reversed(backward)) + [first] + forward
        focus_x, focus_y, anchored = 0.5, 0.5, False
        if person:
            faces = self._person_faces(media, clip, ref_us, rect, report, cancel, share)
            result = anchor_on_faces(samples, faces, ref_us, rect) if faces else None
            if result is not None:
                samples, focus_x, focus_y = result
                anchored = True
        samples = smooth_samples(samples)
        reasons = [r for r in (reason_before and "avant : " + reason_before,
                               reason_after and "après : " + reason_after) if r]
        return SubjectTrack(key, ref_us, tuple(samples), lost_before, lost_after,
                            " ; ".join(reasons), anchored, focus_y, focus_x)

    # ------------------------------------------------------- personnes
    @staticmethod
    def _face_inside(cv2, frame, rect) -> bool:
        """Un visage dont le centre est dans le rectangle dessiné ?"""

        try:
            from cuvio.services.face_blur_service import _Detector

            height, width = frame.shape[:2]
            detector = _Detector(cv2, width, height)
            found = detector.detect(frame, width, height, signatures=False)
        except Exception as exc:  # noqa: BLE001 - sans détecteur : suivi d'objet
            diagnostic_log("subject_face_check_failed", level="WARNING", error=repr(exc)[-300:])
            return False
        x, y, w, h = rect
        for face, _signature in found:
            if face.w >= FACE_MIN_WIDTH and x <= face.cx <= x + w and y <= face.cy <= y + h \
                    and w * FACE_MIN_RATIO <= face.w <= w * 1.2:
                return True
        return False

    def _person_faces(self, media, clip, ref_us, rect, report, cancel, share):
        """Visages (temps, cx, cy, w, h) de la personne dessinée, sur tout le clip."""

        from cuvio.services import face_blur_service

        service = face_blur_service.shared_service()

        def faces_progress(value: int) -> None:
            report(min(95, share + 2 + int(value * (93 - share) / 100)))

        try:
            analysis, _key = service.analyze(media, clip, progress=faces_progress,
                                             cancel_event=cancel)
        except AnalysisCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - l'ancrage visage est un bonus
            diagnostic_log("subject_face_analysis_failed", level="WARNING", error=repr(exc)[-300:])
            return []
        x, y, w, h = rect
        best = None
        for person in analysis.persons():
            for track in person.tracks:
                for sample in track.samples:
                    if abs(sample.time_us - ref_us) > 400_000:
                        continue
                    if not (x <= sample.cx <= x + w and y <= sample.cy <= y + h):
                        continue
                    rank = (abs(sample.time_us - ref_us) // 100_000, -sample.w)
                    if best is None or rank < best[0]:
                        best = (rank, person)
        if best is None:
            return []
        person = best[1]
        faces = sorted((s.time_us, s.cx, s.cy, s.w, s.h)
                       for track in person.tracks for s in track.samples)
        diagnostic_log("subject_person_anchor", person=person.person_id, faces=len(faces))
        return faces

    def _backward_frames(self, media, start_us, ref_us, interval, cancel):
        chunk_end = ref_us
        while chunk_end > start_us:
            chunk_start = max(start_us, chunk_end - BACK_CHUNK_US)
            frames = []
            for index, frame in self._stream(media, chunk_start, chunk_end - chunk_start, cancel):
                frames.append((chunk_start + index * interval, frame.copy()))
            # Le dernier échantillon du morceau est l'image de référence (ou proche).
            for t_us, frame in reversed(frames):
                if t_us < chunk_end - interval * 0.5:
                    yield t_us, frame
            chunk_end = chunk_start
        return


_shared: SubjectTrackingService | None = None


def shared_service() -> SubjectTrackingService:
    global _shared
    if _shared is None:
        _shared = SubjectTrackingService()
    return _shared


__all__ = ["SubjectTrackingService", "default_cache_root", "shared_service", "vit_model_path"]
