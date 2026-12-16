"""V1.0.0 : premier lancement de la version installée (Cuvio-Setup.exe).

L'installateur embarque Cuvio, Python et FFmpeg ; les modèles d'IA (transcription, traduction,
bibliothèques GPU NVIDIA) se téléchargent ici, une seule fois, en tâche de fond. Chaque étape est
idempotente, ne lève jamais et laisse une trace dans le journal. Utilisable aussi en ligne de
commande : ``pythonw -m cuvio.firstrun`` (tâche optionnelle de l'installateur).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Callable

MARKER_NAME = "firstrun.json"


def data_root() -> Path:
    local = os.environ.get("LOCALAPPDATA")
    return (Path(local) if local else Path.home() / ".cuvio") / "Cuvio"


def marker_path() -> Path:
    return data_root() / MARKER_NAME


def is_installed_build() -> bool:
    """Vrai quand le programme tourne depuis l'installateur (lanceur Cuvio.exe)."""
    return os.environ.get("CUVIO_INSTALLED") == "1"


def needs_firstrun() -> bool:
    if os.environ.get("CUVIO_SKIP_MODEL_DOWNLOAD") == "1":
        return False
    return not marker_path().is_file()


def _log(message: str) -> None:
    try:
        from cuvio.services.diagnostic_service import diagnostic_log  # type: ignore
        diagnostic_log("firstrun", message=message)
    except Exception:
        pass


def download_transcription_model() -> bool:
    try:
        from cuvio.services.transcription_service import (
            FAST_MODEL, default_model_directory, model_is_downloaded)
        directory = default_model_directory()
        directory.mkdir(parents=True, exist_ok=True)
        if not model_is_downloaded(FAST_MODEL, directory):
            from faster_whisper.utils import download_model
            download_model(FAST_MODEL, cache_dir=str(directory))
        return model_is_downloaded(FAST_MODEL, directory)
    except Exception as error:  # réseau coupé, disque plein… : repris au prochain lancement
        _log(f"modele de transcription : {error}")
        return False


def download_translation_models() -> bool:
    try:
        from fxtranslate import discovery
        from cuvio.services.translation_service import default_translation_directory
        directory = default_translation_directory()
        directory.mkdir(parents=True, exist_ok=True)
        for source, target in (("fr", "en"), ("en", "fr")):
            discovery.add_models(source, target, cache_dir=str(directory))
        return True
    except Exception as error:
        _log(f"modeles de traduction : {error}")
        return False


def has_nvidia_gpu() -> bool:
    candidates = ["nvidia-smi.exe"]
    root = os.environ.get("SystemRoot")
    if root:
        candidates.insert(0, str(Path(root) / "System32" / "nvidia-smi.exe"))
    for exe in candidates:
        try:
            done = subprocess.run([exe, "-L"], capture_output=True, timeout=15,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if done.returncode == 0 and done.stdout.strip():
                return True
        except (OSError, subprocess.SubprocessError):
            continue
    return False


def install_gpu_libraries() -> bool:
    """cuBLAS + cuDNN dans %LOCALAPPDATA%\\Cuvio\\Runtime\\GpuCuda12 (cartes NVIDIA seulement)."""
    try:
        if not has_nvidia_gpu():
            return True
        from cuvio.services.transcription_service import gpu_library_directory
        target = gpu_library_directory()
        if (target / "nvidia" / "cublas" / "bin" / "cublas64_12.dll").is_file() and \
                (target / "nvidia" / "cudnn" / "bin" / "cudnn64_9.dll").is_file():
            return True
        target.mkdir(parents=True, exist_ok=True)
        python = Path(sys.executable)
        exe = python.with_name("python.exe") if python.name.lower() == "pythonw.exe" else python
        done = subprocess.run(
            [str(exe), "-m", "pip", "install", "--no-input", "--disable-pip-version-check",
             "--target", str(target), "nvidia-cublas-cu12>=12.4,<13", "nvidia-cudnn-cu12>=9.1,<10"],
            capture_output=True, timeout=3600,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return done.returncode == 0
    except Exception as error:
        _log(f"bibliotheques GPU : {error}")
        return False


def run_all(progress: Callable[[str], None] | None = None) -> dict[str, bool]:
    say = progress or (lambda _text: None)
    results: dict[str, bool] = {}
    for name, step in (("transcription", download_transcription_model),
                       ("traduction", download_translation_models),
                       ("gpu", install_gpu_libraries)):
        say(name)
        results[name] = bool(step())
    if all(results.values()):
        try:
            marker_path().parent.mkdir(parents=True, exist_ok=True)
            marker_path().write_text(json.dumps({"done": True, "steps": results}), encoding="utf-8")
        except OSError:
            pass
    _log(json.dumps(results))
    return results


def start_in_background() -> threading.Thread | None:
    """Appelé au démarrage de la version installée : ne bloque jamais l'interface."""
    if not is_installed_build() or not needs_firstrun():
        return None
    thread = threading.Thread(target=run_all, name="cuvio-firstrun", daemon=True)
    thread.start()
    return thread


if __name__ == "__main__":
    raise SystemExit(0 if all(run_all(print).values()) else 1)
