"""Fenêtre « Montage sur la musique » (V0.15.0).

On choisit la musique et les rushs, Cuvio les analyse en arrière-plan
(temps et énergie de la musique, meilleurs moments des rushs), puis montre le
plan : nombre de plans, partie de la musique utilisée, rushs conseillés. Le
curseur Calme / Auto / Énergique et la case « toute la musique » refont le
plan aussitôt. « Créer la séquence » ajoute une séquence au projet (un seul
Ctrl+Z).

V0.15.1 : rushs analysés plusieurs à la fois (et gardés sur le disque),
visages ; « Autre version » ; un clic sur un plan de la bande permet de le
changer ou de décaler sa coupe d'un temps ; zooms punch sur les temps forts ;
rushs dans l'autre sens recadrés pour remplir l'image.
"""

from __future__ import annotations

import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import numpy as np
from PySide6.QtCore import QPointF, QRectF, QThread, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel,
    QLineEdit,
    QListWidget, QListWidgetItem, QProgressBar, QPushButton, QVBoxLayout, QWidget,
)

from cuvio.services.music_edit import (
    PACE_LABELS, MusicAnalysis, MusicEditPlan, RushAnalysis, analysis_workers, analyze_music,
    analyze_rush, footage_advice, format_seconds, plan_music_edit, reassign_shot, shift_cut,
)

RUSH_COLORS = ("#935eef", "#4ecf91", "#f5c76b", "#e8677f", "#a77af5", "#35c8df", "#ff8a3d",
               "#43c59e")

# Analyses gardées pendant la session (clé : chemin, taille, date).
_CACHE: dict[tuple, object] = {}


def _cache_key(media) -> tuple:
    try:
        stat = os.stat(media.source_path)
        return (media.source_path, stat.st_size, int(stat.st_mtime))
    except OSError:
        return (media.source_path, 0, 0)


class AnalysisWorker(QThread):
    progressed = Signal(int, str)
    completed = Signal(object, object)          # MusicAnalysis, list[RushAnalysis]
    failed = Signal(str)

    def __init__(self, music, rushes, parent=None) -> None:
        super().__init__(parent)
        self.music = music
        self.rushes = list(rushes)
        self._cancel = threading.Event()
        self.elapsed_s = 0.0

    def cancel(self) -> None:
        self._cancel.set()

    def run(self) -> None:  # noqa: D401 - Qt
        try:
            from cuvio.infrastructure.ffmpeg_tools import FFmpegTools

            ffmpeg = FFmpegTools.locate().ffmpeg
            total = 1 + len(self.rushes)
            self.progressed.emit(0, f"Musique : {self.music.filename}")
            key = ("music", *_cache_key(self.music))
            music = _CACHE.get(key)
            if music is None:
                music = analyze_music(self.music.source_path, self.music.duration_us / 1_000_000)
                _CACHE[key] = music
            started = time.monotonic()
            results: dict[str, RushAnalysis] = {}
            todo = []
            for media in self.rushes:
                cached = _CACHE.get(("rush", *_cache_key(media)))
                if cached is not None:
                    results[media.id] = cached
                else:
                    todo.append(media)
            done = len(results)
            if done:
                self.progressed.emit(round(100 * (1 + done) / total),
                                     f"{done} rush(s) déjà analysés")

            def work(media):
                if self._cancel.is_set():
                    raise InterruptedError("Analyse annulée.")
                return media, analyze_rush(media, ffmpeg=ffmpeg, cancel=self._cancel.is_set)

            # V0.15.1 : plusieurs rushs à la fois (un FFmpeg chacun).
            with ThreadPoolExecutor(max_workers=analysis_workers()) as pool:
                futures = [pool.submit(work, media) for media in todo]
                try:
                    for future in as_completed(futures):
                        media, analysis = future.result()
                        _CACHE[("rush", *_cache_key(media))] = analysis
                        results[media.id] = analysis
                        done += 1
                        self.progressed.emit(
                            round(100 * (1 + done) / total),
                            f"Rush {done}/{len(self.rushes)} : {media.filename}")
                except BaseException:
                    self._cancel.set()
                    for future in futures:
                        future.cancel()
                    raise
            analyses = []
            for media in self.rushes:
                analysis = results[media.id]
                analysis.media_id = media.id
                analyses.append(analysis)
            self.elapsed_s = time.monotonic() - started
            try:
                from cuvio.services.diagnostic_service import diagnostic_log

                diagnostic_log("music_edit_analysis", rushes=len(self.rushes),
                               analysed=len(todo), elapsed_s=round(self.elapsed_s, 1),
                               workers=analysis_workers(),
                               faces=sum(1 for a in analyses if a.has_faces))
            except Exception:  # noqa: BLE001
                pass
            self.progressed.emit(100, "Analyse terminée.")
            self.completed.emit(music, analyses)
        except InterruptedError:
            return
        except Exception as exc:  # noqa: BLE001 - message à l'utilisateur
            self.failed.emit(str(exc))


class PlanStrip(QWidget):
    """Les plans du montage, avec l'image de chaque rush (V0.16.2).

    Avant : des blocs de couleur sur toute la musique, illisibles (« ce visuel
    sert à rien »). Maintenant : seulement la partie montée, une vignette du
    rush dans chaque plan, la règle des secondes, les parties de la musique
    (Calme / Montée / Fort) et un trait blanc pour les zooms punch. Un clic
    choisit un plan (contour blanc)."""

    shotSelected = Signal(int)
    RULER = 14

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(96)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.music: MusicAnalysis | None = None
        self.plan: MusicEditPlan | None = None
        self.colors: dict[str, QColor] = {}
        self.thumbs: dict[str, QPixmap] = {}
        self.selected = -1

    def set_plan(self, music: MusicAnalysis | None, plan: MusicEditPlan | None,
                 colors: dict[str, QColor], thumbs: dict | None = None) -> None:
        self.music, self.plan, self.colors = music, plan, colors
        if thumbs is not None:
            self.thumbs = dict(thumbs)
        if plan is None or self.selected >= len(plan.shots):
            self.selected = -1
        self.update()

    def _span(self) -> tuple[float, float]:
        if self.plan is not None and self.plan.duration_s > 0:
            return self.plan.music_start_s, self.plan.music_end_s
        return 0.0, max(0.001, self.music.duration_s if self.music else 1.0)

    def shot_at(self, x: float) -> int:
        if self.music is None or self.plan is None or self.music.duration_s <= 0:
            return -1
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        t0, t1 = self._span()
        seconds = t0 + (x - rect.left()) / max(1.0, rect.width()) * (t1 - t0)
        for index, shot in enumerate(self.plan.shots):
            if shot.start_s <= seconds < shot.end_s:
                return index
        return -1

    def select(self, index: int) -> None:
        self.selected = index
        self.update()
        self.shotSelected.emit(index)

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt
        self.select(self.shot_at(event.position().x()))

    def paintEvent(self, _event) -> None:  # noqa: D401 - Qt
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        painter.fillRect(rect, QColor("#151122"))
        music = self.music
        if music is None or music.duration_s <= 0:
            painter.setPen(QColor("#6f7f98"))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter,
                             "Analyse la musique pour voir les plans")
            return
        t0, t1 = self._span()
        scale = rect.width() / max(0.001, t1 - t0)

        def x_of(t: float) -> float:
            return rect.left() + (t - t0) * scale

        # Règle des secondes.
        painter.setFont(QFont("Segoe UI", 7))
        step = next((v for v in (1, 2, 5, 10, 15, 30, 60) if v * scale >= 46), 120)
        first = int(np.ceil(t0 / step) * step)
        for second in range(first, int(t1) + 1, step):
            x = x_of(second)
            painter.setPen(QColor("#413959"))
            painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.top() + 4))
            painter.setPen(QColor("#8a97ad"))
            painter.drawText(QPointF(x + 2, rect.top() + 11), format_seconds(second))
        # Parties de la musique (Calme / Montée / Fort).
        plan = self.plan
        top = rect.top() + self.RULER
        sections = list(getattr(plan, "sections", []) or []) if plan is not None else []
        for index, (start, name) in enumerate(sections):
            end = sections[index + 1][0] if index + 1 < len(sections) else t1
            x0, x1 = x_of(max(t0, start)), x_of(min(t1, end))
            tint = {"Fort": QColor(239, 94, 120, 60), "Montée": QColor(245, 197, 66, 50)}.get(
                name, QColor(147, 94, 239, 40))
            painter.fillRect(QRectF(x0, top, max(1.0, x1 - x0), 12), tint)
            painter.setPen(QColor("#c9d3e3"))
            if x1 - x0 > 34:
                painter.drawText(QRectF(x0 + 3, top, x1 - x0 - 4, 12),
                                 Qt.AlignmentFlag.AlignVCenter, name)
        lane = QRectF(rect.left(), top + 14, rect.width(), rect.bottom() - top - 14)
        if plan is None:
            return
        for shot in plan.shots:
            x0, x1 = x_of(shot.start_s), x_of(shot.end_s)
            block = QRectF(x0, lane.top(), max(1.0, x1 - x0 - 1), lane.height())
            color = QColor(self.colors.get(shot.media_id, QColor("#8796ad")))
            pixmap = self.thumbs.get(shot.media_id)
            if pixmap is not None and not pixmap.isNull() and block.width() >= 10:
                # Vignette du rush, recadrée au centre du bloc.
                source = QRectF(pixmap.rect())
                ratio = block.width() / block.height()
                if source.width() / source.height() > ratio:
                    width = source.height() * ratio
                    source = QRectF(source.center().x() - width / 2, 0, width, source.height())
                else:
                    height = source.width() / ratio
                    source = QRectF(0, source.center().y() - height / 2, source.width(), height)
                painter.drawPixmap(block, pixmap, source)
                painter.fillRect(QRectF(block.left(), block.bottom() - 4, block.width(), 4), color)
            else:
                painter.fillRect(block, color)
            if shot.reused:
                painter.fillRect(block, QColor(0, 0, 0, 110))
            if shot.punch:
                painter.fillRect(QRectF(x0, lane.top(), min(3.0, block.width()), lane.height()),
                                 QColor("#ffffff"))
        if 0 <= self.selected < len(plan.shots):
            shot = plan.shots[self.selected]
            painter.setPen(QPen(QColor("#ffffff"), 2))
            painter.drawRect(QRectF(x_of(shot.start_s), lane.top() - 1,
                                    max(2.0, shot.duration_s * scale - 1), lane.height() + 2))


class MusicEditDialog(QDialog):
    def __init__(self, controller, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.controller = controller
        self.setWindowTitle("Montage sur la musique")
        __import__("cuvio.ui.screen_fit", fromlist=["x"]).fit_window(self, 640, 640)
        self.music_analysis: MusicAnalysis | None = None
        self.rush_analyses: list[RushAnalysis] = []
        self.plan: MusicEditPlan | None = None
        self.created_sequence: str | None = None
        self.worker: AnalysisWorker | None = None
        self._analyzed_for: tuple = ()

        intro = QLabel(
            "Choisis la musique et tes rushs : Cuvio coupe sur les temps, prend les "
            "meilleurs moments de chaque rush et accélère le rythme quand la musique s’emballe."
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("color:#9fb0cb;")

        self.music_combo = QComboBox()
        self.music_combo.setToolTip("Un fichier son (MP3, WAV, M4A…) de la bibliothèque.")
        music_browse = QPushButton("Choisir un fichier…")
        music_browse.clicked.connect(self._browse_music)
        music_row = QHBoxLayout()
        music_row.addWidget(self.music_combo, 1)
        music_row.addWidget(music_browse)

        self.rush_list = QListWidget()
        self.rush_list.setMinimumHeight(130)
        self.rush_list.setToolTip("Les rushs cochés servent au montage.")
        rush_browse = QPushButton("Ajouter des rushs…")
        rush_browse.clicked.connect(self._browse_rushes)
        self.rush_total = QLabel("")
        self.rush_total.setStyleSheet("color:#8796ad;")
        rush_row = QHBoxLayout()
        rush_row.addWidget(self.rush_total, 1)
        rush_row.addWidget(rush_browse)

        self.pace_group = QButtonGroup(self)
        pace_row = QHBoxLayout()
        pace_row.addWidget(QLabel("Rythme"))
        self.pace_buttons: dict[str, QPushButton] = {}
        for key in ("calme", "auto", "energique"):
            button = QPushButton(PACE_LABELS[key])
            button.setCheckable(True)
            button.setToolTip({
                "calme": "Plans plus longs (une à deux mesures).",
                "auto": "D’après le tempo et l’énergie de la musique.",
                "energique": "Plans plus courts : coupes sur presque chaque temps quand ça s’emballe.",
            }[key])
            self.pace_group.addButton(button)
            self.pace_buttons[key] = button
            pace_row.addWidget(button)
        self.pace_buttons["auto"].setChecked(True)
        pace_row.addStretch(1)
        self.whole_music = QCheckBox("Toute la musique, même s’il manque des rushs (passages répétés)")
        self.punch_box = QCheckBox("Zooms punch sur les temps forts")
        self.punch_box.setChecked(True)
        self.punch_box.setToolTip("Sur le premier temps des mesures énergiques, l’image arrive "
                                  "un peu plus serrée puis se pose.")
        self.fill_box = QCheckBox("Sans bandes noires (rushs d’un autre format)")
        self.fill_box.setChecked(True)
        self.fill_box.setToolTip(
            "Un rush d’un format proche est légèrement recadré (au plus 1,6×, centré sur le "
            "visage). Un rush dans l’autre sens (vertical dans un montage horizontal, ou "
            "l’inverse) est montré entier sur un fond flou de lui-même : plus de zoom à 300 %.\n"
            "Le format du montage est celui de la majorité de tes rushs.")
        self.photo_box = QCheckBox("Photos animées (zoom lent)")
        self.photo_box.setChecked(True)
        self.photo_box.setToolTip("Chaque photo avance ou recule doucement pendant son plan "
                                  "(effet Ken Burns), en alternance.")
        self.transition_combo = QComboBox()
        for label, key in (("Transitions : automatiques", "auto"), ("Transitions : fondus", "fondu"),
                           ("Transitions : flashs", "flash"), ("Transitions : aucune", "")):
            self.transition_combo.addItem(label, key)
        self.transition_combo.setToolTip(
            "Sur le premier temps des mesures : flash quand la musique est forte, fondu "
            "enchaîné quand elle est douce. Modifiables ou supprimables ensuite dans la timeline.")
        # V0.16.0 : ralentis, repères des parties, titre d'ouverture et texte de fin.
        self.slow_box = QCheckBox("Ralentis sur les passages calmes")
        self.slow_box.setChecked(True)
        self.slow_box.setToolTip("Les plans des passages calmes passent à 50 % de vitesse, "
                                 "seulement pour les rushs filmés à 50 ou 60 i/s (fluide).")
        self.marker_box = QCheckBox("Marqueurs des parties de la musique")
        self.marker_box.setChecked(True)
        self.marker_box.setToolTip("Un marqueur nommé (Calme, Montée, Fort) au début de chaque "
                                   "partie de la musique, dans la règle de la timeline.")
        self.lyrics_box = QCheckBox("Paroles en sous-titres")
        self.lyrics_box.setChecked(False)
        self.lyrics_box.setToolTip(
            "Après le montage, Cuvio écoute la chanson, écrit ses paroles et les pose en "
            "sous-titres sur les temps. Plusieurs minutes la première fois (modèle de "
            "transcription) ; les mots peuvent contenir des erreurs, à corriger ensuite.")
        self.opening_edit = QLineEdit()
        self.opening_edit.setPlaceholderText("Titre d’ouverture (vide = aucun)")
        self.closing_edit = QLineEdit()
        self.closing_edit.setPlaceholderText("Texte de fin (vide = aucun)")
        extras_row = QHBoxLayout()
        extras_row.addWidget(self.slow_box)
        extras_row.addWidget(self.marker_box)
        extras_row.addWidget(self.lyrics_box)
        extras_row.addWidget(self.opening_edit, 1)
        extras_row.addWidget(self.closing_edit, 1)
        options_row = QHBoxLayout()
        options_row.addWidget(self.punch_box)
        options_row.addWidget(self.fill_box)
        options_row.addWidget(self.photo_box)
        options_row.addWidget(self.transition_combo)
        options_row.addStretch(1)

        self.analyze_button = QPushButton("Analyser")
        self.analyze_button.setObjectName("primaryButton")
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setVisible(False)
        self.progress_label = QLabel("")
        self.progress_label.setStyleSheet("color:#8796ad;")
        analyze_row = QHBoxLayout()
        analyze_row.addWidget(self.analyze_button)
        analyze_row.addWidget(self.progress, 1)

        self.strip = PlanStrip()
        self.variant = 0
        self.other_button = QPushButton("Autre version")
        self.other_button.setToolTip("Mêmes coupes, d’autres moments des rushs.")
        self.change_button = QPushButton("Changer ce plan")
        self.change_button.setToolTip("Un autre moment (d’un autre rush si possible) pour le plan choisi.")
        self.earlier_button = QPushButton("◀ Coupe plus tôt")
        self.later_button = QPushButton("Coupe plus tard ▶")
        for button in (self.earlier_button, self.later_button):
            button.setToolTip("Déplace d’un temps la coupe à la fin du plan choisi.")
        self.shot_label = QLabel("Clique sur un plan de la bande pour le retoucher.")
        self.shot_label.setStyleSheet("color:#8796ad;")
        retouch_row = QHBoxLayout()
        retouch_row.addWidget(self.other_button)
        retouch_row.addSpacing(12)
        retouch_row.addWidget(self.change_button)
        retouch_row.addWidget(self.earlier_button)
        retouch_row.addWidget(self.later_button)
        retouch_row.addStretch(1)
        self.summary = QLabel("")
        self.summary.setWordWrap(True)
        self.summary.setStyleSheet("font-weight:600;")
        self.advice = QLabel("")
        self.advice.setWordWrap(True)
        self.advice.setStyleSheet("color:#b8c4d8;")
        self.warnings = QLabel("")
        self.warnings.setWordWrap(True)
        self.warnings.setStyleSheet("color:#f5c76b;")

        self.create_button = QPushButton("Créer la séquence")
        self.create_button.setEnabled(False)
        close_button = QPushButton("Fermer")
        close_button.clicked.connect(self.reject)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(close_button)
        buttons.addWidget(self.create_button)

        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        layout = QVBoxLayout(self)
        layout.addWidget(intro)
        layout.addWidget(self._title("Musique"))
        layout.addLayout(music_row)
        layout.addWidget(self._title("Rushs"))
        layout.addWidget(self.rush_list, 1)
        layout.addLayout(rush_row)
        layout.addLayout(pace_row)
        layout.addWidget(self.whole_music)
        layout.addLayout(options_row)
        layout.addLayout(extras_row)
        layout.addLayout(analyze_row)
        layout.addWidget(self.progress_label)
        layout.addWidget(line)
        layout.addWidget(self.strip)
        legend = QLabel("Chaque bloc = un plan du montage (image du rush, couleur en bas) • "
                        "trait blanc = zoom punch • en haut : parties de la musique. "
                        "Clique un plan pour le changer.")
        legend.setWordWrap(True)
        legend.setStyleSheet("color:#7f8da6; font-size:11px;")
        layout.addWidget(legend)
        layout.addLayout(retouch_row)
        layout.addWidget(self.shot_label)
        layout.addWidget(self.summary)
        layout.addWidget(self.advice)
        layout.addWidget(self.warnings)
        layout.addLayout(buttons)

        self.analyze_button.clicked.connect(self.start_analysis)
        self.create_button.clicked.connect(self.create_sequence)
        self.pace_group.buttonClicked.connect(lambda _b: self.replan())
        self.whole_music.toggled.connect(lambda _on: self.replan())
        self.punch_box.toggled.connect(lambda _on: self.replan())
        self.other_button.clicked.connect(self.other_version)
        self.change_button.clicked.connect(self.change_selected_shot)
        self.earlier_button.clicked.connect(lambda: self.move_selected_cut(-1))
        self.later_button.clicked.connect(lambda: self.move_selected_cut(1))
        self.strip.shotSelected.connect(lambda _i: self._update_retouch())
        self._update_retouch()
        self.music_combo.currentIndexChanged.connect(lambda _i: self._selection_changed())
        self.rush_list.itemChanged.connect(lambda _item: self._selection_changed())
        self.populate()

    @staticmethod
    def _title(text: str) -> QLabel:
        label = QLabel(text)
        label.setStyleSheet("font-weight:650;margin-top:6px;")
        return label

    # -- choix --------------------------------------------------------------------------

    def populate(self, *, music_id: str | None = None, checked: set[str] | None = None) -> None:
        media = list(self.controller.project.media.values())
        previous_music = music_id or self.music_id()
        previous_checked = checked if checked is not None else set(self.rush_ids()) if self.rush_list.count() else None
        self.music_combo.blockSignals(True)
        self.music_combo.clear()
        for item in media:
            if item.has_audio and not item.has_video:
                self.music_combo.addItem(f"♪  {item.filename}", item.id)
        if previous_music:
            index = self.music_combo.findData(previous_music)
            if index >= 0:
                self.music_combo.setCurrentIndex(index)
        self.music_combo.blockSignals(False)
        self.rush_list.blockSignals(True)
        self.rush_list.clear()
        for item in media:
            if not item.has_video:
                continue
            duration = "photo" if item.is_image else format_seconds(item.duration_us / 1_000_000)
            row = QListWidgetItem(f"{item.filename}  —  {duration}")
            row.setData(Qt.ItemDataRole.UserRole, item.id)
            row.setFlags(row.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            on = previous_checked is None or item.id in previous_checked
            if not item.is_online:
                on = False
                row.setText(row.text() + "  (introuvable)")
                row.setFlags(row.flags() & ~Qt.ItemFlag.ItemIsEnabled)
            row.setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
            self.rush_list.addItem(row)
        self.rush_list.blockSignals(False)
        self._selection_changed()

    def music_id(self) -> str | None:
        data = self.music_combo.currentData()
        return str(data) if data else None

    def rush_ids(self) -> list[str]:
        ids = []
        for row in range(self.rush_list.count()):
            item = self.rush_list.item(row)
            if item.checkState() == Qt.CheckState.Checked:
                ids.append(str(item.data(Qt.ItemDataRole.UserRole)))
        return ids

    def pace(self) -> str:
        return next((k for k, b in self.pace_buttons.items() if b.isChecked()), "auto")

    def _selection_changed(self) -> None:
        media = self.controller.project.media
        rushes = [media[i] for i in self.rush_ids() if i in media]
        raw = sum(m.duration_us for m in rushes if not m.is_image) / 1_000_000
        photos = sum(1 for m in rushes if m.is_image)
        text = f"{len(rushes)} rush(s) cochés, {format_seconds(raw)} de vidéo"
        if photos:
            text += f", {photos} photo(s)"
        music_id = self.music_id()
        if music_id and music_id in media:
            minimum, ideal = footage_advice(media[music_id].duration_us / 1_000_000)
            text += f" • pour toute la musique : au moins {format_seconds(minimum)}, idéal {format_seconds(ideal)}"
        self.rush_total.setText(text)
        self.analyze_button.setEnabled(bool(music_id) and bool(rushes) and self.worker is None)
        current = (music_id, tuple(self.rush_ids()))
        if self._analyzed_for and current != self._analyzed_for:
            self.plan = None
            self.create_button.setEnabled(False)
            self.summary.setText("Choix modifié : relance l’analyse.")
            self.strip.set_plan(None, None, {})

    def _browse_music(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(
            self, "Choisir la musique", "", "Sons (*.mp3 *.wav *.m4a *.aac *.flac *.ogg *.opus *.wma *.aif *.aiff)")
        if filename:
            self.controller.import_media([filename])
            media = next((m for m in self.controller.project.media.values()
                          if Path(m.source_path) == Path(filename).resolve()), None)
            self.populate(music_id=media.id if media else None)

    def _browse_rushes(self) -> None:
        filenames, _ = QFileDialog.getOpenFileNames(
            self, "Ajouter des rushs", "",
            "Vidéos et photos (*.mp4 *.mov *.mkv *.avi *.m4v *.webm *.mts *.png *.jpg *.jpeg *.webp)")
        if filenames:
            before = set(self.rush_ids())
            self.controller.import_media(filenames)
            added = {m.id for m in self.controller.project.media.values()
                     if str(Path(m.source_path)) in {str(Path(f).resolve()) for f in filenames}}
            self.populate(checked=before | added)

    # -- analyse et plan -----------------------------------------------------------------

    def start_analysis(self) -> None:
        media = self.controller.project.media
        music_id = self.music_id()
        rushes = [media[i] for i in self.rush_ids() if i in media and media[i].is_online]
        if not music_id or not rushes:
            return
        self.worker = AnalysisWorker(media[music_id], rushes, self)
        self.worker.progressed.connect(self._progressed)
        self.worker.completed.connect(self.set_analysis)
        self.worker.failed.connect(self._failed)
        self.worker.finished.connect(self._worker_finished)
        self._analyzed_for = (music_id, tuple(self.rush_ids()))
        self.progress.setValue(0)
        self.progress.setVisible(True)
        self.analyze_button.setEnabled(False)
        self.create_button.setEnabled(False)
        self.worker.start()

    def _progressed(self, value: int, text: str) -> None:
        self.progress.setValue(int(value))
        self.progress_label.setText(text)

    def _failed(self, message: str) -> None:
        self.progress_label.setText(f"Analyse impossible : {message}")

    def _worker_finished(self) -> None:
        self.worker = None
        self.progress.setVisible(False)
        self._selection_changed()

    def set_analysis(self, music: MusicAnalysis, rushes: list[RushAnalysis]) -> None:
        self.music_analysis = music
        self.rush_analyses = list(rushes)
        self._analyzed_for = (self.music_id(), tuple(self.rush_ids()))
        elapsed = getattr(self.worker, "elapsed_s", 0.0) if self.worker is not None else 0.0
        faces = sum(1 for r in rushes if r.has_faces)
        text = f"Musique : {music.describe()}."
        if elapsed >= 1:
            text += f" Rushs analysés en {format_seconds(elapsed)}."
        if faces:
            text += f" Visages dans {faces} rush(s)."
        self.progress_label.setText(text)
        self.replan()

    def replan(self) -> None:
        if self.music_analysis is None:
            return
        started = time.monotonic()
        self.plan = plan_music_edit(self.music_analysis, self.rush_analyses, pace=self.pace(),
                                    whole_music=self.whole_music.isChecked(),
                                    variant=self.variant, punches=self.punch_box.isChecked())
        self._show_plan(started)

    def _rush_thumbnails(self) -> dict:
        """Vignettes déjà faites par la bibliothèque de médias (aucune nouvelle
        lecture de rush 4K ici)."""

        thumbs = {}
        try:
            from cuvio.services.thumbnail_service import ThumbnailService

            service = ThumbnailService()
            media = self.controller.project.media
            for analysis in self.rush_analyses:
                asset = media.get(analysis.media_id)
                if asset is None:
                    continue
                path = service.cache_path(asset)
                if path.is_file():
                    pixmap = QPixmap(str(path))
                    if not pixmap.isNull():
                        thumbs[analysis.media_id] = pixmap
        except Exception:  # noqa: BLE001 - couleurs seules
            pass
        return thumbs

    def _show_plan(self, started: float | None = None) -> None:
        if self.plan is None or self.music_analysis is None:
            return
        started = started if started is not None else time.monotonic()
        colors = {
            analysis.media_id: QColor(RUSH_COLORS[i % len(RUSH_COLORS)])
            for i, analysis in enumerate(self.rush_analyses)
        }
        self.strip.set_plan(self.music_analysis, self.plan, colors, self._rush_thumbnails())
        plan = self.plan
        self.summary.setText(plan.summary() if plan.shots else "Aucun plan possible.")
        self.advice.setText(
            f"Rushs utiles : {format_seconds(plan.footage_s)} • pour toute la musique : au moins "
            f"{format_seconds(plan.min_footage_s)}, idéal {format_seconds(plan.ideal_footage_s)}"
            + (" • pas assez pour toute la musique : Cuvio garde la meilleure partie."
               if plan.partial else "")
        )
        self.warnings.setText("\n".join(plan.warnings))
        self.create_button.setEnabled(bool(plan.shots) and self.music_id() is not None)
        self._plan_ms = (time.monotonic() - started) * 1000
        self._update_retouch()

    # -- retouches (V0.15.1) -------------------------------------------------------------

    def other_version(self) -> None:
        if self.music_analysis is None:
            return
        self.variant += 1
        self.replan()
        self.progress_label.setText(f"Version {self.variant + 1}")

    def _rush_name(self, media_id: str) -> str:
        return next((r.name for r in self.rush_analyses if r.media_id == media_id), "?")

    def _update_retouch(self) -> None:
        plan = self.plan
        index = self.strip.selected
        has_plan = plan is not None and bool(plan.shots)
        self.other_button.setEnabled(has_plan)
        valid = has_plan and 0 <= index < len(plan.shots)
        self.change_button.setEnabled(valid)
        self.earlier_button.setEnabled(valid and index < len(plan.shots) - 1)
        self.later_button.setEnabled(valid and index < len(plan.shots) - 1)
        if valid:
            shot = plan.shots[index]
            extra = " • zoom punch" if shot.punch else ""
            self.shot_label.setText(
                f"Plan {index + 1}/{len(plan.shots)} : {self._rush_name(shot.media_id)} à "
                f"{shot.source_in_s:.1f} s, {shot.duration_s:.2f} s{extra}")
        elif has_plan:
            self.shot_label.setText("Clique sur un plan de la bande pour le retoucher.")

    def change_selected_shot(self) -> None:
        if self.plan is None:
            return
        if not reassign_shot(self.plan, self.strip.selected, self.rush_analyses):
            self.shot_label.setText("Aucun autre moment libre pour ce plan.")
            return
        self._refresh_strip()

    def move_selected_cut(self, direction: int) -> None:
        if self.plan is None or self.music_analysis is None:
            return
        if not shift_cut(self.plan, self.music_analysis, self.strip.selected, direction,
                         self.rush_analyses):
            self.shot_label.setText("Impossible de décaler cette coupe (plan trop court ou "
                                    "rush trop court).")
            return
        self._refresh_strip()

    def _refresh_strip(self) -> None:
        self.strip.set_plan(self.music_analysis, self.plan, self.strip.colors)
        self.summary.setText(self.plan.summary())
        self._update_retouch()

    def create_sequence(self) -> None:
        if self.plan is None or not self.plan.shots or not self.music_id():
            return
        sequence_id = self.controller.create_music_edit(
            self.music_id(), self.plan, fill_frame=self.fill_box.isChecked(),
            ken_burns=self.photo_box.isChecked(),
            transitions=str(self.transition_combo.currentData() or ""),
            slow_motion=self.slow_box.isChecked(),
            section_markers=self.marker_box.isChecked(),
            opening_title=self.opening_edit.text(), closing_title=self.closing_edit.text())
        if sequence_id:
            self.created_sequence = sequence_id
            self.accept()

    def reject(self) -> None:  # noqa: D401 - Qt
        if self.worker is not None:
            self.worker.cancel()
            self.worker.wait(3000)
        super().reject()


__all__ = ["AnalysisWorker", "MusicEditDialog", "PlanStrip"]
