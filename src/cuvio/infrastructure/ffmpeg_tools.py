from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path


def _hidden_process_flags() -> int:
    if sys.platform == "win32":
        return subprocess.CREATE_NO_WINDOW  # type: ignore[attr-defined]
    return 0


@dataclass(frozen=True, slots=True)
class FFmpegTools:
    ffmpeg: str
    ffprobe: str

    @classmethod
    def locate(cls) -> FFmpegTools:
        ffmpeg = _find_binary("ffmpeg", "CUVIO_FFMPEG")
        ffprobe = _find_binary("ffprobe", "CUVIO_FFPROBE")
        return cls(ffmpeg=ffmpeg, ffprobe=ffprobe)

    @property
    def available(self) -> bool:
        return bool(self.ffmpeg and self.ffprobe)

    def diagnostic(self) -> str:
        if not self.ffmpeg or not self.ffprobe:
            return "FFmpeg ou ffprobe est introuvable. Réinstallez Cuvio (Cuvio-Setup.exe ou INSTALLER_CUVIO.bat)."
        return f"FFmpeg : {self.ffmpeg}\nffprobe : {self.ffprobe}"


def _find_binary(name: str, environment_name: str) -> str:
    suffix = ".exe" if sys.platform == "win32" else ""
    explicit = os.environ.get(environment_name)
    if explicit and Path(explicit).is_file():
        return str(Path(explicit).resolve())

    if getattr(sys, "frozen", False):
        roots = [Path(sys.executable).resolve().parent]
        if hasattr(sys, "_MEIPASS"):
            roots.insert(0, Path(sys._MEIPASS))  # type: ignore[attr-defined]
    else:
        roots = [Path(__file__).resolve().parents[3]]
    for root in roots:
        bundled = root / "tools" / f"{name}{suffix}"
        if bundled.is_file():
            return str(bundled)

    located = shutil.which(f"{name}{suffix}") or shutil.which(name)
    return located or ""


HIDDEN_PROCESS_FLAGS = _hidden_process_flags()


_PROCESS_CREATION_LOCK = threading.Lock()


def spawn_ffmpeg_process(
    command: list[str],
    *,
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE,
    extra_creation_flags: int = 0,
    stdin=subprocess.DEVNULL,
) -> subprocess.Popen[bytes]:
    """Start FFmpeg while serializing Windows ``CreateProcess`` calls.

    Cuvio previously crashed natively when preview, proxy and analysis jobs
    happened to create a process at the same time.  Every FFmpeg subsystem now
    shares this single creation gate.
    """

    pipe = _large_stdout_pipe() if stdout is subprocess.PIPE else None
    with _PROCESS_CREATION_LOCK:
        if pipe is None:
            return subprocess.Popen(
                command,
                stdin=stdin,
                stdout=stdout,
                stderr=stderr,
                close_fds=True,
                creationflags=HIDDEN_PROCESS_FLAGS | int(extra_creation_flags),
            )
        read_fd, write_fd = pipe
        try:
            process = subprocess.Popen(
                command,
                stdin=stdin,
                stdout=write_fd,
                stderr=stderr,
                close_fds=True,
                creationflags=HIDDEN_PROCESS_FLAGS | int(extra_creation_flags),
            )
        except BaseException:
            os.close(read_fd)
            os.close(write_fd)
            raise
    # Le processus a sa copie de l'extrémité d'écriture : la nôtre se ferme,
    # sinon la lecture n'arriverait jamais à la fin du flux.
    os.close(write_fd)
    process.stdout = open(read_fd, "rb")  # noqa: SIM115 - fermé avec le processus
    return process


# V0.13.9 : grand tuyau pour la sortie de FFmpeg. Sous Windows, un tuyau
# anonyme fait 4 Ko par défaut : une image d'aperçu (518 Ko) arrivait en ~130
# lectures, et chacune devait reprendre le verrou de Python (GIL). Dès que
# d'autres fils travaillaient (sous-titres, analyse), le décodage tombait à
# 5 i/s et le son se vidait (image figée 13 s dans le diagnostic du
# 2026-11-09). Avec 4 Mo, une image complète se lit en une ou deux fois.
LARGE_PIPE_BYTES = 4 * 1024 * 1024


def _large_stdout_pipe() -> tuple[int, int] | None:
    """(lecture, écriture) d'un tuyau de ``LARGE_PIPE_BYTES``, ou ``None`` pour
    le tuyau ordinaire (désactivable par ``CUVIO_LARGE_PIPES=0``)."""

    if os.environ.get("CUVIO_LARGE_PIPES", "1").strip() in ("0", "false", "non"):
        return None
    try:
        if sys.platform == "win32":
            import _winapi
            import msvcrt

            read_handle, write_handle = _winapi.CreatePipe(None, LARGE_PIPE_BYTES)
            try:
                read_fd = msvcrt.open_osfhandle(read_handle, os.O_RDONLY)
            except OSError:
                _winapi.CloseHandle(read_handle)
                _winapi.CloseHandle(write_handle)
                raise
            try:
                write_fd = msvcrt.open_osfhandle(write_handle, 0)
            except OSError:
                os.close(read_fd)
                _winapi.CloseHandle(write_handle)
                raise
            return read_fd, write_fd
        read_fd, write_fd = os.pipe()
        try:
            import fcntl

            # Linux : jusqu'à la limite du système (1 Mo par défaut).
            fcntl.fcntl(write_fd, getattr(fcntl, "F_SETPIPE_SZ", 1031), 1024 * 1024)
        except (ImportError, OSError, ValueError):
            pass
        return read_fd, write_fd
    except (OSError, ValueError, ImportError, AttributeError):
        return None
