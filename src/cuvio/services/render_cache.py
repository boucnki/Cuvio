"""Rendu d'aperçu par morceaux (V0.11.2).

Quand le lecteur est à l'arrêt, Cuvio calcule en arrière-plan le montage
tel que le lecteur le montre, par morceaux de 2 s alignés sur la séquence,
et les range dans un petit fichier vidéo (H.264 RVB, qualité quasi sans
perte, ~1 Mo/s).  À la lecture, les morceaux prêts sont simplement relus :
plus de graphe FFmpeg lourd (effets, fond vert, calques, originaux 4K), un
démarrage immédiat et une cadence garantie.

Chaque morceau a une empreinte : le montage découpé sur ce morceau (temps
relatifs au morceau), la taille de l'aperçu et les proxys utilisés.  Une
modification ne fait recalculer que les morceaux qu'elle touche.  Le cache est
plafonné en taille (les morceaux les moins récemment utilisés partent).
"""

from __future__ import annotations

import os
import subprocess
from math import ceil
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from cuvio.core.frame_memory import render_signature
from cuvio.core.timecode import frame_index_at, frame_start_us
from cuvio.infrastructure.ffmpeg_tools import HIDDEN_PROCESS_FLAGS

CACHE_VERSION = 3  # V0.21 : cadence explicite des transitions FFmpeg
SEGMENT_SECONDS = 2


@dataclass(frozen=True, slots=True)
class Segment:
    index: int
    start_us: int
    end_us: int
    first_frame: int
    frame_count: int


def frames_per_segment(fps_num: int, fps_den: int) -> int:
    return max(1, round(SEGMENT_SECONDS * fps_num / max(1, fps_den)))


def total_frame_count(duration_us: int, fps_num: int, fps_den: int) -> int:
    """Nombre d'images de la séquence (la dernière commence avant la fin)."""

    exact = int(duration_us) * int(fps_num) / (1_000_000 * max(1, int(fps_den)))
    return max(0, ceil(exact - 1e-6))


def segment_at(index: int, duration_us: int, fps_num: int, fps_den: int) -> Segment | None:
    per = frames_per_segment(fps_num, fps_den)
    first = int(index) * per
    total_frames = total_frame_count(duration_us, fps_num, fps_den)
    if first >= total_frames or index < 0:
        return None
    last = min(total_frames, first + per)
    return Segment(
        index=int(index),
        start_us=frame_start_us(first, fps_num, fps_den),
        end_us=min(int(duration_us), frame_start_us(last, fps_num, fps_den)),
        first_frame=first,
        frame_count=last - first,
    )


def segment_index_at(position_us: int, fps_num: int, fps_den: int) -> int:
    return frame_index_at(max(0, int(position_us)), fps_num, fps_den) // frames_per_segment(
        fps_num, fps_den
    )


def segment_signature(service, project, segment: Segment, proxies: dict[str, str]) -> str:
    """Empreinte du morceau tel que le lecteur le rendrait."""

    settings = service.preview_settings(project)
    sliced = service.slice_project(project, segment.start_us, segment.end_us)
    data = sliced.to_dict(include_sequences=False)
    data["project"] = {"settings": (data.get("project") or {}).get("settings")}
    # V0.11.4 : les proxys n'entrent plus dans l'empreinte. Un morceau rendu
    # depuis l'original (réduit par la carte) reste valable quand le proxy du
    # même fichier est prêt : à la taille de l'aperçu, l'image est la même.
    used: list = []
    bridges = []
    try:
        transition_ids = {item.id for item in sliced.timeline.transitions}
        if transition_ids:
            bridges = sorted(
                (key, str(path)) for key, path in service.package_transition_renderer.cached(
                    project, settings, transition_ids=transition_ids
                ).items()
            )
    except Exception:  # noqa: BLE001 - empreinte prudente
        bridges = [("indisponible", str(time.time()))]
    return render_signature(
        data,
        [settings.width, settings.height, settings.fps_numerator, settings.fps_denominator],
        used,
        bridges,
        [CACHE_VERSION, segment.frame_count],
    )


class RenderCache:
    DEFAULT_BUDGET = 3 * 1024 * 1024 * 1024

    def __init__(self, root: Path | None = None, budget_bytes: int = DEFAULT_BUDGET) -> None:
        if root is None:
            base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
            root = Path(base) / "Cuvio" / "RenderCache"
        self.root = Path(root)
        self.budget_bytes = int(budget_bytes)
        self._lock = threading.Lock()
        self._encoder_args: list[str] | None = None

    def path(self, signature: str) -> Path:
        return self.root / f"{signature}.mkv"

    def has(self, signature: str) -> bool:
        path = self.path(signature)
        try:
            return path.stat().st_size > 512
        except OSError:
            return False

    def touch(self, signature: str) -> None:
        try:
            os.utime(self.path(signature))
        except OSError:
            pass

    def size_bytes(self) -> int:
        total = 0
        for item in self.root.glob("*.mkv"):
            try:
                total += item.stat().st_size
            except OSError:
                pass
        return total

    def trim(self) -> int:
        """Supprime les morceaux les plus anciens au-delà du budget."""

        with self._lock:
            entries = []
            for item in self.root.glob("*.mkv"):
                try:
                    stat = item.stat()
                except OSError:
                    continue
                entries.append((stat.st_mtime, stat.st_size, item))
            total = sum(size for _, size, _ in entries)
            removed = 0
            for _mtime, size, item in sorted(entries):
                if total <= self.budget_bytes:
                    break
                try:
                    item.unlink()
                    total -= size
                    removed += 1
                except OSError:
                    pass
            return removed

    def encoder_arguments(self, ffmpeg: str) -> list[str]:
        """H.264 en RVB (pas de perte de couleur des titres), très rapide à relire."""

        if self._encoder_args is None:
            try:
                listing = subprocess.run(
                    [ffmpeg, "-hide_banner", "-encoders"], capture_output=True, timeout=10,
                    creationflags=HIDDEN_PROCESS_FLAGS, check=False,
                ).stdout.decode("utf-8", "replace")
            except (OSError, subprocess.SubprocessError):
                listing = ""
            if "libx264rgb" in listing:
                self._encoder_args = [
                    "-c:v", "libx264rgb", "-preset", "ultrafast", "-crf", "14",
                    "-g", "15", "-pix_fmt", "bgr0",
                ]
            else:
                self._encoder_args = [
                    "-c:v", "libx264", "-preset", "ultrafast", "-crf", "10",
                    "-g", "15", "-pix_fmt", "yuv444p",
                ]
        return list(self._encoder_args)


def file_output_command(live_command: list[str], encoder_args: list[str], frame_count: int,
                        destination: Path) -> list[str]:
    """Remplace la sortie brute d'une commande de lecture par un fichier."""

    command = list(live_command)
    if command and command[-1] == "pipe:1":
        command = command[:-1]
    # Retire « -pix_fmt X -f rawvideo » (sortie brute du lecteur).
    cleaned: list[str] = []
    skip = 0
    for index, item in enumerate(command):
        if skip:
            skip -= 1
            continue
        if item == "-pix_fmt" and index + 3 < len(command) + 1 and "rawvideo" in command[index:index + 4]:
            skip = 1
            continue
        if item == "-f" and index + 1 < len(command) and command[index + 1] == "rawvideo":
            skip = 1
            continue
        cleaned.append(item)
    return [*cleaned, *encoder_args, "-frames:v", str(int(frame_count)), "-y", str(destination)]


__all__ = [
    "CACHE_VERSION",
    "RenderCache",
    "SEGMENT_SECONDS",
    "Segment",
    "file_output_command",
    "frames_per_segment",
    "segment_at",
    "segment_index_at",
    "segment_signature",
]
