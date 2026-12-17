"""V1.6.0 : toujours la carte graphique la plus performante.

Sur un portable à deux cartes (Intel intégrée + NVIDIA/AMD), Windows donne par défaut la
carte intégrée aux programmes : FFmpeg (décodage D3D11), l'apprentissage automatique
(DirectML) et l'affichage partaient sur l'Intel, et l'export prenait Intel Quick Sync même
quand une NVIDIA était là. Ici :

- Cuvio inscrit ses programmes (moteur Python, FFmpeg, ffprobe, Cuvio.exe) en « Hautes
  performances » dans les préférences graphiques de Windows (comme Paramètres > Affichage >
  Graphisme), sans droits administrateur, sans toucher à un choix déjà fait à la main ;
- l'ordre d'essai des cartes met la plus puissante d'abord (NVIDIA, puis AMD, puis Intel).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

REGISTRY_KEY = r"Software\Microsoft\DirectX\UserGpuPreferences"
HIGH_PERFORMANCE = "GpuPreference=2;"


def has_nvidia(gpus: list[str]) -> bool:
    return any("nvidia" in name.lower() for name in gpus)


def has_amd(gpus: list[str]) -> bool:
    return any(word in name.lower() for name in gpus for word in ("amd", "radeon"))


def scale_backend_order(gpus: list[str]) -> tuple[str, ...]:
    """Voies de lecture des originaux lourds, la plus puissante d'abord.

    CUDA (NVIDIA) d'abord ; avec une carte AMD, D3D11 (qui suit la préférence
    « Hautes performances ») passe avant Quick Sync (Intel intégrée)."""

    if has_amd(gpus) or (has_nvidia(gpus) and len(gpus) > 1):
        return ("cuda", "d3d11", "qsv")
    return ("cuda", "qsv", "d3d11")


def encoder_order(codec: str) -> tuple[str, ...]:
    """NVENC, puis AMF (AMD), puis Quick Sync (Intel, souvent la carte intégrée)."""

    return (f"{codec}_nvenc", f"{codec}_amf", f"{codec}_qsv")


def cuvio_programs() -> list[Path]:
    """Les programmes de Cuvio qui utilisent la carte graphique."""

    root = Path(__file__).resolve().parents[3]
    candidates = [Path(sys.executable)]
    executable = Path(sys.executable)
    for sibling in ("python.exe", "pythonw.exe"):
        candidates.append(executable.with_name(sibling))
    candidates += [root / "tools" / "ffmpeg.exe", root / "tools" / "ffprobe.exe",
                   root / "Cuvio.exe"]
    seen, out = set(), []
    for path in candidates:
        key = str(path).lower()
        if key not in seen and path.is_file():
            seen.add(key)
            out.append(path)
    return out


def ensure_high_performance(programs: list[Path] | None = None, *, registry=None) -> dict[str, str]:
    """Inscrit chaque programme en « Hautes performances » (HKCU, sans admin).

    Renvoie {chemin: "ajouté" | "déjà" | "choix de l'utilisateur gardé" | "erreur …"}.
    ``registry`` (tests) : objet avec ``get(name)`` / ``set(name, value)``."""

    if os.environ.get("CUVIO_GPU_PREFERENCE", "1").strip() == "0":
        return {}
    if registry is None:
        if sys.platform != "win32":
            return {}
        registry = _WindowsRegistry()
    results: dict[str, str] = {}
    for program in programs if programs is not None else cuvio_programs():
        name = str(program)
        try:
            current = registry.get(name)
            if current is None:
                registry.set(name, HIGH_PERFORMANCE)
                results[name] = "ajouté"
            elif "GpuPreference=2" in current:
                results[name] = "déjà"
            else:
                results[name] = "choix de l'utilisateur gardé"
        except OSError as exc:
            results[name] = f"erreur {exc}"[:120]
    return results


class _WindowsRegistry:
    def get(self, name: str) -> str | None:
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REGISTRY_KEY) as key:
                value, _kind = winreg.QueryValueEx(key, name)
                return str(value)
        except FileNotFoundError:
            return None

    def set(self, name: str, value: str) -> None:
        import winreg

        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, REGISTRY_KEY) as key:
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)


def directml_providers() -> list:
    """DirectML sur la carte « hautes performances » (sinon la carte n°0, souvent l'Intel)."""

    return [("DmlExecutionProvider", {"performance_preference": "high_performance"}),
            "CPUExecutionProvider"]


__all__ = ["cuvio_programs", "directml_providers", "encoder_order", "ensure_high_performance",
           "scale_backend_order"]
