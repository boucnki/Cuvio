"""V0.19.0 : fenêtres du multicam.

- ``MulticamDialog`` : choisir les caméras et les micros, « Caler par le son »
  (tâche de fond), vérifier / corriger les décalages, choisir le son et l'angle
  de départ, créer la séquence multicam.
- ``AnglesView`` : la vue des angles (comme le moniteur multicam de Premiere) :
  une vignette par caméra à la tête de lecture ; un clic (ou les touches 1-9)
  change d'angle.
"""

from __future__ import annotations

import threading

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QGridLayout,
    QHBoxLayout, QHeaderView, QLabel, QProgressBar, QPushButton, QTableWidget,
    QTableWidgetItem, QToolButton, QVBoxLayout,
)

from cuvio.services.multicam import MIN_CONFIDENCE, AngleSync, SyncResult


def _role(media) -> str:
    if media.has_video and not media.is_image:
        return "Caméra" + (" + son" if media.has_audio else " (sans son)")
    return "Micro / son"


class MulticamDialog(QDialog):
    """Créer une séquence multicam."""

    _synced = Signal(int, object, str)        # génération, SyncResult, erreur
    _progress = Signal(int, int, str)

    def __init__(self, controller, media_ids: list[str], parent=None, *, ffmpeg: str = "") -> None:
        super().__init__(parent)
        self.controller = controller
        self.ffmpeg = ffmpeg
        self.decode = None                 # remplacé dans les tests (pas de FFmpeg)
        self.result: SyncResult | None = None
        self.generation = 0
        self.cancel = threading.Event()
        self.created_id: str | None = None
        project = controller.project
        usable = [m for m in project.media.values()
                  if (m.has_video and not m.is_image) or m.has_audio]
        chosen = [project.media[i] for i in media_ids if i in project.media]
        self.medias = [m for m in chosen if m in usable] or usable
        self.setWindowTitle("Créer une séquence multicam")
        self.resize(760, 440)

        intro = QLabel(
            "Les caméras et les micros de la même scène sont calés par le son "
            "(il faut que chacun ait entendu la scène). Vérifie les décalages, choisis le son, "
            "puis crée la séquence : touches 1 à 9 pour changer d'angle, même en lecture.")
        intro.setWordWrap(True)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Utiliser", "Média", "Rôle", "Décalage (s)",
                                              "Calage"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.offsets: dict[str, QDoubleSpinBox] = {}
        self.uses: dict[str, QTableWidgetItem] = {}
        for media in self.medias:
            row = self.table.rowCount()
            self.table.insertRow(row)
            use = QTableWidgetItem()
            use.setCheckState(Qt.CheckState.Checked if media in chosen or not chosen
                              else Qt.CheckState.Unchecked)
            self.uses[media.id] = use
            self.table.setItem(row, 0, use)
            self.table.setItem(row, 1, QTableWidgetItem(media.filename))
            self.table.setItem(row, 2, QTableWidgetItem(_role(media)))
            spin = QDoubleSpinBox()
            spin.setRange(-36000.0, 36000.0)
            spin.setDecimals(3)
            spin.setSingleStep(0.04)
            spin.setSuffix(" s")
            spin.setToolTip("Où ce média commence par rapport au média de référence. "
                            "Corrige à la main si le calage est douteux (± une image = 0,04 s).")
            spin.setEnabled(False)
            self.offsets[media.id] = spin
            self.table.setCellWidget(row, 3, spin)
            self.table.setItem(row, 4, QTableWidgetItem("pas encore calé"))
        # V0.19.3 : le son principal dans une liste bien visible (Clément ne pouvait
        # pas le changer : boutons ronds dans la dernière colonne, hors de vue)
        self.audio = QComboBox()
        self.audio.addItem("Automatique (micro à part, sinon le son le plus net)", "auto")
        for media in self.medias:
            if media.has_audio:
                kind = "son à part" if not media.has_video else "son de la caméra"
                self.audio.addItem(f"{media.filename} ({kind})", media.id)
        self.audio.setToolTip("Le son entendu dans la séquence (piste A1) ; il sert aussi à "
                              "trouver les temps de la musique ou qui parle.")
        self.preferred = QComboBox()
        self.extra_mics = QComboBox()
        self.extra_mics.addItem("Son principal seulement", False)
        self.extra_mics.addItem("Son principal + les autres micros (A2, A3)", True)
        self.extra_mics.setToolTip("Les micros à part (fichiers son seuls) peuvent aller sur "
                                   "leurs propres pistes : un micro-cravate par personne.")
        # V0.19.1 : montage automatique dès la création
        from cuvio.services.multicam_auto import MODE_LABELS, RHYTHM_LABELS

        self.rhythm = QComboBox()
        for key in ("un", "pose", "normal", "dynamique"):
            self.rhythm.addItem(RHYTHM_LABELS[key], key)
        self.rhythm.setCurrentIndex(self.rhythm.findData("normal"))
        self.rhythm.setToolTip("Combien de changements de plan : Cuvio monte la séquence "
                               "tout seul, tu retouches ensuite (touches 1 à 9).")
        self.mode = QComboBox()
        for key in ("auto", "musique", "parole"):
            self.mode.addItem(MODE_LABELS[key], key)
        self.mode.setToolTip("Musique : changements sur les temps. Parole : on montre "
                             "celui qui parle. Automatique : Cuvio écoute et choisit.")
        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.hide()
        self.sync_button = QPushButton("Caler par le son")
        self.create_button = QPushButton("Créer la séquence multicam")
        self.create_button.setEnabled(False)
        close = QPushButton("Fermer")
        options = QHBoxLayout()
        options.addWidget(QLabel("Son principal :"))
        options.addWidget(self.audio, 2)
        options.addWidget(self.extra_mics, 1)
        options.addWidget(QLabel("Angle de départ :"))
        options.addWidget(self.preferred, 1)
        buttons = QHBoxLayout()
        buttons.addWidget(self.sync_button)
        buttons.addStretch(1)
        buttons.addWidget(close)
        buttons.addWidget(self.create_button)
        layout = QVBoxLayout(self)
        layout.addWidget(intro)
        layout.addWidget(self.table, 1)
        layout.addLayout(options)
        auto_line = QHBoxLayout()
        auto_line.addWidget(QLabel("Montage automatique :"))
        auto_line.addWidget(self.rhythm, 1)
        auto_line.addWidget(QLabel("selon :"))
        auto_line.addWidget(self.mode, 1)
        layout.addLayout(auto_line)
        layout.addWidget(self.bar)
        layout.addWidget(self.status)
        layout.addLayout(buttons)
        self.sync_button.clicked.connect(self.start_sync)
        self.create_button.clicked.connect(self.create)
        close.clicked.connect(self.reject)
        self._synced.connect(self._on_synced, Qt.ConnectionType.QueuedConnection)
        self._progress.connect(self._on_progress, Qt.ConnectionType.QueuedConnection)
        self._refresh_preferred()

    # -- choix -----------------------------------------------------------------------------


    def selected(self) -> list:
        return [m for m in self.medias
                if self.uses[m.id].checkState() == Qt.CheckState.Checked]

    def main_audio_id(self) -> str | None:
        """Le son principal choisi ; « Automatique » : un fichier son à part
        d'abord, puis (une fois calé) le son le plus net des caméras."""

        chosen = self.audio.currentData()
        selected = [m for m in self.selected() if m.has_audio] or \
            [m for m in self.medias if m.has_audio]
        if chosen and chosen != "auto":
            return str(chosen)
        if not selected:
            return None
        if self.result is not None:
            from cuvio.services.multicam import best_audio

            ids = {m.id for m in selected}
            found = best_audio([a for a in self.result.angles if a.media_id in ids])
            if found:
                return found
        return max(selected, key=lambda m: (not m.has_video, m.duration_us)).id

    def _refresh_preferred(self) -> None:
        current = self.preferred.currentData()
        self.preferred.clear()
        for media in self.selected():
            if media.has_video and not media.is_image:
                self.preferred.addItem(media.filename, media.id)
        found = self.preferred.findData(current)
        if found >= 0:
            self.preferred.setCurrentIndex(found)

    # -- calage ----------------------------------------------------------------------------

    def start_sync(self) -> None:
        medias = self.selected()
        videos = [m for m in medias if m.has_video and not m.is_image]
        if not videos or len(medias) < 2:
            self.status.setText("Coche au moins deux médias, dont une vidéo.")
            return
        self._refresh_preferred()
        self.generation += 1
        generation = self.generation
        self.cancel.clear()
        self.sync_button.setEnabled(False)
        self.create_button.setEnabled(False)
        self.bar.setValue(0)
        self.bar.show()
        chosen = self.audio.currentData()
        reference = str(chosen) if chosen and chosen != "auto" else None
        from cuvio.services.multicam import synchronize

        def work() -> None:
            error = ""
            result = None
            try:
                result = synchronize(
                    medias, ffmpeg=self.ffmpeg, reference_id=reference,
                    progress=lambda p, text: self._progress.emit(generation, p, text),
                    cancel=self.cancel.is_set, decode=self.decode)
            except Exception as exc:  # noqa: BLE001
                error = str(exc)
            try:
                self._synced.emit(generation, result, error)
            except RuntimeError:
                pass

        threading.Thread(target=work, name="cuvio-multicam-sync", daemon=True).start()

    def _on_progress(self, generation: int, percent: int, text: str) -> None:
        if generation == self.generation:
            self.bar.setValue(percent)
            self.status.setText(text)

    def _on_synced(self, generation: int, result, error: str) -> None:
        if generation != self.generation:
            return
        self.bar.hide()
        self.sync_button.setEnabled(True)
        if error or result is None:
            self.status.setText(f"Calage impossible : {error or 'annulé'}")
            return
        self.result = result
        doubtful = []
        for angle in result.angles:
            spin = self.offsets[angle.media_id]
            spin.blockSignals(True)
            spin.setValue(angle.start_us / 1e6)
            spin.blockSignals(False)
            spin.setEnabled(angle.method != "reference")
            spin.valueChanged.connect(lambda _v, a=angle: setattr(a, "method", "manuel"))
            row = self.medias.index(next(m for m in self.medias if m.id == angle.media_id))
            if angle.method == "reference":
                text = "référence"
            elif angle.method == "debut":
                text = "⚠ pas de son : posé au début, cale-le à la main"
                doubtful.append(angle.name)
            elif angle.confidence >= MIN_CONFIDENCE:
                text = f"✔ sûr ({angle.confidence:.1f})" + (
                    f", calé sur {angle.via}" if getattr(angle, "via", "") else "")
            else:
                text = f"⚠ douteux ({angle.confidence:.1f}) : vérifie"
                doubtful.append(angle.name)
            self.table.setItem(row, 4, QTableWidgetItem(text))
        self.create_button.setEnabled(True)
        main = self.main_audio_id()
        media = self.controller.project.media
        heard = (f" Son principal : {media[main].filename}." if main in media else "")
        self.status.setText(
            "Calage terminé." + heard + (f" À vérifier : {', '.join(doubtful)} (corrige le décalage "
                                 "puis crée la séquence ; tu pourras écouter le résultat)."
                                 if doubtful else " Tout est calé."))

    # -- création ---------------------------------------------------------------------------

    def angles_for_creation(self) -> list[AngleSync]:
        if self.result is None:
            return []
        chosen = {m.id for m in self.selected()}
        angles = []
        for angle in self.result.angles:
            if angle.media_id not in chosen:
                continue
            copy = AngleSync(angle.media_id, angle.name,
                             start_us=int(round(self.offsets[angle.media_id].value() * 1e6)),
                             confidence=angle.confidence, method=angle.method,
                             duration_us=angle.duration_us, has_video=angle.has_video,
                             has_audio=angle.has_audio, audio_score=angle.audio_score)
            angles.append(copy)
        first = min((a.start_us for a in angles), default=0)
        for angle in angles:
            angle.start_us -= first
        return angles

    def create(self) -> None:
        angles = self.angles_for_creation()
        if not angles:
            self.status.setText("Cale d'abord les médias (« Caler par le son »).")
            return
        main = self.main_audio_id()
        media = self.controller.project.media
        audio_ids = [main] if main else []
        if self.extra_mics.currentData():
            audio_ids += [a.media_id for a in angles
                          if a.media_id != main and media[a.media_id].has_audio
                          and not media[a.media_id].has_video]
        videos = [a for a in angles if a.has_video]
        preferred_id = self.preferred.currentData()
        preferred = next((i for i, a in enumerate(videos) if a.media_id == preferred_id), 0)
        self.created_id = self.controller.create_multicam_sequence(
            angles, audio_ids=audio_ids, main_audio_id=main, preferred=preferred)
        if self.created_id:
            self.accept()

    @property
    def auto_rhythm(self) -> str:
        return str(self.rhythm.currentData() or "un")

    @property
    def auto_mode(self) -> str:
        return str(self.mode.currentData() or "auto")

    def reject(self) -> None:
        self.cancel.set()
        super().reject()


class MulticamAutoDialog(QDialog):
    """V0.19.1 : Séquence › Montage multicam automatique… — rythme, selon quoi,
    « Autre version ». L'analyse (son, musique, images) est faite une fois ;
    changer de rythme ou de version remonte tout de suite (une étape d'annulation
    à chaque fois)."""

    monter = Signal(str, str, int, int)     # rythme, mode, version, caméra principale (−1 auto)
    audioChosen = Signal(str)               # V0.19.3 : nouveau son principal (media_id)

    def __init__(self, parent=None, *, rhythm: str = "normal", mode: str = "auto") -> None:
        super().__init__(parent)
        from cuvio.services.multicam_auto import MODE_LABELS, RHYTHM_LABELS

        self.setWindowTitle("Montage multicam automatique")
        self.variant = 0
        intro = QLabel("Cuvio monte la séquence multicam tout seul : il change d'angle sur "
                       "les temps de la musique ou selon qui parle, varie les caméras et évite "
                       "celles qui sont floues ou noires. Tu retouches ensuite avec les "
                       "touches 1 à 9 ou la vue des angles. Les plans de V1 sont remplacés "
                       "(Ctrl+Z pour revenir).")
        intro.setWordWrap(True)
        self.rhythm = QComboBox()
        for key in ("pose", "normal", "dynamique"):
            self.rhythm.addItem(RHYTHM_LABELS[key], key)
        found = self.rhythm.findData(rhythm)
        self.rhythm.setCurrentIndex(found if found >= 0 else 1)
        self.mode = QComboBox()
        for key in ("auto", "musique", "parole"):
            self.mode.addItem(MODE_LABELS[key], key)
        found = self.mode.findData(mode)
        self.mode.setCurrentIndex(max(0, found))
        # V0.19.2 : la caméra principale (celle qu'on montre le plus) ; Automatique =
        # celle où il se passe le plus de choses (mouvement, visages)
        self.main = QComboBox()
        self.main.setToolTip("La caméra montrée le plus souvent. Automatique : celle où il se "
                             "passe le plus de choses (mouvement, visages) ; les caméras fixes "
                             "servent de plans de coupe, montrés moins souvent.")
        self.set_angles([])
        # V0.19.3 : le son principal (A1) se change ici aussi
        self.audio = QComboBox()
        self.audio.setToolTip("Le son entendu (piste A1). Il sert aussi à trouver les temps "
                              "de la musique ou les pauses de la parole.")
        self._sounds_loading = False
        self.audio.currentIndexChanged.connect(self._audio_changed)
        # V0.19.4 : ne garder que la partie où l'on entend le son
        self.trim = QCheckBox("Retirer le silence au début et à la fin")
        self.trim.setChecked(True)
        self.trim.setToolTip("Si le son principal ne démarre qu'après quelques secondes ou "
                             "s'arrête avant la fin des caméras, la séquence est raccourcie à "
                             "la partie sonore (caméras et son restent calés).")
        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.go = QPushButton("Monter")
        self.other = QPushButton("Autre version")
        self.other.setToolTip("Mêmes réglages, autres choix d'angles et de coupes.")
        close = QPushButton("Fermer")
        grid = QGridLayout()
        grid.addWidget(QLabel("Rythme :"), 0, 0)
        grid.addWidget(self.rhythm, 0, 1)
        grid.addWidget(QLabel("Selon :"), 1, 0)
        grid.addWidget(self.mode, 1, 1)
        grid.addWidget(QLabel("Caméra principale :"), 2, 0)
        grid.addWidget(self.main, 2, 1)
        grid.addWidget(QLabel("Son principal :"), 3, 0)
        grid.addWidget(self.audio, 3, 1)
        grid.addWidget(self.trim, 4, 0, 1, 2)
        buttons = QHBoxLayout()
        buttons.addWidget(self.other)
        buttons.addStretch(1)
        buttons.addWidget(close)
        buttons.addWidget(self.go)
        layout = QVBoxLayout(self)
        layout.addWidget(intro)
        layout.addLayout(grid)
        layout.addWidget(self.status)
        layout.addLayout(buttons)
        self.go.clicked.connect(lambda: self._emit(0))
        self.other.clicked.connect(lambda: self._emit(self.variant + 1))
        close.clicked.connect(self.reject)
        self.go.setDefault(True)

    def set_angles(self, names: list[str]) -> None:
        current = self.main.currentData() if self.main.count() else -1
        self.main.clear()
        self.main.addItem("Automatique (la plus vivante)", -1)
        for index, name in enumerate(names):
            self.main.addItem(f"Angle {index + 1} — {name}", index)
        found = self.main.findData(current)
        self.main.setCurrentIndex(max(0, found))

    def set_sounds(self, sounds: list[dict], current: str | None, best: str | None = None) -> None:
        """Les sons calés de la séquence ; ``best`` : celui que Cuvio conseille."""

        self._sounds_loading = True
        try:
            self.audio.clear()
            for sound in sounds:
                kind = "son de la caméra" if sound.get("video", True) else "son à part"
                label = f"{sound.get('name', '')} ({kind})"
                if best and sound.get("media_id") == best:
                    label += " — conseillé"
                self.audio.addItem(label, sound.get("media_id"))
            found = self.audio.findData(current)
            self.audio.setCurrentIndex(max(0, found))
            self.audio.setEnabled(self.audio.count() > 1)
        finally:
            self._sounds_loading = False

    def _audio_changed(self, _index: int) -> None:
        if self._sounds_loading:
            return
        media_id = self.audio.currentData()
        if media_id:
            self.audioChosen.emit(str(media_id))

    def _emit(self, variant: int) -> None:
        self.variant = variant
        main = self.main.currentData()
        self.monter.emit(str(self.rhythm.currentData()), str(self.mode.currentData()), variant,
                         int(main if main is not None else -1))

    def set_busy(self, busy: bool) -> None:
        self.go.setEnabled(not busy)
        self.other.setEnabled(not busy)


class AnglesView(QDialog):
    """Vue des angles : une vignette par caméra à la tête de lecture."""

    angleChosen = Signal(int)
    _frame = Signal(int, int, object)          # génération, angle, QImage

    THUMB = 320

    def __init__(self, controller, parent=None, *, ffmpeg: str = "") -> None:
        super().__init__(parent)
        self.controller = controller
        self.ffmpeg = ffmpeg
        self.generation = 0
        self.busy = False
        self.setWindowTitle("Vue des angles")
        self.grid = QGridLayout()
        self.buttons: list[QToolButton] = []
        self.hint = QLabel("Clic ou touches 1 à 9 : la suite passe sur cet angle "
                           "(en lecture : appliqué à l'arrêt).")
        self.hint.setWordWrap(True)
        layout = QVBoxLayout(self)
        layout.addLayout(self.grid)
        layout.addWidget(self.hint)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self.refresh)
        self._frame.connect(self._on_frame, Qt.ConnectionType.QueuedConnection)
        self.rebuild()

    def angles(self) -> list[dict]:
        from cuvio.services import multicam_edit

        return multicam_edit.angles(self.controller.project.timeline)

    def rebuild(self) -> None:
        while self.grid.count():
            item = self.grid.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self.buttons = []
        angles = self.angles()
        videos = sum(1 for a in angles if a.get("video", True))
        # V0.19.3 : 8 caméras sur deux rangées de 4, vignettes plus petites
        columns = 2 if videos <= 4 else (3 if videos <= 6 else 4)
        self.thumb = self.THUMB if videos <= 4 else 240
        for index, angle in enumerate(angles):
            if not angle.get("video", True):
                continue
            button = QToolButton()
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            button.setIconSize(QSize(self.thumb, self.thumb * 9 // 16))
            button.setText(f"{index + 1} · {angle['name'][:34]}")
            button.setCheckable(True)
            button.clicked.connect(lambda _c=False, i=index: self.angleChosen.emit(i))
            self.grid.addWidget(button, len(self.buttons) // columns, len(self.buttons) % columns)
            self.buttons.append(button)
        if not self.buttons:
            label = QLabel("La séquence ouverte n'est pas une séquence multicam.\n"
                           "Fichier › Créer une séquence multicam…")
            self.grid.addWidget(label, 0, 0)
        self.schedule()

    PLAYING_INTERVAL_MS = 1200

    def showEvent(self, event) -> None:  # noqa: N802 - Qt
        super().showEvent(event)
        self.schedule()

    def _playing(self) -> bool:
        return bool(getattr(self.controller.playback, "is_playing", False))

    def schedule(self, *_args) -> None:
        """Rafraîchit au plus toutes les 250 ms ; V0.19.5 : en lecture, toutes les
        1,2 s seulement, à basse priorité (8 caméras lues en même temps que la
        lecture faisaient perdre des images)."""

        if not self.isVisible() and self.buttons:
            return
        if not self._timer.isActive():
            self._timer.setInterval(self.PLAYING_INTERVAL_MS if self._playing() else 250)
            self._timer.start()

    def current_angle(self) -> int:
        from cuvio.services import multicam_edit

        clip = multicam_edit.clip_at(self.controller.project.timeline,
                                     int(self.controller.playback.timeline_position_us))
        return clip.multicam_angle if clip is not None else -1

    def refresh(self) -> None:
        active = self.current_angle()
        for index, button in enumerate(self.buttons):
            button.setChecked(index == active)
            button.setStyleSheet("QToolButton:checked { border: 3px solid #874ced; }")
        if self.busy or not self.ffmpeg:
            return
        angles = self.angles()
        position = int(self.controller.playback.timeline_position_us)
        media = self.controller.project.media
        jobs = []
        for index, angle in enumerate(angles):
            item = media.get(angle["media_id"])
            if item is None or not angle.get("video", True):
                continue
            source = (position - int(angle["start_us"])) / 1e6
            jobs.append((index, item.source_path, source, item.duration_us / 1e6,
                         _visible_part(angle, item, self.controller.project.settings)))
        self.generation += 1
        generation = self.generation
        self.busy = True
        ffmpeg = self.ffmpeg
        playing = self._playing()

        size = getattr(self, "thumb", self.THUMB)

        def grab(job) -> None:
            from cuvio.claude_connector.analysis import grab_frame

            index, path, source, duration, part = job
            image = None
            if 0 <= source < duration:
                width = size if part is None else min(1280, int(size / max(0.2, part[2])))
                frame = grab_frame(ffmpeg, path, source, width, low_priority=playing)
                if frame is not None and part is not None:
                    # V0.19.6 : faux multicam : la vignette montre le cadrage
                    import cv2

                    h, w = frame.shape[:2]
                    x0 = int(max(0, (part[0] - part[2] / 2) * w))
                    y0 = int(max(0, (part[1] - part[3] / 2) * h))
                    x1 = int(min(w, x0 + part[2] * w))
                    y1 = int(min(h, y0 + part[3] * h))
                    if x1 - x0 > 4 and y1 - y0 > 4:
                        frame = cv2.resize(frame[y0:y1, x0:x1],
                                           (size, max(2, int(size * (y1 - y0) / (x1 - x0)))))
                if frame is not None:
                    import cv2

                    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                    h, w = rgb.shape[:2]
                    image = QImage(rgb.data, w, h, 3 * w,
                                   QImage.Format.Format_RGB888).copy()
            try:
                self._frame.emit(generation, index, image)
            except RuntimeError:
                pass

        def work() -> None:
            # V0.19.3 : les caméras en parallèle (8 caméras : une vignette chacune
            # en ~0,3 s au lieu de 2 à 3 s l'une après l'autre)
            from concurrent.futures import ThreadPoolExecutor

            try:
                workers = 2 if playing else 4
                with ThreadPoolExecutor(max_workers=min(workers, max(1, len(jobs)))) as pool:
                    list(pool.map(grab, jobs))
            except RuntimeError:
                pass
            finally:
                self.busy = False

        threading.Thread(target=work, name="cuvio-vue-angles", daemon=True).start()

    def _on_frame(self, generation: int, index: int, image) -> None:
        if index >= len(self.buttons):
            return
        button = self.buttons[index]
        if image is None:
            size = getattr(self, "thumb", self.THUMB)
            pixmap = QPixmap(size, size * 9 // 16)
            pixmap.fill(Qt.GlobalColor.black)
            button.setIcon(QPixmap(pixmap))
            button.setToolTip("Cette caméra ne filme pas à ce moment.")
        else:
            button.setIcon(QPixmap.fromImage(image))
            button.setToolTip("")


def _visible_part(angle: dict, media, settings) -> tuple[float, float, float, float] | None:
    """Partie visible de la source (centre x, centre y, largeur, hauteur en 0..1)
    pour un angle de faux multicam ; None : l'image entière."""

    if not angle.get("virtual"):
        return None
    from cuvio.core.transform_geometry import fitted_size

    seq_w, seq_h = int(settings.width), int(settings.height)
    disp_w, disp_h = fitted_size(media.width or seq_w, media.height or seq_h, seq_w, seq_h)
    scale = float(angle.get("scale_percent", 100.0)) / 100.0
    shown_w, shown_h = disp_w * scale, disp_h * scale
    if shown_w <= 0 or shown_h <= 0:
        return None
    width, height = min(1.0, seq_w / shown_w), min(1.0, seq_h / shown_h)
    cx = 0.5 - float(angle.get("position_x", 0.0)) / shown_w
    cy = 0.5 - float(angle.get("position_y", 0.0)) / shown_h
    if width >= 0.999 and height >= 0.999:
        return None
    return cx, cy, width, height


__all__ = ["MulticamDialog", "AnglesView"]
