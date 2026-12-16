"""Ce que Claude regarde dans les rushs pour choisir les bons moments (V0.18.1).

- ``RushReport`` : la parole d'un rush (Whisper, temps de la source, mots), ses
  plans (pas de changement de plan à l'intérieur), et par seconde l'intérêt de
  l'image, le mouvement et les visages (analyse du montage sur la musique).
- ``JobManager`` : les longs calculs tournent dans un fil à part ; Claude reçoit
  un numéro et vient chercher l'avancement (``get_job``).
- ``contact_sheet`` : une planche d'images d'un rush, avec les temps.

Rien ici ne touche à l'interface : tout est appelable dans un fil.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

ANALYSIS_VERSION = 1
SPEECH_GAP_S = 0.7


def analysis_folder() -> Path:
    local = os.environ.get("LOCALAPPDATA")
    root = Path(local) if local else Path.home() / ".cuvio"
    return root / "Cuvio" / "Claude" / "analyses"


def _speech_cache_file(media, language: str, root: Path | None = None) -> Path | None:
    try:
        stat = os.stat(media.source_path)
    except OSError:
        return None
    key = (f"{ANALYSIS_VERSION}|{media.source_path}|{stat.st_size}|{int(stat.st_mtime)}|"
           f"{language or 'auto'}")
    return (root or analysis_folder()) / (hashlib.sha1(key.encode("utf-8")).hexdigest() + ".json")


# -- parole d'un rush -------------------------------------------------------------------


def media_project(media):
    """Un projet qui ne contient que ce média, posé entier à 0 : les temps de la
    transcription sont alors les temps de la source."""

    from cuvio.core.models.project import Project
    from cuvio.core.models.timeline import AUDIO_TRACK_FIRST
    from cuvio.engines.timeline_engine import TimelineEngine

    project = Project(name=media.filename)
    project.media[media.id] = media
    engine = TimelineEngine(project.timeline)
    track = 0 if media.has_video else AUDIO_TRACK_FIRST
    engine.insert_media(media, timeline_start_us=0, track=track)
    return project


def transcribe_media(media, *, language: str | None, service=None,
                     progress: Callable[[int, str], None] | None = None,
                     cancel: threading.Event | None = None,
                     cache_root: Path | None = None) -> dict:
    """Phrases et mots d'un rush (secondes de la source), gardés sur le disque."""

    cache = _speech_cache_file(media, language or "", cache_root)
    if cache is not None and cache.is_file():
        try:
            return json.loads(cache.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    if not media.has_audio:
        result = {"langue": None, "phrases": []}
    else:
        if service is None:
            from cuvio.services.transcription_service import TranscriptionService

            service = TranscriptionService()
        service.keep_fillers = True        # les « euh » aident à couper juste
        cues = service.transcribe_project(
            media_project(media), language=language or None,
            progress_callback=progress, cancel_event=cancel)
        sentences = []
        for cue in cues:
            sentences.append({
                "debut": round(cue.start_us / 1e6, 2), "fin": round(cue.end_us / 1e6, 2),
                "texte": cue.text,
                "mots": [[w.text, round(w.start_us / 1e6, 2), round(w.end_us / 1e6, 2)]
                         for w in cue.words],
            })
        result = {"langue": getattr(service, "last_language", "") or language,
                  "phrases": sentences}
    if cache is not None:
        try:
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass
    return result


def cached_speech(media, language: str | None, cache_root: Path | None = None) -> dict | None:
    cache = _speech_cache_file(media, language or "", cache_root)
    if cache is None or not cache.is_file():
        return None
    try:
        return json.loads(cache.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


# -- résumé pour Claude ----------------------------------------------------------------


def per_second(values: list[float], fps: float, duration_s: float) -> list[float]:
    """Moyenne par seconde d'une courbe échantillonnée à ``fps``."""

    if not values:
        return []
    data = np.asarray(values, dtype=np.float32)
    seconds = max(1, int(np.ceil(duration_s)))
    out = []
    for second in range(seconds):
        a = int(second * fps)
        b = max(a + 1, int((second + 1) * fps))
        chunk = data[a:b]
        out.append(float(chunk.mean()) if chunk.size else 0.0)
    return out


def digits(values: list[float]) -> str:
    """0..1 → une chaîne de chiffres 0..9, un par seconde (lisible et compacte)."""

    if not values:
        return ""
    data = np.asarray(values, dtype=np.float32)
    top = float(np.percentile(data, 98)) or 1.0
    scaled = np.clip(np.round(data / top * 9), 0, 9).astype(int)
    return "".join(str(int(v)) for v in scaled)


def speech_seconds(speech: dict | None, duration_s: float) -> str:
    """« 1 » pour chaque seconde où l'on parle, « 0 » sinon."""

    seconds = max(1, int(np.ceil(duration_s)))
    marks = np.zeros(seconds, dtype=int)
    for sentence in (speech or {}).get("phrases", []):
        words = sentence.get("mots") or [[sentence["texte"], sentence["debut"], sentence["fin"]]]
        for _text, start, end in words:
            a, b = int(start), int(np.ceil(end))
            marks[max(0, a):min(seconds, max(a + 1, b))] = 1
    return "".join(str(int(v)) for v in marks)


def pauses(speech: dict | None, min_gap_s: float = SPEECH_GAP_S) -> list[list[float]]:
    """Silences de plus de ``min_gap_s`` entre deux mots (à couper en priorité)."""

    words = [w for s in (speech or {}).get("phrases", [])
             for w in (s.get("mots") or [[s.get("texte", ""), s["debut"], s["fin"]]])]
    gaps = []
    for (_, _, end), (_, start, _) in zip(words, words[1:]):
        if start - end >= min_gap_s:
            gaps.append([round(end, 2), round(start, 2)])
    return gaps


def best_moments(interest: list[float], faces: list[float], speaking: str, *,
                 count: int = 8, length_s: int = 5) -> list[dict]:
    """Fenêtres de ``length_s`` secondes les plus intéressantes (image, visage,
    parole), sans chevauchement."""

    n = len(interest)
    if n == 0:
        return []
    length_s = max(1, min(length_s, n))
    score = np.asarray(interest, dtype=np.float32)
    if faces:
        score = score + 0.5 * np.asarray(faces[:n] + [0.0] * (n - len(faces[:n])), dtype=np.float32)
    if speaking:
        talk = np.asarray([int(c) for c in speaking[:n]] + [0] * max(0, n - len(speaking)), dtype=np.float32)
        score = score + 0.3 * talk
    window = np.convolve(score, np.ones(length_s) / length_s, mode="valid")
    chosen: list[int] = []
    for index in np.argsort(-window):
        if len(chosen) >= count:
            break
        if all(abs(int(index) - other) >= length_s for other in chosen):
            chosen.append(int(index))
    return [{"debut": float(i), "fin": float(i + length_s), "score": round(float(window[i]), 2)}
            for i in sorted(chosen)]


@dataclass
class RushReport:
    media_id: str
    name: str
    duration_s: float
    shots: list[list[float]] = field(default_factory=list)
    interest: list[float] = field(default_factory=list)
    motion: list[float] = field(default_factory=list)
    faces: list[float] = field(default_factory=list)
    speech: dict | None = None
    visual_done: bool = False
    # V0.18.2 : volume du son par seconde (rires, cris, applaudissements).
    loudness: list[float] = field(default_factory=list)

    def summary(self, start: float | None = None, end: float | None = None, *,
                words: bool = False) -> dict:
        lo = max(0.0, float(start or 0.0))
        hi = min(self.duration_s, float(end if end is not None else self.duration_s))
        a, b = int(lo), int(np.ceil(hi))
        speaking = speech_seconds(self.speech, self.duration_s) if self.speech else ""
        data: dict = {"media_id": self.media_id, "nom": self.name,
                      "duree": round(self.duration_s, 2)}
        if start is not None or end is not None:
            data["intervalle"] = [round(lo, 2), round(hi, 2)]
        if self.visual_done:
            data["plans"] = [[round(s, 2), round(e, 2)] for s, e in self.shots if e > lo and s < hi]
            data["par_seconde"] = {
                "note": "un chiffre par seconde depuis 'intervalle' (ou 0) : 0 faible, 9 fort",
                "interet_image": digits(self.interest)[a:b],
                "mouvement": digits(self.motion)[a:b],
                "visages": digits(self.faces)[a:b] if any(self.faces) else "",
            }
            if self.loudness:
                data["par_seconde"]["volume"] = digits(self.loudness)[a:b]
                data["pics_de_son"] = [p for p in loud_peaks(self.loudness) if lo <= p < hi]
        else:
            data["image"] = "pas encore analysée (analyze_rushes)"
        if self.speech is not None:
            phrases = []
            for sentence in self.speech.get("phrases", []):
                if sentence["fin"] <= lo or sentence["debut"] >= hi:
                    continue
                item = {"debut": sentence["debut"], "fin": sentence["fin"], "texte": sentence["texte"]}
                if words:
                    item["mots"] = sentence.get("mots", [])
                phrases.append(item)
            data["langue"] = self.speech.get("langue")
            data["parole"] = phrases
            data["silences"] = [g for g in pauses(self.speech) if g[1] > lo and g[0] < hi]
            if "par_seconde" in data:
                data["par_seconde"]["parle"] = speaking[a:b]
        else:
            data["parole"] = "pas encore transcrite (analyze_rushes avec transcribe=true)"
        if self.visual_done:
            data["meilleurs_moments"] = [
                {**m, "fin": round(min(m["fin"], self.duration_s), 2)}
                for m in best_moments(self.interest, self.faces, speaking)
                if m["fin"] > lo and m["debut"] < hi]
        return data


def audio_loudness(ffmpeg: str, path: str, duration_s: float, rate: int = 8000) -> list[float]:
    """Volume (RMS) par seconde, entre 0 et 1, d'après le son du fichier."""

    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        done = subprocess.run(
            [ffmpeg, "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", str(rate),
             "-f", "s16le", "-"], capture_output=True, timeout=300, creationflags=flags)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if done.returncode != 0 or not done.stdout:
        return []
    samples = np.frombuffer(done.stdout, dtype=np.int16).astype(np.float32) / 32768.0
    seconds = max(1, int(np.ceil(duration_s)))
    values = []
    for second in range(seconds):
        chunk = samples[second * rate:(second + 1) * rate]
        values.append(float(np.sqrt(np.mean(chunk * chunk))) if chunk.size else 0.0)
    return values


def loud_peaks(values: list[float], *, count: int = 8) -> list[int]:
    """Secondes nettement plus fortes que le reste du rush (rire, cri, chute)."""

    if len(values) < 3:
        return []
    data = np.asarray(values, dtype=np.float32)
    threshold = max(float(np.median(data)) * 1.8, float(np.percentile(data, 90)))
    peaks = [i for i in range(len(data)) if data[i] >= threshold and data[i] > 0.02
             and data[i] == data[max(0, i - 1):i + 2].max()]
    peaks.sort(key=lambda i: -data[i])
    return sorted(peaks[:count])


def visual_report(media, *, ffmpeg: str, cancel: Callable[[], bool] | None = None) -> RushReport:
    from cuvio.services.music_edit import analyze_rush

    rush = analyze_rush(media, ffmpeg=ffmpeg, cancel=cancel)
    duration = media.duration_us / 1e6
    loudness = audio_loudness(ffmpeg, media.source_path, duration) if media.has_audio else []
    return RushReport(
        media.id, media.filename, duration,
        shots=[[float(a), float(b)] for a, b in rush.segments],
        interest=per_second(rush.interest, rush.fps, duration),
        motion=per_second(rush.motion, rush.fps, duration),
        faces=per_second(rush.faces, rush.fps, duration),
        visual_done=True,
        loudness=loudness,
    )


# -- longs calculs ----------------------------------------------------------------------


@dataclass
class Job:
    id: str
    kind: str
    label: str
    status: str = "en_cours"          # en_cours | fini | echec | annule
    progress: int = 0
    message: str = ""
    result: dict = field(default_factory=dict)
    started: float = field(default_factory=time.monotonic)
    done: threading.Event = field(default_factory=threading.Event)
    cancel: threading.Event = field(default_factory=threading.Event)
    on_cancel: Callable[[], None] | None = None     # V0.18.3 : arrête le contrôleur suivi

    def to_dict(self) -> dict:
        data = {"job_id": self.id, "type": self.kind, "titre": self.label,
                "etat": self.status, "progression": self.progress,
                "secondes": round(time.monotonic() - self.started, 1)}
        if self.message:
            data["message"] = self.message
        if self.result:
            data["resultat"] = self.result
        return data


class JobManager:
    def __init__(self) -> None:
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()

    def start(self, kind: str, label: str, work: Callable[[Job], dict | None]) -> Job:
        job = Job(uuid.uuid4().hex[:8], kind, label)
        with self._lock:
            self._jobs[job.id] = job

        def run() -> None:
            try:
                result = work(job)
            except Exception as exc:  # noqa: BLE001 - l'erreur est rendue à Claude
                job.status = "annule" if job.cancel.is_set() else "echec"
                job.message = str(exc) or exc.__class__.__name__
            else:
                if job.status == "en_cours":
                    job.status = "annule" if job.cancel.is_set() else "fini"
                    job.progress = 100
                if result:
                    job.result = result
            finally:
                job.done.set()

        threading.Thread(target=run, name=f"claude-{kind}", daemon=True).start()
        return job

    def external(self, kind: str, label: str) -> Job:
        """Un calcul lancé ailleurs (fenêtre, contrôleur) que l'on suit par signaux."""

        job = Job(uuid.uuid4().hex[:8], kind, label)
        with self._lock:
            self._jobs[job.id] = job
        return job

    def finish(self, job: Job, status: str = "fini", message: str = "",
               result: dict | None = None) -> None:
        job.status = status
        if status == "fini":
            job.progress = 100
        if message:
            job.message = message
        if result:
            job.result = result
        job.done.set()

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(str(job_id))

    def all(self) -> list[Job]:
        with self._lock:
            return list(self._jobs.values())


# -- planche d'images -------------------------------------------------------------------


def grab_frame(ffmpeg: str, path: str, time_s: float, width: int, *,
               low_priority: bool = False) -> np.ndarray | None:
    probe = [ffmpeg, "-v", "error", "-ss", f"{max(0.0, time_s):.3f}", "-i", str(path),
             "-frames:v", "1", "-vf", f"scale={width}:-2", "-f", "image2pipe",
             "-vcodec", "png", "-"]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if low_priority:
        # V0.19.5 : vue des angles pendant la lecture : la lecture passe d'abord
        flags |= getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
        probe[1:1] = ["-threads", "1"]
    try:
        done = subprocess.run(probe, capture_output=True, timeout=30, creationflags=flags)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode != 0 or not done.stdout:
        return None
    import cv2

    image = cv2.imdecode(np.frombuffer(done.stdout, np.uint8), cv2.IMREAD_COLOR)
    return image


def contact_sheet(ffmpeg: str, path: str, times: list[float], *, width: int = 320,
                  columns: int = 4) -> bytes:
    """Planche PNG des images aux temps donnés, chacune avec son temps écrit."""

    import cv2

    frames = []
    for value in times:
        image = grab_frame(ffmpeg, path, value, width)
        if image is None:
            image = np.zeros((max(2, width * 9 // 16), width, 3), np.uint8)
        frames.append((value, image))
    height = max(image.shape[0] for _, image in frames)
    tiles = []
    for value, image in frames:
        tile = np.zeros((height, width, 3), np.uint8)
        tile[: image.shape[0], : image.shape[1]] = image[:height, :width]
        label = f"{int(value // 60)}:{value % 60:05.2f}"
        cv2.rectangle(tile, (0, 0), (8 + 11 * len(label), 22), (0, 0, 0), -1)
        cv2.putText(tile, label, (4, 16), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1,
                    cv2.LINE_AA)
        tiles.append(tile)
    columns = max(1, min(columns, len(tiles)))
    while len(tiles) % columns:
        tiles.append(np.zeros((height, width, 3), np.uint8))
    rows = [np.hstack(tiles[i:i + columns]) for i in range(0, len(tiles), columns)]
    ok, png = cv2.imencode(".png", np.vstack(rows))
    if not ok:
        raise OSError("Planche d'images non créée.")
    return png.tobytes()


def sheet_times(duration_s: float, *, count: int = 8, start: float | None = None,
                end: float | None = None) -> list[float]:
    lo = max(0.0, float(start or 0.0))
    hi = min(duration_s, float(end if end is not None else duration_s))
    hi = max(lo, hi - 0.05)
    count = max(1, min(24, int(count)))
    if count == 1:
        return [round((lo + hi) / 2, 2)]
    step = (hi - lo) / count
    return [round(lo + step * (i + 0.5), 2) for i in range(count)]
