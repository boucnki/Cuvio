"""V1.1.0 : avis et installation des mises à jour (menu Aide › Rechercher les mises à jour)."""

from __future__ import annotations

import os
import threading
import time

from PySide6.QtCore import QObject, QSettings, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QMessageBox, QProgressDialog, QWidget

from cuvio import __version__, updater
from cuvio.services.diagnostic_service import diagnostic_log

# V1.2.3 : une vérification à chaque ouverture (appel léger), puis toutes les 3 h si Cuvio reste ouvert.
CHECK_INTERVAL_S = 60
RECHECK_EVERY_MS = 3 * 3600 * 1000
SETTING_LAST_CHECK = "update/last_check"
SETTING_SKIPPED = "update/skipped_version"


class UpdateController(QObject):
    _found = Signal(object, bool)       # info (ou None), manuel
    _progress = Signal(int, int)
    _staged = Signal(object, str)       # chemin du paquet (ou None), message d'erreur

    def __init__(self, window: QWidget) -> None:
        super().__init__(window)
        self._window = window
        self._dialog: QProgressDialog | None = None
        self._found.connect(self._on_found)
        self._progress.connect(self._on_progress)
        self._staged.connect(self._on_staged)

    # -- vérification --------------------------------------------------------------------

    def check_on_startup(self) -> None:
        if os.environ.get("CUVIO_NO_UPDATE_CHECK") == "1" or not updater.update_repo():
            return
        if os.environ.get("CUVIO_INSTALLED") != "1":
            return  # version « dossier » : mise à jour manuelle seulement
        settings = QSettings()
        try:
            last = float(settings.value(SETTING_LAST_CHECK, 0) or 0)
        except (TypeError, ValueError):
            last = 0.0
        if time.time() - last < CHECK_INTERVAL_S:
            return
        settings.setValue(SETTING_LAST_CHECK, time.time())
        self._check(manual=False)
        if not hasattr(self, "_timer"):
            from PySide6.QtCore import QTimer
            self._timer = QTimer(self)
            self._timer.setInterval(RECHECK_EVERY_MS)
            self._timer.timeout.connect(self._periodic_check)
            self._timer.start()

    def _periodic_check(self) -> None:
        if getattr(self, "_dismissed_this_session", False) or self._dialog is not None:
            return
        self._check(manual=False)

    def check_manually(self) -> None:
        if not updater.update_repo():
            QMessageBox.information(self._window, "Mises à jour",
                                    "Aucun dépôt de mises à jour n'est configuré.")
            return
        self._check(manual=True)

    def _check(self, *, manual: bool) -> None:
        def work() -> None:
            info = updater.check_latest()
            self._found.emit(info, manual)
        threading.Thread(target=work, name="cuvio-update-check", daemon=True).start()

    def _on_found(self, info, manual: bool) -> None:
        if info is None:
            if manual:
                QMessageBox.information(
                    self._window, "Mises à jour",
                    "Impossible de joindre le serveur de mises à jour pour l'instant "
                    "(ou aucune version n'est publiée).")
            return
        if not updater.is_newer(info["version"]):
            if manual:
                QMessageBox.information(self._window, "Mises à jour",
                                        f"Cuvio est à jour (version {__version__}).")
            return
        if not manual and QSettings().value(SETTING_SKIPPED, "") == info["version"]:
            return
        notes = info["notes"][:600] + ("…" if len(info["notes"]) > 600 else "")
        box = QMessageBox(self._window)
        box.setWindowTitle("Mise à jour disponible")
        box.setIcon(QMessageBox.Icon.Information)
        box.setText(f"<b>Cuvio {info['version']}</b> est disponible (vous avez {__version__}).")
        if notes:
            box.setInformativeText(notes)
        installed = os.environ.get("CUVIO_INSTALLED") == "1" and bool(info["update_url"])
        install = box.addButton("Installer et redémarrer" if installed else "Ouvrir la page",
                                QMessageBox.ButtonRole.AcceptRole)
        later = box.addButton("Plus tard", QMessageBox.ButtonRole.RejectRole)
        skip = box.addButton("Ignorer cette version", QMessageBox.ButtonRole.DestructiveRole)
        box.exec()
        clicked = box.clickedButton()
        self._dismissed_this_session = clicked is not install
        if clicked is skip:
            QSettings().setValue(SETTING_SKIPPED, info["version"])
        elif clicked is install:
            if installed:
                self._download(info)
            else:
                QDesktopServices.openUrl(QUrl(info["page"] or info["setup_url"]))
        del later

    # -- téléchargement -------------------------------------------------------------------

    def _download(self, info: dict) -> None:
        self._dialog = QProgressDialog("Téléchargement de la mise à jour…", "", 0, 100,
                                       self._window)
        self._dialog.setWindowTitle("Mise à jour de Cuvio")
        self._dialog.setCancelButton(None)
        self._dialog.setWindowModality(Qt.WindowModality.WindowModal)
        self._dialog.setMinimumDuration(0)
        self._dialog.show()

        def work() -> None:
            try:
                package = updater.stage_update(info, lambda done, total: self._progress.emit(done, total))
                self._ffmpeg_pack = info.get("ffmpeg_pack")
                self._staged.emit(package, "")
            except RuntimeError as error:
                self._staged.emit(None, str(error))
            except Exception as error:  # noqa: BLE001
                self._staged.emit(None, f"Erreur inattendue : {error}")
        threading.Thread(target=work, name="cuvio-update-download", daemon=True).start()

    def _on_progress(self, done: int, total: int) -> None:
        if self._dialog is not None and total > 0:
            self._dialog.setValue(min(99, int(done * 100 / total)))

    def _on_staged(self, package, error: str) -> None:
        if self._dialog is not None:
            self._dialog.close()
            self._dialog = None
        if package is None:
            if error == "engine":
                QMessageBox.information(
                    self._window, "Mise à jour",
                    "Cette version change le moteur de Cuvio : il faut télécharger et lancer le "
                    "nouvel installateur (Cuvio-Setup) depuis la page de téléchargement.")
            else:
                QMessageBox.warning(self._window, "Mise à jour", error)
            return
        try:
            updater.launch_apply(package, getattr(self, "_ffmpeg_pack", None))
        except OSError as failure:
            QMessageBox.warning(self._window, "Mise à jour", f"Lancement impossible : {failure}")
            return
        diagnostic_log("update_staged", package=package.name)
        QMessageBox.information(
            self._window, "Mise à jour",
            "La mise à jour est prête. Cuvio va se fermer (enregistrez votre projet si on vous le "
            "demande) puis se relancer tout seul.")
        self._window.close()
        QApplication.quit()
