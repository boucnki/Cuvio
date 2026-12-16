"""V0.18.13 : sons et musiques libres d'internet dans l'onglet Sons, sans Claude.

Demande de Clément après la V0.18.12 : « super la recherche de sons via Claude,
mais ce serait bien que l'utilisateur y ait accès aussi ». Bouton « 🌐 En ligne »
de l'onglet Sons : la même recherche que Claude (Freesound puis Openverse pour
un son, Openverse/Jamendo puis Freesound pour une musique), mêmes licences
(pas de NC, ND ni Sampling+).

- un clic sur ▶ écoute l'aperçu (FFmpeg lit l'adresse, comme pour les sons de
  la bibliothèque : pas de ``QMediaPlayer``) ;
- double-clic / Entrée / « Poser » : téléchargé dans Ma bibliothèque › En ligne
  (avec son crédit ``.credit.json``), puis posé à la tête de lecture ;
- « Garder » : téléchargé dans Ma bibliothèque seulement.

Les mots français courants sont traduits en anglais (les banques sont en anglais).
"""

from __future__ import annotations

import threading
import unicodedata
from pathlib import Path

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (
    QComboBox, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMenu, QToolButton,
    QVBoxLayout, QWidget,
)

ONLINE_FOLDER = "En ligne"
ROLE_ID = Qt.ItemDataRole.UserRole

# Mots français courants → anglais (les banques de sons sont en anglais).
FRENCH_WORDS: dict[str, str] = {
    "applaudissements": "applause", "applaudissement": "applause", "bravo": "applause",
    "rire": "laugh", "rires": "laugh", "foule": "crowd", "public": "crowd",
    "porte": "door", "pas": "footsteps", "marche": "footsteps", "cloche": "bell",
    "sonnette": "doorbell", "voiture": "car", "moto": "motorcycle", "train": "train",
    "avion": "airplane", "pluie": "rain", "orage": "thunderstorm", "tonnerre": "thunder",
    "vent": "wind", "mer": "ocean waves", "vagues": "waves", "riviere": "river",
    "oiseaux": "birds", "oiseau": "bird", "chien": "dog", "chat": "cat", "foret": "forest",
    "nuit": "night", "ville": "city", "rue": "street", "cafe": "cafe", "cuisine": "kitchen",
    "eau": "water", "feu": "fire", "verre": "glass", "casse": "break", "bris": "shatter",
    "coup": "hit", "poing": "punch", "gifle": "slap", "chute": "fall", "tombe": "fall",
    "explosion": "explosion", "boum": "boom", "tir": "gunshot", "epee": "sword",
    "magie": "magic", "etincelle": "sparkle", "scintillement": "sparkle", "souffle": "whoosh",
    "passage": "whoosh", "clic": "click", "bip": "beep", "sonnerie": "ringtone",
    "telephone": "phone", "notification": "notification", "message": "message",
    "clavier": "keyboard typing", "horloge": "clock tick", "tic": "tick",
    "coeur": "heartbeat", "battement": "heartbeat", "respiration": "breathing",
    "cri": "scream", "hurlement": "scream", "soupir": "sigh", "bisou": "kiss",
    "pet": "fart", "rot": "burp", "ronflement": "snore", "baillement": "yawn",
    "tambour": "drum", "roulement": "drum roll", "trompette": "trumpet", "piano": "piano",
    "guitare": "guitar", "violon": "violin", "orchestre": "orchestral",
    "epique": "epic", "triste": "sad", "joyeux": "happy", "joyeuse": "happy",
    "calme": "calm", "douce": "soft", "doux": "soft", "suspense": "suspense",
    "peur": "horror", "horreur": "horror", "mystere": "mystery", "comique": "comedy",
    "drole": "funny", "fete": "party", "victoire": "victory", "echec": "fail",
    "argent": "money", "caisse": "cash register", "jeu": "game", "video": "",
    "musique": "music", "son": "", "sons": "", "bruit": "", "bruitage": "", "effet": "",
    "de": "", "du": "", "des": "", "la": "", "le": "", "les": "", "un": "", "une": "",
    "d": "", "l": "", "et": "", "qui": "", "en": "", "avec": "", "pour": "", "a": "",
    "rapide": "fast", "lent": "slow", "fort": "loud", "petit": "small", "grand": "big",
    "court": "short", "long": "long", "grave": "deep", "aigu": "high pitch",
    "claque": "slam", "claquement": "slam", "frappe": "knock", "toc": "knock",
    "ambiance": "ambience", "silence": "room tone", "vieux": "old", "vieille": "old",
    "dessin": "cartoon", "anime": "cartoon", "robot": "robot", "spatial": "space",
    "vaisseau": "spaceship", "sabre": "lightsaber", "laser": "laser", "zombie": "zombie",
}


def _plain(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", str(text).casefold())
    plain = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return plain.replace("œ", "oe").replace("'", " ").replace("’", " ")


def english_query(text: str) -> str:
    """« applaudissements de la foule » → « applause crowd ». Mots inconnus gardés."""

    words: list[str] = []
    for word in _plain(text).split():
        word = word.strip(".,;:!?\"()")
        if not word:
            continue
        translated = FRENCH_WORDS.get(word, word)
        for part in translated.split():
            if part not in words:
                words.append(part)
    return " ".join(words) or " ".join(str(text).split())


def describe(sound) -> str:
    bits = []
    if sound.duration:
        bits.append(f"{sound.duration:.1f} s")
    if sound.author:
        bits.append(sound.author[:30])
    bits.append(sound.license)
    bits.append(sound.source)
    return " · ".join(bits)


class OnlineSoundPanel(QWidget):
    """Résultats en ligne de l'onglet Sons (remplace la liste quand « 🌐 En ligne »
    est coché)."""

    filesAddRequested = Signal(list)        # chemins téléchargés → tête de lecture
    statusMessage = Signal(str)
    _found = Signal(int, object, object, str)      # génération, sons, erreurs, requête
    _downloaded = Signal(object, str, str)         # son, chemin, erreur

    def __init__(self, owner, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.owner = owner                  # SoundLibraryWidget : preview, library
        self.sounds: list = []
        self.generation = 0
        self.fetch_json = None              # remplacés dans les tests (pas de réseau)
        self.fetch_stream = None
        self.busy: set[str] = set()
        self.last_query = ""

        self.kind_combo = QComboBox()
        self.kind_combo.addItem("Bruitages", "son")
        self.kind_combo.addItem("Musiques", "musique")
        self.kind_combo.setToolTip("Bruitages : Freesound puis Openverse. "
                                   "Musiques : Jamendo (Openverse) puis Freesound.")
        self.info = QLabel("Tape un son puis Entrée.")
        self.info.setStyleSheet("color: #8f99aa;")
        self.info.setWordWrap(True)
        self.list = QListWidget()
        self.list.setIconSize(QSize(1, 1))
        self.list.setUniformItemSizes(True)
        self.list.setWordWrap(False)
        self.list.setToolTip("Clic : écouter. Double-clic : télécharger et poser à la tête "
                             "de lecture.")
        self.play_button = QToolButton()
        self.play_button.setText("▶ Écouter")
        self.add_button = QToolButton()
        self.add_button.setText("Poser")
        self.add_button.setToolTip("Télécharger dans Ma bibliothèque › En ligne et poser à la "
                                   "tête de lecture (Entrée, double-clic)")
        self.keep_button = QToolButton()
        self.keep_button.setText("⤓ Garder")
        self.keep_button.setToolTip("Télécharger dans Ma bibliothèque › En ligne sans le poser")

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.addWidget(self.kind_combo)
        top.addWidget(self.info, 1)
        bottom = QHBoxLayout()
        bottom.setContentsMargins(0, 0, 0, 0)
        bottom.setSpacing(4)
        bottom.addWidget(self.play_button)
        bottom.addStretch(1)
        bottom.addWidget(self.keep_button)
        bottom.addWidget(self.add_button)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addLayout(top)
        layout.addWidget(self.list, 1)
        layout.addLayout(bottom)

        self.kind_combo.currentIndexChanged.connect(lambda _i: self.search(self.last_query,
                                                                           force=True))
        self.list.itemClicked.connect(lambda _item: self.toggle_play())
        self.list.itemDoubleClicked.connect(lambda _item: self.add_current())
        self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._context_menu)
        self.play_button.clicked.connect(self.toggle_play)
        self.add_button.clicked.connect(self.add_current)
        self.keep_button.clicked.connect(lambda: self.download_current(place=False))
        self._found.connect(self._on_found, Qt.ConnectionType.QueuedConnection)
        self._downloaded.connect(self._on_downloaded, Qt.ConnectionType.QueuedConnection)

    # -- recherche ---------------------------------------------------------------------

    @property
    def kind(self) -> str:
        return str(self.kind_combo.currentData() or "son")

    def search(self, text: str, *, force: bool = False) -> bool:
        query = english_query(text) if str(text).strip() else ""
        if not query:
            self.info.setText("Tape un son puis Entrée (en français ou en anglais).")
            return False
        if query == self.last_query and not force and self.sounds:
            return False
        self.last_query = query
        self.generation += 1
        generation = self.generation
        kind = self.kind
        self.list.clear()
        self.sounds = []
        self.info.setText(f"Recherche en ligne : « {query} »…")
        from cuvio.claude_connector import web_audio
        from cuvio.claude_connector.web_visuals import http_json, stored_keys

        keys = stored_keys()
        get_json = self.fetch_json or http_json

        def work() -> None:
            try:
                found, errors = web_audio.search_banks(query, kind=kind, limit=20, keys=keys,
                                                       get_json=get_json)
            except Exception as exc:  # noqa: BLE001
                found, errors = [], [str(exc)]
            try:
                self._found.emit(generation, found, errors, query)
            except RuntimeError:            # fenêtre fermée entre-temps
                pass

        threading.Thread(target=work, name="cuvio-sons-en-ligne", daemon=True).start()
        return True

    def _on_found(self, generation: int, found, errors, query: str) -> None:
        if generation != self.generation:
            return
        self.sounds = list(found or [])
        self.list.clear()
        for sound in self.sounds:
            item = QListWidgetItem(f"▶  {sound.title[:70]}\n      {describe(sound)}")
            item.setData(ROLE_ID, sound.id)
            item.setToolTip(sound.credit_line() + ("\nCrédit obligatoire dans la description."
                                                   if sound.credit_required else
                                                   "\nCrédit facultatif."))
            self.list.addItem(item)
        if self.sounds:
            self.list.setCurrentRow(0)
            text = f"{len(self.sounds)} résultat(s) pour « {query} »."
        else:
            text = f"Rien trouvé pour « {query} ». Essaie d'autres mots (en anglais : whoosh, " \
                   "crowd laugh, door slam…)."
        if errors:
            text += " Banque en panne : " + " ; ".join(str(e)[:140] for e in errors)
        self.info.setText(text)

    # -- écoute ------------------------------------------------------------------------

    def current(self):
        row = self.list.currentRow()
        return self.sounds[row] if 0 <= row < len(self.sounds) else None

    def toggle_play(self) -> None:
        sound = self.current()
        preview = getattr(self.owner, "preview", None)
        if sound is None or preview is None:
            return
        if preview.current_path == sound.download_url:
            preview.stop()
            return
        preview.play(sound.download_url)
        self.statusMessage.emit(f"▶ {sound.title} — {sound.license} (aperçu en ligne)")

    # -- téléchargement ----------------------------------------------------------------

    def folder(self) -> Path:
        return Path(self.owner.library.user_folder) / ONLINE_FOLDER

    def add_current(self) -> None:
        self.download_current(place=True)

    def download_current(self, *, place: bool) -> bool:
        sound = self.current()
        if sound is None:
            self.statusMessage.emit("Choisis d'abord un son.")
            return False
        if sound.id in self.busy:
            return False
        preview = getattr(self.owner, "preview", None)
        if preview is not None:
            preview.stop()
        self.busy.add(sound.id)
        self.info.setText(f"Téléchargement de « {sound.title[:40]} »…")
        folder = self.folder()
        fetch_stream = self.fetch_stream
        from cuvio.claude_connector.web_visuals import _short_error, download

        def work() -> None:
            path, error = "", ""
            try:
                path = str(download(sound, folder, fetch_stream=fetch_stream))
            except Exception as exc:  # noqa: BLE001
                error = _short_error(exc)
            try:
                self._downloaded.emit(sound, path, ("place:" if place else "keep:") + error)
            except RuntimeError:
                pass

        threading.Thread(target=work, name="cuvio-son-en-ligne", daemon=True).start()
        return True

    def _on_downloaded(self, sound, path: str, outcome: str) -> None:
        self.busy.discard(sound.id)
        action, _, error = outcome.partition(":")
        if error or not path:
            self.info.setText(f"Téléchargement raté ({error or 'fichier vide'}) : essaie un autre "
                              "résultat.")
            return
        credit = (f"Crédit à mettre : {sound.credit_line()}" if sound.credit_required
                  else f"{sound.license} : crédit facultatif.")
        self.info.setText(f"« {sound.title[:40]} » rangé dans Ma bibliothèque › {ONLINE_FOLDER}. "
                          + credit)
        rescan = getattr(self.owner, "rescan", None)
        if rescan is not None:
            rescan()
        if action == "place":
            self.filesAddRequested.emit([path])

    def _context_menu(self, point) -> None:
        item = self.list.itemAt(point)
        if item is None:
            return
        self.list.setCurrentItem(item)
        menu = QMenu(self)
        menu.addAction("▶ Écouter / arrêter", self.toggle_play)
        menu.addAction("Poser à la tête de lecture", self.add_current)
        menu.addAction("Garder dans Ma bibliothèque", lambda: self.download_current(place=False))
        sound = self.current()
        if sound is not None and sound.page_url:
            from PySide6.QtCore import QUrl
            from PySide6.QtGui import QDesktopServices

            menu.addAction("Ouvrir la page du son",
                           lambda: QDesktopServices.openUrl(QUrl(sound.page_url)))
        menu.exec(self.list.viewport().mapToGlobal(point))


__all__ = ["OnlineSoundPanel", "english_query", "describe", "FRENCH_WORDS", "ONLINE_FOLDER"]
