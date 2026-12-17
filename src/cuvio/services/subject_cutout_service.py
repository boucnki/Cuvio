"""Détourage de personne : analyse et filtres de rendu (V0.12.0).

Analyse : le passage source du clip (plus 1 s de chaque côté) est décodé une
fois en petit (960 px, le proxy d'aperçu quand il existe), chaque image passe
dans le réseau de détourage (``engines.ai.segmentation``) et le masque est
écrit dans une petite vidéo grise rangée dans le cache, avec sa description.

Rendu (lecteur et export, mêmes filtres) : la vidéo des masques est lue dans
le graphe par ``movie``, calée sur les horodatages de la source, mise à la
taille de l'image par ``scale=rw:rh`` et posée en transparence
(``alphamerge``).  Selon le mode du clip, le fond est ensuite flouté, remplacé
par une couleur, ou laissé transparent (les pistes du dessous se voient).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

from cuvio.core.exceptions import AnalysisCancelled, AnalysisError
from cuvio.core.models import MediaAsset, TimelineClip
from cuvio.engines.ai.segmentation import (
    MASK_LONG_SIDE,
    SLOT_SHIFT,
    SUBJECT_MODES,
    blur_radius_divisor,
    colour_lut,
    mask_size,
    slot_of,
    slot_rate,
    softness_sigma,
)
from cuvio.infrastructure.ffmpeg_tools import FFmpegTools, spawn_ffmpeg_process
from cuvio.services.analysis_source import analysis_input
from cuvio.services.diagnostic_service import diagnostic_log

RANGE_MARGIN_US = 1_000_000
BLUR_SIDE = 270
CACHE_VERSION = "cutdeck-detourage-v2"
# Masques des versions précédentes, toujours lisibles (clips déjà détourés).
READABLE_VERSIONS = {"cutdeck-detourage-v1", CACHE_VERSION}
_SHOWINFO = re.compile(rb"n:\s*(\d+)\s+pts:\s*-?\d+\s+pts_time:(-?[0-9.]+)")

# Clips montrés sans détourage dans le lecteur seulement (« voir l'original »).
PREVIEW_BYPASS: set[str] = set()
_warned_missing: set[str] = set()
_meta_memory: dict[str, dict] = {}
_meta_lock = threading.Lock()


def default_cache_root() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
        return base / "Cuvio" / "AI" / "Detourage"
    return Path.home() / ".cache" / "Cuvio" / "ai" / "detourage"


def model_path(name: str) -> Path:
    from cuvio.services.bundled_fonts import resource_root

    return resource_root() / "models" / name


def analysis_range(clip: TimelineClip, media: MediaAsset) -> tuple[int, int]:
    start = max(0, int(clip.source_in_us) - RANGE_MARGIN_US)
    end = int(clip.source_out_us) + RANGE_MARGIN_US
    if media.duration_us > 0:
        end = min(end, int(media.duration_us))
    return start, max(start + 1, end)


def _escape_filter_path(value: str) -> str:
    normalized = str(value).replace("\\", "/")
    return normalized.replace(":", "\\:").replace("'", "\\'\\''")


def _read_exactly(stream, size: int) -> bytes:
    buffer = bytearray()
    while len(buffer) < size:
        chunk = stream.read(size - len(buffer))
        if not chunk:
            break
        buffer.extend(chunk)
    return bytes(buffer)


class SubjectCutoutService:
    def __init__(self, tools: FFmpegTools | None = None,
                 cache_root: str | Path | None = None) -> None:
        self.tools = tools or FFmpegTools.locate()
        self.cache_root = Path(cache_root) if cache_root is not None else default_cache_root()
        self._process_lock = threading.Lock()
        self._processes: list[subprocess.Popen[bytes]] = []

    # ------------------------------------------------------------- cache
    def cache_key(self, media: MediaAsset, start_us: int, end_us: int,
                  fast: bool = False, target: dict | None = None) -> str:
        source = Path(media.source_path).resolve()
        try:
            stat = source.stat()
            identity = f"{source}|{stat.st_size}|{stat.st_mtime_ns}"
        except OSError:
            identity = f"{source}|missing"
        signature = f"{CACHE_VERSION}|{identity}|{int(start_us)}|{int(end_us)}"
        if fast:
            signature += "|rapide"
        if target:
            rect = ",".join(f"{float(v):.4f}" for v in target["rect"])
            signature += f"|objet|{int(target['ref_us'])}|{rect}"
        return hashlib.sha256(signature.encode("utf-8")).hexdigest()[:40]

    def mask_path(self, key: str) -> Path:
        return self.cache_root / f"{key}.masque.mkv"

    def meta_path(self, key: str) -> Path:
        return self.cache_root / f"{key}.json"

    def load_meta(self, key: str) -> dict | None:
        if not key:
            return None
        path = self.meta_path(key)
        with _meta_lock:
            cached = _meta_memory.get(str(path))
        if cached is not None:
            return cached
        try:
            meta = json.loads(path.read_text(encoding="utf-8"))
            if meta.get("cache_version") not in READABLE_VERSIONS:
                return None
            if not self.mask_path(key).is_file():
                return None
        except (OSError, ValueError):
            return None
        with _meta_lock:
            _meta_memory[str(path)] = meta
        return meta

    def has_analysis(self, key: str) -> bool:
        return self.load_meta(key) is not None

    # ---------------------------------------------------------- analysis
    def analyze(
        self,
        media: MediaAsset,
        clip: TimelineClip,
        *,
        progress: Callable[[int], None] | None = None,
        cancel_event: threading.Event | None = None,
        fast: bool = False,
        target: dict | None = None,
    ) -> tuple[str, dict]:
        """``target`` (V0.12.3) : objet ou zone choisis à la main,
        ``{"rect": (x, y, w, h) normalisés dans l'image source, "ref_us": temps source}``."""

        report = progress or (lambda _value: None)
        cancelled = cancel_event or threading.Event()
        if not media.has_video or media.is_image or clip.is_freeze_frame:
            raise AnalysisError("Le détourage demande un clip vidéo.")
        if not media.is_online:
            raise AnalysisError(f"Le fichier source est introuvable : {media.filename}")
        if not self.tools.ffmpeg:
            raise AnalysisError("FFmpeg est introuvable. Relancez INSTALLER_CUVIO.bat.")
        start_us, end_us = analysis_range(clip, media)
        key = self.cache_key(media, start_us, end_us, fast, target)
        meta = self.load_meta(key)
        if meta is not None:
            report(100)
            diagnostic_log("subject_cutout_cache_hit", clip_id=clip.id, frames=meta.get("frames"))
            return key, meta
        try:
            import cv2  # type: ignore
            import numpy  # type: ignore  # noqa: F401
        except (ImportError, OSError) as exc:
            raise AnalysisError("OpenCV est indisponible : relancez INSTALLER_CUVIO.bat.") from exc
        width, height = mask_size(media.width or 16, media.height or 9)
        if target:
            track = self._track_object(media, clip, target, report, cancelled)
            outer = report
            report = lambda value: outer(30 + round(value * 0.7))  # noqa: E731
        try:
            from cuvio.services.segmentation_models import SamObjectSegmenter, open_segmenter

            if target:
                segmenter = SamObjectSegmenter(width, height, track)
            else:
                segmenter = open_segmenter(width, height, fast=fast)
        except Exception as exc:  # noqa: BLE001 - aucun réseau lisible
            diagnostic_log("subject_cutout_model_error", level="ERROR", error=repr(exc))
            raise AnalysisError("Le modèle de détourage est introuvable ou illisible "
                                "(dossier resources/models).") from exc
        started = time.monotonic()
        card = self._card_path(media)
        source = analysis_input(media, MASK_LONG_SIDE)
        diagnostic_log("subject_cutout_start", clip_id=clip.id, media=media.filename,
                       start_us=start_us, end_us=end_us, model=segmenter.name,
                       device=segmenter.device, input=list(segmenter.input_size),
                       decode=("carte " + card[0]) if card and not source.proxy
                       else ("proxy" if source.proxy else "processeur"))
        attempts = []
        if card is not None and not source.proxy:
            attempts.append(("card", card))
        attempts.append(("plain", source.hardware))
        if source.hardware:
            attempts.append(("plain", False))
        meta = None
        for index, (kind, option) in enumerate(attempts):
            try:
                meta = self._run(media, source, start_us, end_us, key, segmenter,
                                 card=option if kind == "card" else None,
                                 hardware=bool(option) if kind == "plain" else False,
                                 progress=report, cancel_event=cancelled)
                break
            except AnalysisError as exc:
                if cancelled.is_set() or index == len(attempts) - 1:
                    raise
                diagnostic_log("subject_cutout_decode_fallback", level="WARNING",
                               clip_id=clip.id, kind=kind, error=str(exc)[:300])
        assert meta is not None
        meta["model"] = segmenter.name
        meta["device"] = segmenter.device
        meta["duration_ms"] = round((time.monotonic() - started) * 1000)
        target = self.meta_path(key)
        temporary = target.with_suffix(".tmp")
        temporary.write_text(json.dumps(meta), encoding="utf-8")
        os.replace(temporary, target)
        with _meta_lock:
            _meta_memory[str(target)] = meta
        report(100)
        diagnostic_log("subject_cutout_complete", clip_id=clip.id, **{
            k: meta.get(k) for k in ("frames", "slots", "rate", "width", "height", "duration_ms",
                                     "subject_percent", "model", "device", "fps",
                                     "network_ms", "warm_up_ms", "decode_wait_ms")})
        return key, meta

    def _track_object(self, media, clip, target, report, cancelled):
        """Rectangle suivi image par image (suiveur du « Suivi de sujet »)."""

        from cuvio.services.subject_tracking_service import shared_service as tracking

        rect = tuple(float(v) for v in target["rect"])
        try:
            track = tracking().track(
                media, clip, int(target["ref_us"]), rect,
                progress=lambda value: report(round(value * 0.3)),
                cancel_event=cancelled, object_mode=True,
            )
        except AnalysisCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - rectangle fixe en secours
            diagnostic_log("subject_cutout_track_failed", level="WARNING", error=repr(exc))
            track = None

        def box_at(time_us: int):
            if track is None or not track.samples:
                return rect
            sample = track.box_at(time_us)
            return (sample.x, sample.y, sample.w, sample.h)

        return box_at

    def _card_path(self, media: MediaAsset):
        """(voie, écriture) si la carte graphique peut lire et réduire ce fichier."""

        try:
            from cuvio.engines.render_plan import hdr_to_sdr_filters
            from cuvio.services.hardware_profile import current_profile

            profile = current_profile(self.tools.ffmpeg)
        except Exception:  # noqa: BLE001
            return None
        if profile is None or not profile.scale_backend:
            return None
        codec = str(media.video_codec or "").casefold()
        if (codec not in set(profile.scale_codecs) and codec != "unknown") \
                or media.rotation or media.has_alpha or hdr_to_sdr_filters(media):
            return None
        return profile.scale_backend, profile.scale_template

    def _decode_command(self, media, source, start_us, end_us, width, height, *, card,
                        hardware) -> list[str]:
        command = [self.tools.ffmpeg, "-hide_banner", "-loglevel", "info", "-nostdin"]
        span = ["-ss", f"{start_us / 1_000_000:.6f}", "-t", f"{(end_us - start_us) / 1_000_000:.6f}"]
        if card is not None:
            from cuvio.services.hardware_profile import hwaccel_arguments, scale_chain

            backend, template = card
            command += [*hwaccel_arguments(backend), *span, "-i", str(media.source_path)]
            chain = scale_chain(backend, width, height, template) + ",format=rgb24"
        else:
            command += [*span, *source.input_args(hardware)]
            chain = f"scale={width}:{height}:flags=area,format=rgb24"
        return command + ["-an", "-sn", "-vf", chain + ",showinfo",
                          "-fps_mode", "passthrough", "-pix_fmt", "rgb24", "-f", "rawvideo",
                          "pipe:1"]

    def _run(self, media, source, start_us, end_us, key, segmenter, *, card, hardware,
             progress, cancel_event) -> dict:
        import queue

        import cv2  # type: ignore
        import numpy as np  # type: ignore

        width, height = mask_size(media.width or 16, media.height or 9)
        rate = slot_rate(media.fps)
        decode = self._decode_command(media, source, start_us, end_us, width, height,
                                      card=card, hardware=hardware)
        self.cache_root.mkdir(parents=True, exist_ok=True)
        final = self.mask_path(key)
        partial = final.with_name(final.stem + ".part.mkv")
        encode = [self.tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                  "-f", "rawvideo", "-pix_fmt", "gray", "-s", f"{width}x{height}",
                  "-r", str(rate), "-i", "pipe:0",
                  "-c:v", "libx264", "-preset", "veryfast", "-crf", "14",
                  "-g", str(rate), "-pix_fmt", "yuvj420p", str(partial)]
        try:
            decoder = spawn_ffmpeg_process(decode)
            encoder = spawn_ffmpeg_process(encode, stdout=subprocess.DEVNULL,
                                           stdin=subprocess.PIPE)
        except OSError as exc:
            raise AnalysisError(f"Impossible de lancer le détourage : {exc}") from exc
        with self._process_lock:
            self._processes = [decoder, encoder]
        times: dict[int, float] = {}
        tail: list[bytes] = []
        frame_bytes = width * height * 3
        # Lecture et écriture dans leurs propres fils : le décodage, le réseau
        # et l'encodage des masques travaillent en même temps.
        frames: queue.Queue = queue.Queue(maxsize=8)
        outgoing: queue.Queue = queue.Queue(maxsize=16)
        write_error: list[BaseException] = []

        def drain() -> None:
            assert decoder.stderr is not None
            for line in iter(decoder.stderr.readline, b""):
                match = _SHOWINFO.search(line)
                if match:
                    times[int(match.group(1))] = float(match.group(2))
                else:
                    tail.append(line)
                    del tail[:-20]

        def read_frames() -> None:
            assert decoder.stdout is not None
            try:
                while not cancel_event.is_set():
                    data = _read_exactly(decoder.stdout, frame_bytes)
                    if len(data) < frame_bytes:
                        break
                    frames.put(data)
            except (OSError, ValueError):
                pass
            frames.put(None)

        def write_masks() -> None:
            assert encoder.stdin is not None
            while True:
                item = outgoing.get()
                if item is None:
                    return
                data, slots = item
                if write_error:
                    continue
                try:
                    for _ in range(slots):
                        encoder.stdin.write(data)
                except (OSError, ValueError) as exc:
                    write_error.append(exc)

        threads = [threading.Thread(target=target, daemon=True)
                   for target in (drain, read_frames, write_masks)]
        for thread in threads:
            thread.start()
        duration_s = max(1e-6, (end_us - start_us) / 1_000_000)
        count = 0
        written = 0           # cases écrites
        pending: tuple[int, bytes] | None = None
        previous_low = None
        coverage = 0.0
        last_time = 0.0
        step = 1.0 / 30.0
        network_s = 0.0
        wait_s = 0.0
        warm_up_ms = 0.0
        loop_started = time.monotonic()

        def write(data: bytes, slots: int) -> None:
            nonlocal written
            if slots > 0:
                outgoing.put((data, slots))
                written += slots

        try:
            while True:
                if cancel_event.is_set():
                    raise AnalysisCancelled()
                waited = time.perf_counter()
                try:
                    data = frames.get(timeout=0.5)
                except queue.Empty:
                    wait_s += time.perf_counter() - waited
                    continue
                wait_s += time.perf_counter() - waited
                if data is None:
                    break
                rgb = np.frombuffer(data, dtype=np.uint8).reshape(height, width, 3)
                if count == 0:
                    warm_up_ms = segmenter.warm_up(cv2, np, rgb)
                # Temps de l'image (showinfo arrive parfois un peu après).
                for _ in range(50):
                    if count in times or decoder.poll() is not None:
                        break
                    time.sleep(0.002)
                if count in times:
                    if count:
                        step = max(1e-4, (times[count] - last_time))
                    last_time = times[count]
                else:
                    last_time += step
                tick = time.perf_counter()
                if hasattr(segmenter, "box_at"):
                    mask, previous_low = segmenter.mask(
                        cv2, np, rgb, previous_low,
                        time_us=int(start_us + round(last_time * 1_000_000)))
                else:
                    mask, previous_low = segmenter.mask(cv2, np, rgb, previous_low)
                network_s += time.perf_counter() - tick
                coverage += float(mask.mean()) / 255.0
                slot = slot_of(last_time, rate)
                payload = mask.tobytes()
                if pending is None:
                    pending = (0, payload)   # la première image couvre aussi le début
                    if slot > 0:
                        write(payload, slot)
                        pending = (slot, payload)
                elif slot <= pending[0]:
                    pending = (pending[0], payload)
                else:
                    write(pending[1], slot - pending[0])
                    pending = (slot, payload)
                count += 1
                progress(min(97, 2 + round(last_time / duration_s * 95)))
            if pending is not None:
                write(pending[1], max(1, rate // 2))  # un peu au-delà de la fin
            outgoing.put(None)
            threads[2].join()
            code = decoder.wait(timeout=15)
            if cancel_event.is_set():
                raise AnalysisCancelled()
            if code != 0 or count == 0:
                detail = b"".join(tail).decode("utf-8", "replace").strip().splitlines()
                raise AnalysisError("Impossible de lire la vidéo : "
                                    + (detail[-1] if detail else "décodage impossible"))
            if write_error:
                raise AnalysisError(f"Impossible d’écrire les masques : {write_error[0]}")
            assert encoder.stdin is not None
            encoder.stdin.close()
            if encoder.wait(timeout=60) != 0:
                raise AnalysisError("Impossible d’écrire les masques du détourage.")
            os.replace(partial, final)
        except (BrokenPipeError, OSError) as exc:
            if cancel_event.is_set():
                raise AnalysisCancelled() from exc
            raise AnalysisError(f"Détourage interrompu : {exc}") from exc
        finally:
            for process in (decoder, encoder):
                if process.poll() is None:
                    try:
                        process.kill()
                        process.wait(timeout=2)
                    except (OSError, subprocess.SubprocessError):
                        pass
            outgoing.put(None)
            while True:  # débloque le fil de lecture s'il attend une place
                try:
                    frames.get_nowait()
                except queue.Empty:
                    break
            for thread in threads:
                thread.join(timeout=2)
            for stream in (decoder.stdout, decoder.stderr, encoder.stdin):
                try:
                    if stream is not None:
                        stream.close()
                except OSError:
                    pass
            with self._process_lock:
                self._processes = []
            try:
                partial.unlink(missing_ok=True)
            except OSError:
                pass
        elapsed = max(1e-6, time.monotonic() - loop_started)
        return {
            "cache_version": CACHE_VERSION,
            "start_us": int(start_us),
            "end_us": int(end_us),
            "rate": int(rate),
            "width": int(width),
            "height": int(height),
            "frames": int(count),
            "slots": int(written),
            "subject_percent": round(100.0 * coverage / max(1, count), 1),
            "fps": round(count / elapsed, 1),
            "network_ms": round(1000 * network_s / max(1, count), 1),
            "warm_up_ms": round(warm_up_ms),
            "decode_wait_ms": round(1000 * wait_s / max(1, count), 1),
            "decode": f"carte {card[0]}" if card else ("proxy" if source.proxy else
                                                       ("matériel" if hardware else "processeur")),
        }

    def cancel(self) -> None:
        with self._process_lock:
            processes = list(self._processes)
        for process in processes:
            if process.poll() is None:
                try:
                    process.terminate()
                except OSError:
                    pass

    # ------------------------------------------------------------ render
    def cutout_head(self, graph: list[str], head: str, clip: TimelineClip,
                    media: MediaAsset, *, seek_start_us: int, name: str,
                    limit_size: tuple[int, int] | None = None) -> str:
        """Ajoute au graphe le détourage du clip ; renvoie la nouvelle tête de chaîne.

        ``head`` : étiquette d'entrée (``[x]``), suivie éventuellement de
        filtres terminés par une virgule. Les images doivent porter les temps
        de la source moins ``seek_start_us``. ``limit_size`` (lecteur) : l'image
        est d'abord réduite à cette taille au plus (le flou et le masque sont
        proportionnels à l'image : même résultat, 4 fois moins de calcul).
        """

        mode = clip.subject_mode
        # « original » : fond inchangé (masques gardés pour un titre derrière).
        if mode not in SUBJECT_MODES or mode == "original" or media.is_image \
                or clip.is_freeze_frame:
            return head
        meta = self.load_meta(clip.subject_key)
        if meta is None:
            path = str(self.meta_path(clip.subject_key))
            if path not in _warned_missing:
                _warned_missing.add(path)
                diagnostic_log("subject_cutout_missing", level="WARNING", clip_id=clip.id)
            return head
        rate = int(meta.get("rate") or 60)
        offset = (int(seek_start_us) - int(meta.get("start_us", 0))) / 1_000_000
        shift = offset + SLOT_SHIFT / rate
        seek_point = max(0.0, offset - 1.0)
        mask_file = _escape_filter_path(str(self.mask_path(clip.subject_key)))
        n = "sc" + re.sub(r"[^A-Za-z0-9]", "", str(name))[:24]
        soft = softness_sigma(clip.subject_softness, int(meta.get("width") or MASK_LONG_SIDE))
        if limit_size is not None:
            lw, lh = (max(2, int(v)) for v in limit_size)
            head += (f"scale=w='min(iw,{lw})':h='min(ih,{lh})':"
                     "force_original_aspect_ratio=decrease:force_divisible_by=2:flags=bilinear,")
        graph.append(f"{head}split=2[{n}v][{n}r]")
        graph.append(
            f"movie=filename='{mask_file}':seek_point={seek_point:.6f}:dec_threads=2,"
            f"setpts=PTS-({shift:.6f})/TB,format=gray"
            + (f",gblur=sigma={soft}" if soft > 0 else "")
            + f"[{n}m0]"
        )
        graph.append(f"[{n}m0][{n}r]scale=w=rw:h=rh:flags=bilinear,format=gray[{n}m]")
        if mode == "transparent":
            graph.append(f"[{n}v][{n}m]alphamerge,format=yuva420p[{n}o]")
            return f"[{n}o]"
        graph.append(f"[{n}v][{n}m]alphamerge,format=yuva444p,split=2[{n}f][{n}b]")
        if mode == "couleur":
            graph.append(f"[{n}b]format=gbrp,{colour_lut(clip.subject_color)}[{n}g]")
            graph.append(f"[{n}g][{n}f]overlay=format=gbrp,format=yuv444p[{n}o]")
        else:
            divisor = blur_radius_divisor(clip.subject_blur)
            radius = f"'max(1,min(w,h)/{divisor})'"
            chroma = f"'max(1,min(cw,ch)/{divisor})'"
            # Flou calculé sur une petite image (petit côté 270 px) puis
            # agrandi : même flou dans le lecteur et à l'export, et 4K bon
            # marché.
            graph.append(f"[{n}b]format=yuv420p,split=2[{n}b1][{n}b2]")
            graph.append(
                f"[{n}b1]scale=w='if(gt(iw,ih),-2,{BLUR_SIDE})':h='if(gt(iw,ih),{BLUR_SIDE},-2)':"
                "flags=area,"
                f"boxblur=luma_radius={radius}:luma_power=2:"
                f"chroma_radius={chroma}:chroma_power=2[{n}s]"
            )
            graph.append(f"[{n}s][{n}b2]scale=w=rw:h=rh:flags=bicubic[{n}g]")
            graph.append(f"[{n}g][{n}f]overlay=format=yuv444,format=yuv444p[{n}o]")
        return f"[{n}o]"


_SHARED: SubjectCutoutService | None = None


def shared_service() -> SubjectCutoutService:
    global _SHARED
    if _SHARED is None:
        _SHARED = SubjectCutoutService()
    return _SHARED


def subject_cutout_head(graph: list[str], head: str, clip: TimelineClip, media: MediaAsset, *,
                        seek_start_us: int, name: str, preview: bool = False,
                        limit_size: tuple[int, int] | None = None) -> str:
    """Raccourci des graphes du lecteur et de l'export."""

    if not getattr(clip, "subject_mode", ""):
        return head
    if preview and clip.id in PREVIEW_BYPASS:
        return head
    try:
        return shared_service().cutout_head(graph, head, clip, media,
                                            seek_start_us=seek_start_us, name=name,
                                            limit_size=limit_size)
    except Exception as exc:  # noqa: BLE001 - jamais casser la lecture ou l'export
        diagnostic_log("subject_cutout_plan_error", level="ERROR", error=repr(exc))
        return head


__all__ = [
    "PREVIEW_BYPASS",
    "SubjectCutoutService",
    "analysis_range",
    "default_cache_root",
    "shared_service",
    "subject_cutout_head",
]
