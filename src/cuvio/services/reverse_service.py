"""Clip inversé (rembobinage, V0.10.10).

Le filtre ``reverse`` de FFmpeg garde TOUTES les images en mémoire : 30 s de
1080p = plusieurs Go. On inverse donc par morceaux de 2 s (chacun tient en
mémoire), du dernier au premier, puis on les recolle sans réencoder. Le son
est inversé de la même façon (``areverse``).

Le fichier est mis en cache (même passage = même fichier) et importé comme un
média ordinaire, marqué ``reverse_of`` pour pouvoir revenir à l'original.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Callable

from cuvio.services.hardware_profile import decode_hwaccel_arguments
from cuvio.core.models import MediaAsset
from cuvio.core.models.media import decoder_arguments
from cuvio.infrastructure.ffmpeg_tools import HIDDEN_PROCESS_FLAGS, FFmpegTools

CHUNK_US = 2_000_000
BELOW_NORMAL = 0x00004000 if os.name == "nt" else 0
VERSION = 1


def reverse_folder() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".cache")
    folder = Path(base) / "Cuvio" / "Reversed"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def reversed_path(media: MediaAsset, start_us: int, end_us: int,
                  folder: Path | None = None) -> Path:
    source = Path(media.source_path)
    try:
        stat = source.stat()
        stamp = f"{stat.st_size}|{stat.st_mtime_ns}"
    except OSError:
        stamp = "missing"
    key = f"{source}|{stamp}|{int(start_us)}|{int(end_us)}|v{VERSION}"
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:20]
    stem = "".join(ch for ch in source.stem if ch.isalnum() or ch in " -_")[:40].strip()
    return (folder or reverse_folder()) / f"{stem or 'clip'} (inversé) {digest}.mp4"


def render_reversed(
    media: MediaAsset,
    start_us: int,
    end_us: int,
    destination: Path,
    *,
    progress: Callable[[float], None] | None = None,
    stop: threading.Event | None = None,
    tools: FFmpegTools | None = None,
) -> Path:
    """Fabrique le passage [start, end] du média, lu à l'envers."""

    ffmpeg = (tools or FFmpegTools.locate()).ffmpeg
    if not ffmpeg:
        raise RuntimeError("FFmpeg est introuvable.")
    if destination.is_file() and destination.stat().st_size > 1024:
        return destination
    start_us, end_us = max(0, int(start_us)), int(end_us)
    if end_us - start_us < 100_000:
        raise RuntimeError("Passage trop court pour être inversé.")
    fps = media.fps if media.fps > 1 else 30.0
    # V0.11.4 : morceaux d'1 s en 4K (mémoire : 2 morceaux traités en même
    # temps = environ 600 Mo), 2 s sinon.
    chunk_us = CHUNK_US if media.width * media.height < 3840 * 2160 else CHUNK_US // 2
    chunks: list[tuple[int, int]] = []
    cursor = start_us
    while cursor < end_us:
        chunks.append((cursor, min(end_us, cursor + chunk_us)))
        cursor += chunk_us
    work = Path(tempfile.mkdtemp(prefix="cuvio-reverse-", dir=destination.parent))
    # V0.10.10.1 : carte d'abord, sinon libx264.
    # V0.11.3 : encodeur matériel réellement disponible (NVIDIA, Intel, AMD).
    from cuvio.engines.export_presets import probe_encoders

    hardware_encoder = probe_encoders(ffmpeg).get("h264_hw")
    encoders = [*([hardware_encoder] if hardware_encoder else []), "libx264"]
    encoders_lock = threading.Lock()
    hardware = media.video_codec.casefold() in {"h264", "hevc", "h265", "vp9"}  # -hwaccel auto : toutes cartes
    ordered = list(reversed(chunks))
    parts: list[Path] = [work / f"part{index:04d}.mp4" for index in range(len(ordered))]
    completed = [0]

    def render_part(index: int) -> None:
        if stop is not None and stop.is_set():
            raise RuntimeError("Inversion annulée.")
        a, b = ordered[index]
        part = parts[index]
        while True:
            with encoders_lock:
                encoder = encoders[0]
            command = [
                ffmpeg, "-v", "error", "-y", *decoder_arguments(media),
                *(decode_hwaccel_arguments(media.video_codec) if hardware and not media.has_alpha else []),
                "-ss", f"{a / 1e6:.6f}", "-t", f"{(b - a) / 1e6:.6f}", "-i", media.source_path,
                "-map", "0:v:0", "-vf", f"fps={fps:.6f},reverse,format=yuv420p",
                *_reverse_encoder_arguments(encoder), "-g", str(max(1, round(fps))),
            ]
            if media.has_audio:
                command += ["-map", "0:a:0?", "-af", "areverse", "-c:a", "aac", "-b:a", "192k",
                            "-ar", "48000", "-ac", "2"]
            command.append(str(part))
            result = subprocess.run(command, capture_output=True,
                                    # V0.11.5 : priorité basse, le montage reste fluide.
                                    creationflags=HIDDEN_PROCESS_FLAGS | BELOW_NORMAL,
                                    timeout=900, check=False)
            if result.returncode == 0 and part.is_file():
                break
            with encoders_lock:
                if encoders[0] == encoder and len(encoders) > 1:
                    encoders.pop(0)  # la carte refuse : processeur pour la suite
                    continue
                if encoders[0] != encoder:
                    continue  # l'autre fil a déjà changé d'encodeur
            raise RuntimeError(
                "Inversion impossible : "
                + result.stderr.decode("utf-8", "replace").strip()[-300:]
            )
        with encoders_lock:
            completed[0] += 1
            done = completed[0]
        if progress is not None:
            progress(90.0 * done / len(ordered))

    try:
        # V0.11.4 : deux morceaux à la fois : pendant qu'un morceau est décodé
        # (la lecture à l'envers attend la fin du morceau), l'autre est encodé.
        from concurrent.futures import ThreadPoolExecutor

        # V0.11.5 : un seul à la fois en 4K (2 processus 4K en parallèle, plus
        # la lecture, saturaient le PC de Clément : « ne répond pas »).
        workers = 1 if media.width * media.height >= 3840 * 2160 else 2
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for future in [pool.submit(render_part, index) for index in range(len(ordered))]:
                future.result()
        listing = work / "parts.txt"
        listing.write_text(
            "".join("file '" + p.as_posix().replace("'", "'\\''") + "'\n" for p in parts), encoding="utf-8"
        )
        temporary = destination.with_suffix(".tmp.mp4")
        result = subprocess.run(
            [ffmpeg, "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(listing),
             "-c", "copy", "-movflags", "+faststart", str(temporary)],
            capture_output=True, creationflags=HIDDEN_PROCESS_FLAGS, timeout=600, check=False,
        )
        if result.returncode != 0 or not temporary.is_file():
            raise RuntimeError(
                "Assemblage impossible : "
                + result.stderr.decode("utf-8", "replace").strip()[-300:]
            )
        os.replace(temporary, destination)
        if progress is not None:
            progress(100.0)
        return destination
    finally:
        for item in work.glob("*"):
            item.unlink(missing_ok=True)
        try:
            work.rmdir()
        except OSError:
            pass


def _reverse_encoder_arguments(encoder: str) -> list[str]:
    if encoder.endswith("_nvenc"):
        return ["-c:v", encoder, "-preset", "p4", "-cq", "19", "-b:v", "0"]
    if encoder.endswith("_qsv"):
        return ["-c:v", encoder, "-preset", "veryfast", "-global_quality", "19"]
    if encoder.endswith("_amf"):
        return ["-c:v", encoder, "-quality", "speed", "-rc", "cqp", "-qp_i", "19", "-qp_p", "19"]
    # V0.11.4 : ultrafast (2,3x plus rapide que veryfast ; fichier plus gros,
    # simple étape intermédiaire).
    return ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "16"]


def _has_encoder(ffmpeg: str, name: str) -> bool:
    try:
        result = subprocess.run([ffmpeg, "-hide_banner", "-encoders"], capture_output=True,
                                creationflags=HIDDEN_PROCESS_FLAGS, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return name in result.stdout.decode("utf-8", "replace")


__all__ = ["render_reversed", "reverse_folder", "reversed_path"]
