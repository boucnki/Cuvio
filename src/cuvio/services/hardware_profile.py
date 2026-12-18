"""Profil matériel du PC (V0.11.3).

Cuvio s'adapte à n'importe quel PC : NVIDIA, AMD, Intel, plusieurs cartes,
ou aucune.  Au lieu de supposer une carte, il TESTE une fois ce qui marche
vraiment avec ce FFmpeg et ces pilotes, en arrière-plan :

- la voie « décodage + réduction sur la carte » pour la lecture des
  originaux lourds : CUDA (NVIDIA), QSV (Intel) ou D3D11 (toutes cartes
  sous Windows), dans cet ordre ;
- les encodeurs matériels (proxys, export, inversion) : NVENC, QSV ou AMF,
  par un vrai petit encodage (un encodeur peut être listé sans carte) ;
- le nombre de fils du processeur.

Le résultat est gardé sur disque (``hardware.json``) et refait seulement si
FFmpeg ou les cartes changent.  Toutes les voies matérielles ont un repli :
si la carte refuse, la voie processeur prend le relais.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path

from cuvio.infrastructure.ffmpeg_tools import HIDDEN_PROCESS_FLAGS

PROFILE_VERSION = 2   # V1.6.0 : ordre « la carte la plus puissante d'abord »

# Ordre de préférence : la voie native de chaque marque, puis D3D11 (générique).
SCALE_BACKENDS = ("cuda", "qsv", "d3d11")

_HWACCEL = {
    "cuda": ["-hwaccel", "cuda", "-hwaccel_output_format", "cuda"],
    "qsv": ["-hwaccel", "qsv", "-hwaccel_output_format", "qsv"],
    "d3d11": ["-hwaccel", "d3d11va", "-hwaccel_output_format", "d3d11"],
}


def hwaccel_arguments(backend: str) -> list[str]:
    return list(_HWACCEL[backend])


# Variantes d'écriture essayées (les options diffèrent selon la version de
# FFmpeg) ; la première qui marche est gardée dans le profil.
_SCALE_TEMPLATES = {
    "cuda": [
        "scale_cuda=w={w}:h={h}:interp_algo=bilinear:format=yuv420p,hwdownload,format=yuv420p",
        "scale_cuda=w={w}:h={h}:format=yuv420p,hwdownload,format=yuv420p",
    ],
    "qsv": [
        "scale_qsv=w={w}:h={h}:format=nv12,hwdownload,format=nv12",
        "vpp_qsv=w={w}:h={h}:format=nv12,hwdownload,format=nv12",
        "scale_qsv=w={w}:h={h},hwdownload,format=nv12",
    ],
    "d3d11": [
        "scale_d3d11=width={w}:height={h}:format=nv12,hwdownload,format=nv12",
        "scale_d3d11=width={w}:height={h},hwdownload,format=nv12",
        "scale_d3d11=w={w}:h={h},hwdownload,format=nv12",
    ],
}


def scale_chain(backend: str, width: int, height: int, template: str | None = None) -> str:
    """Réduction sur la carte puis rapatriement en YUV 4:2:0 (NV12)."""

    width = max(2, int(width) // 2 * 2)
    height = max(2, int(height) // 2 * 2)
    pattern = template or _SCALE_TEMPLATES[backend][0]
    return pattern.format(w=width, h=height)


def fit_size(source_width: int, source_height: int, box_width: int, box_height: int) -> tuple[int, int]:
    """Taille réduite qui tient dans la boîte, sans agrandir, dimensions paires."""

    sw, sh = max(2, int(source_width)), max(2, int(source_height))
    factor = min(1.0, box_width / sw, box_height / sh)
    return max(2, int(sw * factor) // 2 * 2), max(2, int(sh * factor) // 2 * 2)


@dataclass
class HardwareProfile:
    version: int = PROFILE_VERSION
    key: str = ""
    gpus: list[str] = field(default_factory=list)
    cpu_threads: int = 0
    scale_backend: str | None = None  # voie de lecture des originaux lourds
    scale_template: str | None = None  # écriture des filtres qui a marché
    scale_codecs: list[str] = field(default_factory=list)
    h264_encoder: str | None = None
    hevc_encoder: str | None = None
    probe_ms: float = 0.0
    details: dict[str, str] = field(default_factory=dict)

    @property
    def vendor_text(self) -> str:
        return ", ".join(self.gpus) if self.gpus else "carte non identifiée"

    def summary(self) -> str:
        scale = {
            "cuda": "carte NVIDIA (CUDA)", "qsv": "carte Intel (Quick Sync)",
            "d3d11": "carte graphique (Direct3D 11)", None: "processeur",
        }[self.scale_backend]
        encoder = self.h264_encoder or "processeur (libx264)"
        return (
            f"Cartes : {self.vendor_text} | processeur : {self.cpu_threads} fils | "
            f"lecture 4K sans proxy : {scale} | encodage rapide : {encoder}"
        )


def _run(command: list[str], timeout: float = 20.0) -> tuple[int, str]:
    try:
        result = subprocess.run(
            command, capture_output=True, timeout=timeout,
            creationflags=HIDDEN_PROCESS_FLAGS, check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return -1, str(exc)
    return result.returncode, result.stderr.decode("utf-8", "replace")[-400:]


def list_gpus() -> list[str]:
    """Noms des cartes graphiques (Windows) ; vide ailleurs ou en cas d'échec."""

    if sys.platform != "win32":
        return []
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "(Get-CimInstance Win32_VideoController | ForEach-Object { $_.Name + ' | ' + $_.DriverVersion }) -join \"`n\""],
            capture_output=True, timeout=15, creationflags=HIDDEN_PROCESS_FLAGS, check=False,
        )
        text = result.stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return []
    return [line.strip() for line in text.splitlines() if line.strip()]


def _profile_key(ffmpeg: str, gpus: list[str]) -> str:
    try:
        stat = Path(ffmpeg).stat()
        stamp = f"{stat.st_size}:{stat.st_mtime_ns}"
    except OSError:
        stamp = "?"
    return f"v{PROFILE_VERSION}|{ffmpeg}|{stamp}|{'/'.join(gpus)}|{os.cpu_count()}"


def _sample_clip(ffmpeg: str, folder: Path, codec: str) -> Path | None:
    """Petit fichier de test encodé par le processeur (h264 ou hevc)."""

    path = folder / f"test_{codec}.mp4"
    encoder = {"h264": "libx264", "hevc": "libx265"}[codec]
    code, _ = _run(
        [ffmpeg, "-hide_banner", "-v", "error", "-y", "-f", "lavfi", "-i",
         "testsrc2=s=640x360:r=30:d=0.3", "-c:v", encoder, "-pix_fmt", "yuv420p",
         *(["-x265-params", "log-level=error"] if codec == "hevc" else []), str(path)],
    )
    return path if code == 0 and path.is_file() else None


def probe_scale_backend(ffmpeg: str, backend: str, sample: Path) -> tuple[str | None, str]:
    """Décode le fichier de test sur la carte et le réduit sur la carte.

    Renvoie l'écriture des filtres qui a marché (ou None) et la dernière erreur.
    """

    error = ""
    for template in _SCALE_TEMPLATES[backend]:
        code, error = _run(
            [ffmpeg, "-hide_banner", "-v", "error", *hwaccel_arguments(backend),
             "-i", str(sample), "-vf", scale_chain(backend, 320, 180, template),
             "-f", "null", "-"],
        )
        if code == 0:
            return template, ""
        if "Filter not found" in error or "No such filter" in error:
            break  # filtre absent de ce FFmpeg : inutile d'essayer les variantes
    return None, error


def probe_profile(ffmpeg: str, *, gpus: list[str] | None = None) -> HardwareProfile:
    import time

    started = time.monotonic()
    gpus = list_gpus() if gpus is None else list(gpus)
    profile = HardwareProfile(key=_profile_key(ffmpeg, gpus), gpus=gpus,
                              cpu_threads=os.cpu_count() or 0)
    if not ffmpeg:
        return profile
    from cuvio.engines.export_presets import probe_encoders

    encoders = probe_encoders(ffmpeg)
    profile.h264_encoder = encoders.get("h264_hw")
    profile.hevc_encoder = encoders.get("hevc_hw")
    from cuvio.services.gpu_preference import has_nvidia

    if has_nvidia(gpus) and profile.h264_encoder != "h264_nvenc":
        # V1.6.0 : pourquoi la NVIDIA n'encode pas (souvent : pilote trop ancien pour
        # ce FFmpeg) — visible dans le diagnostic.
        from cuvio.engines.export_presets import _ENCODER_FAILURES

        profile.details["nvenc"] = _ENCODER_FAILURES.get("h264_nvenc", "non proposé par ce FFmpeg")
    with tempfile.TemporaryDirectory(prefix="cuvio-materiel-", ignore_cleanup_errors=True) as folder:
        samples = {codec: _sample_clip(ffmpeg, Path(folder), codec) for codec in ("h264", "hevc")}
        if samples["h264"] is not None:
            from cuvio.services.gpu_preference import scale_backend_order

            for backend in scale_backend_order(gpus):
                template, error = probe_scale_backend(ffmpeg, backend, samples["h264"])
                profile.details[backend] = (
                    "oui" if template else (error.strip().splitlines() or ["non"])[-1][:160]
                )
                if template:
                    profile.scale_backend = backend
                    profile.scale_template = template
                    codecs = ["h264"]
                    if samples["hevc"] is not None and probe_scale_backend(
                        ffmpeg, backend, samples["hevc"]
                    )[0]:
                        codecs += ["hevc", "h265"]
                    # VP9 / MPEG-2 : lus par ces cartes depuis des années (repli sinon).
                    codecs += ["vp9", "mpeg2video"]
                    profile.scale_codecs = codecs
                    break
    profile.probe_ms = round((time.monotonic() - started) * 1_000, 1)
    return profile


def _profile_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    return Path(base) / "Cuvio" / "hardware.json"


_lock = threading.Lock()
_current: HardwareProfile | None = None


def current_profile(ffmpeg: str | None, *, refresh: bool = False) -> HardwareProfile:
    """Profil du PC (lu sur disque, sinon mesuré une fois)."""

    global _current
    with _lock:
        if _current is not None and not refresh:
            return _current
        gpus = list_gpus()
        key = _profile_key(ffmpeg or "", gpus)
        path = _profile_path()
        if not refresh:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if data.get("key") == key and data.get("version") == PROFILE_VERSION:
                    _current = HardwareProfile(**data)
                    _log(_current, from_disk=True)
                    return _current
            except (OSError, ValueError, TypeError):
                pass
        profile = probe_profile(ffmpeg or "", gpus=gpus)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(asdict(profile), ensure_ascii=False, indent=1),
                            encoding="utf-8")
        except OSError:
            pass
        _current = profile
        _log(profile, from_disk=False)
        return profile


def _log(profile: HardwareProfile, *, from_disk: bool) -> None:
    try:
        from cuvio.services.diagnostic_service import diagnostic_log

        diagnostic_log("hardware_profile", from_disk=from_disk, summary=profile.summary(),
                       **asdict(profile))
    except Exception:  # noqa: BLE001
        pass


# V1.7.0 : formats que le décodeur NVIDIA (NVDEC) lit sur toutes les cartes depuis
# la GTX 10xx. L'AV1 n'en fait pas partie : une GTX 1650 ne le lit pas, et FFmpeg
# restait alors bloqué sans produire une image (25 s de « Chargement » chez Clément).
CUDA_DECODE_CODECS = frozenset({"h264", "hevc", "h265", "vp9", "vp8", "mpeg2video", "mpeg1video",
                                "vc1"})
# Décodés par le processeur (dav1d, très rapide) : aucune carte n'est essayée.
SOFTWARE_ONLY_CODECS = frozenset({"av1"})


def decode_hwaccel_arguments(codec: str | None = None) -> list[str]:
    """Options de décodage par la carte pour une vidéo de format ``codec``.

    V1.6.0 demandait CUDA pour tout ; V1.7.0 ne le demande que pour un format que la carte
    NVIDIA sait lire. L'AV1 part au processeur ; un format inconnu garde « auto » (FFmpeg
    choisit et se replie seul, comme avant la V1.6.0)."""

    name = str(codec or "").casefold()
    if name in SOFTWARE_ONLY_CODECS:
        return []
    profile = _current
    if name in CUDA_DECODE_CODECS and profile is not None \
            and profile.details.get("cuda") == "oui":
        return ["-hwaccel", "cuda"]
    return ["-hwaccel", "auto"]


def cached_profile() -> HardwareProfile | None:
    """Profil déjà connu (sans mesure) ; None si pas encore prêt."""

    return _current


def set_profile_for_tests(profile: HardwareProfile | None) -> None:
    global _current
    _current = profile


__all__ = [
    "HardwareProfile",
    "CUDA_DECODE_CODECS",
    "SOFTWARE_ONLY_CODECS",
    "decode_hwaccel_arguments",
    "SCALE_BACKENDS",
    "cached_profile",
    "current_profile",
    "fit_size",
    "hwaccel_arguments",
    "list_gpus",
    "probe_profile",
    "scale_chain",
    "set_profile_for_tests",
]
