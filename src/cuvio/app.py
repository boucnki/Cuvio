from __future__ import annotations

import faulthandler
import os
import sys
import time
import traceback
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO

from PySide6.QtCore import QCoreApplication, Qt, qVersion
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMessageBox

from cuvio import __version__
from cuvio.services.diagnostic_service import (
    diagnostic_log,
    initialize_diagnostics,
)


_CRASH_LOG_HANDLE: BinaryIO | None = None


def _resource_root() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / "resources"  # type: ignore[attr-defined]
    return Path(__file__).resolve().parents[2] / "resources"


def _load_stylesheet(app: QApplication) -> None:
    stylesheet = _resource_root() / "styles" / "dark.qss"
    if stylesheet.is_file():
        style_dir = stylesheet.parent.resolve().as_posix()
        app.setStyleSheet(
            stylesheet.read_text(encoding="utf-8").replace("{STYLE_DIR}", style_dir)
        )


def _crash_log_path() -> Path:
    local_data = os.environ.get("LOCALAPPDATA")
    root = Path(local_data) if local_data else Path.home() / ".cuvio"
    log_directory = root / "Cuvio" / "logs"
    log_directory.mkdir(parents=True, exist_ok=True)
    return log_directory / "cuvio-crash.log"


def _enable_crash_diagnostics() -> Path:
    global _CRASH_LOG_HANDLE
    path = _crash_log_path()
    _CRASH_LOG_HANDLE = path.open("ab", buffering=0)
    header = (
        f"\n[{datetime.now(UTC).isoformat(timespec='seconds')}] "
        f"Démarrage Cuvio V{__version__} — "
        f"Python {sys.version.split()[0]}\n"
    )
    _CRASH_LOG_HANDLE.write(header.encode("utf-8"))
    faulthandler.enable(file=_CRASH_LOG_HANDLE, all_threads=True)
    return path


def _install_exception_handler(log_path: Path) -> None:
    def handle_exception(exc_type, exc_value, exc_traceback) -> None:
        details = "".join(
            traceback.format_exception(exc_type, exc_value, exc_traceback)
        )
        print(details, file=sys.stderr)
        try:
            with log_path.open("a", encoding="utf-8") as handle:
                handle.write(details + "\n")
        except OSError:
            pass
        diagnostic_log(
            "unhandled_python_exception",
            level="ERROR",
            exception_type=getattr(exc_type, "__name__", str(exc_type)),
            exception=str(exc_value),
            traceback=details,
        )
        QMessageBox.critical(
            None,
            "Erreur inattendue",
            "Cuvio a rencontré une erreur inattendue.\n\n"
            f"{exc_value}\n\nJournal : {log_path}",
        )

    sys.excepthook = handle_exception


# V0.13.9 : le verrou de Python passe d'un fil à l'autre toutes les 1 ms (au
# lieu de 5). Les fils qui lisent l'image et le son de FFmpeg attendaient
# jusqu'à 5 ms à chaque lecture dès qu'un calcul tournait (sous-titres,
# analyses) : mesuré, 29 → 219 images/s avec trois calculs en parallèle.
GIL_SWITCH_INTERVAL_S = 0.001


def main() -> int:
    from cuvio.legacy import migrate_everything

    legacy_report = migrate_everything()  # reprend les données de CutDeck (V0.24)
    sys.setswitchinterval(GIL_SWITCH_INTERVAL_S)
    if sys.platform == "win32":
        try:  # la barre des tâches affiche l'icône de Cuvio, pas celle de Python
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Cuvio.VideoEditor")
        except Exception:  # noqa: BLE001 - cosmétique
            pass
    crash_log_path = _enable_crash_diagnostics()
    initialize_diagnostics(__version__)
    diagnostic_log("legacy_cutdeck_migration", **{k: v for k, v in legacy_report.items()})
    try:  # V1.6.0 : programmes de Cuvio en « Hautes performances » (carte la plus puissante)
        from cuvio.services.gpu_preference import ensure_high_performance

        gpu_report = ensure_high_performance()
        if gpu_report:
            diagnostic_log("gpu_preference", programs=gpu_report)
    except Exception:  # noqa: BLE001 - jamais bloquant
        pass
    try:  # V1.0.0 : version installée par Cuvio-Setup.exe -> modèles d'IA en tâche de fond
        from cuvio.firstrun import start_in_background
        start_in_background()
    except Exception:  # noqa: BLE001 - ne doit jamais empêcher de démarrer
        pass
    QCoreApplication.setOrganizationName("Cuvio")
    QCoreApplication.setApplicationName("Cuvio")
    QCoreApplication.setApplicationVersion(__version__)
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_UseHighDpiPixmaps, True)

    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    # V1.5.0 : la feuille de style est posée après la construction de la fenêtre
    # (chaque widget ajouté re-calculait son style : -35 % de temps de construction).
    _install_exception_handler(crash_log_path)
    from cuvio.services.bundled_fonts import (
        BUNDLED_FONT_FAMILIES,
        bundled_fonts_complete,
        ensure_bundled_fonts_registered,
    )

    registered_fonts = ensure_bundled_fonts_registered()
    diagnostic_log(
        "bundled_fonts_ready",
        complete=bundled_fonts_complete(),
        expected=list(BUNDLED_FONT_FAMILIES),
        registered={name: list(values) for name, values in registered_fonts.items()},
    )
    from cuvio.infrastructure.ffmpeg_tools import FFmpegTools

    tools = FFmpegTools.locate()
    from cuvio.engines.transition_runtime.shared import shared_transition_runtime
    from cuvio.services.title_texture_cache import shared_title_texture_cache

    transition_capabilities = shared_transition_runtime().compositor.capabilities
    title_renderer_identity = shared_title_texture_cache().renderer.identity
    diagnostic_log(
        "application_ready",
        qt_version=qVersion(),
        ffmpeg=tools.ffmpeg,
        ffprobe=tools.ffprobe,
        ffmpeg_available=tools.available,
        transition_runtime={
            "backend": transition_capabilities.backend,
            "native": transition_capabilities.native,
            "gpu": transition_capabilities.gpu,
            "gpu_scope": transition_capabilities.gpu_scope,
            "offscreen": transition_capabilities.offscreen,
            "deterministic": transition_capabilities.deterministic,
            "abi_version": transition_capabilities.abi_version,
            "detail": transition_capabilities.detail,
        },
        title_runtime={
            "renderer": title_renderer_identity,
            "native": not title_renderer_identity.startswith("qt-raster-fallback"),
        },
        screens=[
            {
                "name": screen.name(),
                "size": [screen.size().width(), screen.size().height()],
                "device_pixel_ratio": screen.devicePixelRatio(),
            }
            for screen in app.screens()
        ],
    )

    if sys.version_info >= (3, 13):
        QMessageBox.critical(
            None,
            "Version de Python incompatible",
            "Cette installation utilise Python 3.13/3.14, qui peut provoquer "
            "des crashs "
            "natifs lors du démarrage simultané de FFmpeg.\n\n"
            "Décompressez Cuvio dans un nouveau dossier puis relancez "
            "INSTALLER_CUVIO.bat : Python 3.12 sera installé et utilisé "
            "automatiquement.",
        )
        diagnostic_log(
            "unsupported_python",
            level="ERROR",
            python=sys.version,
        )
        return 2

    splash = _show_splash(app)
    # V1.5.0 : pendant que Windows prépare le son (jusqu'à 4 s chez Clément, sur le
    # fil principal), le code de la fenêtre se charge en parallèle (2,5 s).
    import threading

    preload = threading.Thread(target=_preload_interface, name="cuvio-preload", daemon=True)
    preload.start()

    icon = QIcon()
    for name in ("cuvio.ico", "cuvio.png"):
        candidate = _resource_root() / "icons" / name
        if candidate.is_file():
            icon.addFile(str(candidate))
    if not icon.isNull():
        app.setWindowIcon(icon)
        window_icon = icon
    else:
        window_icon = None

    _probe_audio_output(app, splash)
    preload.join()
    from cuvio.ui.main_window import MainWindow

    started_window = time.monotonic()
    window = MainWindow()
    _load_stylesheet(app)
    diagnostic_log("main_window_built",
                   elapsed_ms=round((time.monotonic() - started_window) * 1000))
    if window_icon is not None:
        window.setWindowIcon(window_icon)  # icône de la barre des tâches
    window.show()
    if splash is not None:
        splash.finish(window)
    # V1.1.0 : avis de mise à jour (version installée), 3 s après l'ouverture, sans bloquer.
    try:
        from PySide6.QtCore import QTimer
        QTimer.singleShot(3000, window.check_updates_on_startup)
    except Exception:  # noqa: BLE001
        pass
    # V0.13.9 : un blocage de l'interface est noté avec son origine.
    from cuvio.services.ui_watchdog import UiWatchdog

    watchdog = UiWatchdog(app)
    watchdog.start()
    result = app.exec()
    watchdog.stop()
    diagnostic_log("session_end", exit_code=result)
    return result


def _show_splash(app):
    """V1.2.0 : écran de démarrage Cuvio pendant le chargement (logo, encre et violet)."""
    try:
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QColor, QPixmap
        from PySide6.QtWidgets import QSplashScreen

        path = _resource_root() / "icons" / "cuvio-splash.png"
        if not path.is_file() or os.environ.get("CUVIO_NO_SPLASH") == "1":
            return None
        pixmap = QPixmap(str(path)).scaledToWidth(
            640, Qt.TransformationMode.SmoothTransformation)
        splash = QSplashScreen(pixmap)
        splash.showMessage(f"V{__version__}", Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignRight,
                           QColor("#A99FC0"))
        splash.show()
        app.processEvents()
        return splash
    except Exception:  # noqa: BLE001 - décoratif : ne doit jamais empêcher de démarrer
        return None


def _preload_interface() -> None:
    """Importe le code de la fenêtre (modules Python seulement, aucun widget)."""

    try:
        import importlib

        importlib.import_module("cuvio.ui.main_window")
    except Exception:  # noqa: BLE001 - l'import principal dira l'erreur
        pass


def _probe_audio_output(app, splash=None) -> None:
    """V0.16.2 : première lecture de la sortie audio de Windows, avant la
    fenêtre, derrière un message. Elle coûte jusqu'à 12 s sur certains PC
    (cartes son virtuelles) et bloque l'interface où qu'on la lance : mieux
    vaut l'attendre ici que geler le montage. CUVIO_AUDIO_DEMARRAGE=0 l'évite."""

    import os
    import time

    if os.environ.get("CUVIO_AUDIO_DEMARRAGE", "1").strip() == "0":
        return
    from PySide6.QtWidgets import QLabel

    own = splash is None
    if own:
        splash = QLabel("Cuvio\n\nPréparation du son de Windows…")
        splash.setAlignment(Qt.AlignmentFlag.AlignCenter)
        splash.setWindowFlags(Qt.WindowType.SplashScreen | Qt.WindowType.FramelessWindowHint)
        splash.setStyleSheet("background:#151a22;color:#e8ecf2;font-size:15px;padding:28px;"
                             "border:1px solid #2a3342;")
        splash.resize(360, 150)
        splash.show()
    else:
        from PySide6.QtGui import QColor

        splash.showMessage("Préparation du son de Windows…",
                           Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignHCenter,
                           QColor("#A99FC0"))
    app.processEvents()
    started = time.monotonic()
    try:
        from PySide6.QtMultimedia import QMediaDevices

        device = QMediaDevices.defaultAudioOutput()
        name = device.description()
    except Exception as exc:  # noqa: BLE001 - la lecture refera l'essai
        name = f"erreur : {exc}"
    finally:
        if own:
            splash.close()
            splash.deleteLater()
    from cuvio.services.diagnostic_service import diagnostic_log

    diagnostic_log("audio_startup_probe", elapsed_ms=round((time.monotonic() - started) * 1000),
                   device=name)


if __name__ == "__main__":
    raise SystemExit(main())
