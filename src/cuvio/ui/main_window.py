from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSettings, QUrl, Qt, QTimer
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QCloseEvent,
    QDesktopServices,
    QKeySequence,
)
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QMainWindow,
    QMessageBox,
    QSizePolicy,
    QSplitter,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from cuvio import __version__
from cuvio.controllers import (
    AppController,
    AutoZoomController,
    SceneDetectionController,
    SilenceAnalysisController,
    TranscriptionController,
    ColorCorrectionController,
)
from cuvio.core.models import Project
from cuvio.core.models.transition import TRANSITION_KINDS
from cuvio.core.transition_package import (
    TRANSITION_PACKAGES,
    TransitionPackageError,
    transition_package,
)
from cuvio.infrastructure.ffmpeg_tools import FFmpegTools
from cuvio.infrastructure.live_playback_backend import LivePlaybackEngine
from cuvio.services.diagnostic_service import (
    diagnostic_bundle,
    diagnostic_log,
    diagnostic_path,
    diagnostic_project_snapshot,
)
from cuvio.services.subtitle_service import timeline_audio_signature
from cuvio.ui.export_dialog import ExportDialog
from cuvio.ui.export_queue_window import ExportQueueWindow, open_folder
from cuvio.ui.freeze_frame_dialog import FreezeFrameDialog
from cuvio.ui.ai_panel import AIPanelWidget
from cuvio.ui.clip_inspector_widget import ClipInspectorWidget
from cuvio.ui.media_library_widget import MediaLibraryWidget
from cuvio.ui.lut_browser_dialog import LutBrowserDialog
from cuvio.ui.timeline_view import SUBTITLE_TRACK_ID, TimelinePanel
from cuvio.ui.transition_properties_dialog import TransitionPropertiesDialog
from cuvio.ui.subtitle_window import SubtitleWindow
from cuvio.ui.video_monitor import VideoMonitor


VIDEO_PATTERNS = "*.mp4 *.mov *.mkv *.avi *.m4v *.webm *.mts *.m2ts *.ts *.mpg *.mpeg *.wmv *.3gp *.mxf"
SOUND_PATTERNS = "*.mp3 *.wav *.m4a *.aac *.flac *.ogg *.opus *.wma *.aif *.aiff"
IMAGE_PATTERNS = "*.png *.jpg *.jpeg *.webp"
# V0.19.0.1 : le sélecteur d'import ne listait pas les .aif/.aiff (ni .opus/.wma/.ts…).
IMPORT_FILTER = (f"Médias ({VIDEO_PATTERNS} {SOUND_PATTERNS} {IMAGE_PATTERNS});;"
                 f"Vidéos ({VIDEO_PATTERNS});;Sons ({SOUND_PATTERNS});;"
                 f"Images ({IMAGE_PATTERNS});;Tous les fichiers (*.*)")


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        from cuvio.ui.screen_fit import fit_window

        fit_window(self, 1320, 820, 760, 520)

        self._import_job = None
        self.media_widget = MediaLibraryWidget()
        self.inspector_widget = ClipInspectorWidget()
        self.ai_panel = AIPanelWidget()
        self.text_widget = self.inspector_widget.title_page
        self.monitor = VideoMonitor()
        self.timeline_panel = TimelinePanel()
        self._timeline_maximized = False
        self._timeline_restore_sizes: list[int] = []

        # The timeline spans the window. Side panels only share the upper
        # workspace with the monitor; neither consumes the track area.
        self.sidebar_tabs = QTabWidget()
        self.sidebar_tabs.setObjectName("sourceTabs")
        self.sidebar_tabs.setDocumentMode(True)
        self.sidebar_tabs.setMinimumWidth(215)
        self.sidebar_tabs.setSizePolicy(
            QSizePolicy.Policy.Ignored,
            QSizePolicy.Policy.Expanding,
        )
        self.sidebar_tabs.tabBar().setExpanding(True)
        self.sidebar_tabs.setUsesScrollButtons(False)
        self.sidebar_tabs.addTab(self.media_widget, "Médias")
        # V0.17.0 : bibliothèque de sons (pack Cuvio + Ma bibliothèque).
        from cuvio.ui.sound_library_widget import SoundLibraryWidget

        self.sound_widget = SoundLibraryWidget()
        self.sidebar_tabs.addTab(self.sound_widget, "Sons")
        # V0.14.6 : l'Assistant et le mode Simple sont retirés ; l'onglet IA
        # montre les outils en grille (deux par ligne).
        self.ai_tab = QWidget()
        ai_tab_layout = QVBoxLayout(self.ai_tab)
        ai_tab_layout.setContentsMargins(0, 0, 0, 0)
        ai_tab_layout.setSpacing(0)
        ai_tab_layout.addWidget(self.ai_panel, 1)
        self.ai_tab_layout = ai_tab_layout
        self.sidebar_tabs.addTab(self.ai_tab, "IA")

        self.inspector_tabs = self.inspector_widget.tabs
        self.inspector_widget.setMinimumWidth(300)

        self.workspace_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.workspace_splitter.setObjectName("workspaceSplitter")
        self.workspace_splitter.setChildrenCollapsible(True)
        self.workspace_splitter.setHandleWidth(6)
        self.workspace_splitter.addWidget(self.sidebar_tabs)
        self.workspace_splitter.addWidget(self.monitor)
        self.workspace_splitter.addWidget(self.inspector_widget)
        self.workspace_splitter.setStretchFactor(0, 0)
        self.workspace_splitter.setStretchFactor(1, 1)
        self.workspace_splitter.setStretchFactor(2, 0)
        self.workspace_splitter.setSizes([292, 668, 348])
        self.workspace_splitter.setCollapsible(1, False)

        self.center_splitter = QSplitter(Qt.Orientation.Vertical)
        self.center_splitter.setObjectName("centerSplitter")
        self.center_splitter.setHandleWidth(6)
        self.center_splitter.addWidget(self.workspace_splitter)
        self.center_splitter.addWidget(self.timeline_panel)
        self.center_splitter.setChildrenCollapsible(False)
        self.center_splitter.setStretchFactor(0, 3)
        self.center_splitter.setStretchFactor(1, 1)
        self.center_splitter.setSizes([500, 285])

        central = QWidget()
        central_layout = QVBoxLayout(central)
        central_layout.setContentsMargins(0, 0, 0, 0)
        central_layout.addWidget(self.center_splitter)
        self.setCentralWidget(central)

        self.playback = LivePlaybackEngine(self)
        self.controller = AppController(self.playback, self)
        from cuvio.ui.sound_preview import SoundPreviewPlayer

        self.sound_preview = SoundPreviewPlayer(self.playback, self)
        self.sound_widget.set_preview_player(self.sound_preview)
        self.silence_controller = SilenceAnalysisController(self)
        self.autozoom_controller = AutoZoomController(self)
        self.scene_detection_controller = SceneDetectionController(self)
        from cuvio.controllers.stabilization_controller import StabilizationController

        self.stabilization_controller = StabilizationController(self)
        self._stabilize_modes: dict[str, str] = {}
        from cuvio.controllers.face_blur_controller import FaceBlurController

        self.face_blur_controller = FaceBlurController(self)
        from cuvio.controllers.subject_cutout_controller import SubjectCutoutController

        self.cutout_controller = SubjectCutoutController(self)
        self._cutout_requests: dict[str, dict] = {}
        from cuvio.controllers.subject_tracking_controller import SubjectTrackingController

        self.subject_controller = SubjectTrackingController(self)
        # V0.8.3 : sujet dessiné (clip, rectangle de l'image source) puis suivi.
        self._subject: dict = {}
        self.transcription_controller = TranscriptionController(self)
        # V0.13.0 : traduction hors ligne des sous-titres.
        from cuvio.controllers.translation_controller import TranslationController

        self.translation_controller = TranslationController(parent=self)
        # V0.13.3 : qui parle ?
        from cuvio.controllers.speaker_controller import SpeakerController

        self.speaker_controller = SpeakerController(parent=self)
        from cuvio.controllers.voice_controller import VoiceController

        self.voice_controller = VoiceController(parent=self)   # V0.13.5
        self._detect_speakers_after_transcription = False
        self._lyrics_pending = False
        self.color_controller = ColorCorrectionController(self)
        self._auto_color_intensity_by_clip: dict[str, float] = {}
        self.subtitle_window = SubtitleWindow(self)
        # V0.13.1 : montage par le texte.
        from cuvio.ui.text_edit_window import TextEditWindow

        self.text_edit_window = TextEditWindow(self)
        self._transcription_timeline_signature = ""
        self._build_actions()
        self._build_menus()
        self._connect_signals()
        self.inspector_widget.set_lut_library(self.controller.available_luts())

        self._on_project_changed(self.controller.project)
        self.media_widget.set_media(self.controller.project.media)
        self._selection_changed([])
        self._history_changed(False, False, "", "")
        self.statusBar().showMessage(self._startup_status(), 8000)
        self._setup_export_queue()
        from cuvio.ui.claude_link import ClaudeLink

        self.claude_link = ClaudeLink(self)   # V0.18.0
        # V0.18.12 : la session précédente s'est-elle mal terminée ?
        try:
            self._previous_session = self.controller.autosave_manager.start_session(__version__)
        except Exception:  # noqa: BLE001
            self._previous_session = None
        if self._previous_session:
            diagnostic_log("previous_session_crash", **{
                k: self._previous_session.get(k) for k in ("version", "started")})
        QTimer.singleShot(0, self._offer_recovery)
        # V0.14.5 : visite guidée au premier lancement.
        QTimer.singleShot(900, self._maybe_start_tour)

    # -- V0.14.0 : registre de commandes -------------------------------------------

    def _need_clip(self) -> str | None:
        return None if self.timeline_panel.selected_clip_ids else "Sélectionne d’abord un clip dans la timeline."

    def _need_timeline_clip(self) -> str | None:
        return None if self.controller.project.timeline.clips else "Ajoute d’abord un clip à la timeline."

    def _need_media(self) -> str | None:
        return None if self.media_widget.selected_media_ids else "Choisis d’abord un média dans l’onglet Médias."

    def _delete_reason(self) -> str | None:
        panel = self.timeline_panel
        if panel.selected_clip_ids or panel.selected_title_id or panel.selected_subtitle_id:
            return None
        return "Sélectionne d’abord un clip, un titre ou un sous-titre."

    def _ripple_delete_reason(self) -> str | None:
        return self._need_clip()

    # -- V0.14.1 : aides des commandes de clip -------------------------------------

    def _selected_clips(self) -> list:
        ids = set(self.timeline_panel.selected_clip_ids)
        return [clip for clip in self.controller.project.timeline.clips if clip.id in ids]

    def _clip_media(self, clip):
        return self.controller.project.media.get(clip.media_id)

    def _is_video_clip(self, clip) -> bool:
        media = self._clip_media(clip)
        return bool(
            media is not None and media.has_video
            and self.controller.project.timeline.is_video_track(clip.track)
        )

    def _need_audio_clip(self) -> str | None:
        clips = self._selected_clips()
        if not clips:
            return "Sélectionne d’abord un clip dans la timeline."
        if not any((self._clip_media(c) is not None and self._clip_media(c).has_audio) for c in clips):
            return "Ce clip n’a pas de son."
        return None

    def _need_video_clip(self) -> str | None:
        clips = self._selected_clips()
        if not clips:
            return "Sélectionne d’abord un clip dans la timeline."
        if not any(self._is_video_clip(c) for c in clips):
            return "Cette commande concerne les clips vidéo ou image."
        return None

    def _mute_label(self) -> str:
        clips = [c for c in self._selected_clips()
                 if self._clip_media(c) is not None and self._clip_media(c).has_audio]
        return "Réactiver le son" if clips and all(c.muted for c in clips) else "Mettre le clip en muet"

    def _toggle_selected_mute(self) -> None:
        clips = [c for c in self._selected_clips()
                 if self._clip_media(c) is not None and self._clip_media(c).has_audio]
        if not clips:
            return
        target = not all(c.muted for c in clips)
        for clip in clips:
            if clip.muted != target:
                self.controller.set_clip_muted(clip.id, target)

    def _for_selected_video(self, action) -> None:
        for clip in [c for c in self._selected_clips() if self._is_video_clip(c)]:
            action(clip)

    def _show_clip_properties(self) -> None:
        self.inspector_widget.show()
        self.inspector_tabs.setCurrentIndex(0)
        self.commands.request_refresh()

    def _seek_clip_start(self) -> None:
        clips = self._selected_clips()
        if clips:
            self.playback.seek_timeline(min(c.timeline_start_us for c in clips))

    def _gap_before_reason(self) -> str | None:
        clips = self._selected_clips()
        if len(clips) != 1:
            return "Sélectionne un seul clip."
        if self.timeline_panel.view._gap_before(clips[0]) <= 0:
            return "Il n’y a pas d’espace avant ce clip."
        return None

    def _close_gap_before_selected(self) -> None:
        clips = self._selected_clips()
        if len(clips) == 1:
            self.controller.close_gap_before(clips[0].id)

    def _trim_reason(self) -> str | None:
        position = int(self.playback.timeline_position_us)
        selected = self._selected_clips()
        if selected:
            if any(c.timeline_start_us < position < c.timeline_end_us for c in selected):
                return None
            return "Place la tête de lecture à l’intérieur du clip sélectionné."
        if self.controller.project.timeline.clip_at(position) is not None:
            return None
        return "Place la tête de lecture à l’intérieur d’un clip."

    def _ripple_trim(self, side: str) -> None:
        self.controller.ripple_trim_to(
            self.playback.timeline_position_us, side,
            self.timeline_panel.selected_clip_ids or None,
        )

    def _open_shortcut_sheet(self) -> None:
        from cuvio.ui.shortcut_editor import ShortcutSheet

        dialog = ShortcutSheet(self.commands, self)
        dialog.exec()
        if dialog.edit_requested:
            self._open_shortcut_editor()

    def _open_shortcut_editor(self) -> None:
        from cuvio.ui.shortcut_editor import ShortcutEditor

        dialog = ShortcutEditor(self.commands, self)
        dialog.exec()
        self.commands.request_refresh()

    # -- V0.14.3 : médias manquants -------------------------------------------------

    def _need_missing_media(self) -> str | None:
        return None if self.controller.missing_media_ids() else "Aucun média ne manque."

    def _need_missing_selected(self) -> str | None:
        ids = self.media_widget.selected_media_ids
        if len(ids) != 1:
            return "Choisis un seul média marqué MANQUANT."
        media = self.controller.project.media.get(ids[0])
        if media is None or media.is_online:
            return "Ce média est bien présent sur le disque."
        return None

    def _need_timeline_or_media(self) -> str | None:
        return None if self.controller.project.media else "Importe d’abord des médias."

    def _relink_missing_media(self) -> None:
        missing = self.controller.missing_media_ids()
        if not missing:
            return
        first = self.controller.project.media[missing[0]]
        start = str(Path(first.source_path).parent)
        folder = QFileDialog.getExistingDirectory(
            self, f"Dossier où chercher les {len(missing)} média(s) manquant(s)",
            start if Path(start).is_dir() else "")
        if folder:
            self.controller.relink_media_folder(folder)
            self.commands.request_refresh()

    def _relink_selected_media(self) -> None:
        ids = self.media_widget.selected_media_ids
        if len(ids) != 1:
            return
        media = self.controller.project.media.get(ids[0])
        if media is None:
            return
        filename, _ = QFileDialog.getOpenFileName(
            self, f"Retrouver « {media.filename} »", "",
            f"{media.filename};;Tous les fichiers (*.*)")
        if filename:
            self.controller.relink_media(media.id, filename)
            self.commands.request_refresh()

    def _collect_project(self) -> None:
        """Copie les médias dans « <projet>_medias » à côté du projet, puis
        enregistre : le dossier se déplace d'un bloc."""

        from cuvio.services.media_relink import collection_folder, plan_collection

        if self.controller.project_path is None:
            QMessageBox.information(
                self, "Rassembler le projet",
                "Enregistre d’abord le projet : les médias seront copiés à côté de lui.")
            if not self._save_project_as():
                return
        destination = collection_folder(self.controller.project_path)
        items, skipped = plan_collection(self.controller.project, destination)
        total_mb = sum(item.size for item in items) / 1_048_576
        if not items:
            self.statusBar().showMessage(
                "Tous les médias sont déjà dans le dossier du projet.", 6000)
            return
        answer = QMessageBox.question(
            self, "Rassembler le projet",
            f"Copier {len(items)} média(s) ({total_mb:,.0f} Mo) dans\n{destination}\n"
            + (f"\n{len(skipped)} média(s) manquant(s) ne seront pas copiés.\n" if skipped else "")
            + "\nLe projet pointera ensuite vers ces copies et sera enregistré.",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._run_collection(items)

    def _run_collection(self, items) -> None:
        from PySide6.QtCore import QThread, Signal
        from PySide6.QtWidgets import QProgressDialog

        from cuvio.services.media_relink import copy_collection

        dialog = QProgressDialog("Copie des médias…", "Arrêter", 0, 100, self)
        dialog.setWindowTitle("Rassembler le projet")
        dialog.setMinimumDuration(0)
        dialog.setAutoClose(False)
        dialog.setAutoReset(False)

        class _Worker(QThread):
            progressed = Signal(int, str)
            done = Signal(object)

            def __init__(self, items, parent) -> None:
                super().__init__(parent)
                self.items = items
                self.stop = False

            def run(self) -> None:
                mapping = copy_collection(
                    self.items,
                    progress=lambda p, _i, name: self.progressed.emit(p, name),
                    cancelled=lambda: self.stop,
                )
                self.done.emit(mapping)

        worker = _Worker(list(items), self)
        self._collect_worker = worker

        def progressed(value: int, name: str) -> None:
            dialog.setValue(value)
            if name:
                dialog.setLabelText(f"Copie de {name}…")

        def finished(mapping: dict) -> None:
            dialog.close()
            count = self.controller.apply_media_paths(mapping, label="Projet rassemblé")
            if count:
                self.controller.save_project()
            self.statusBar().showMessage(
                f"{count} média(s) rassemblé(s) à côté du projet."
                + (" Copie interrompue." if worker.stop else ""), 8000)
            self.commands.request_refresh()
            self._collect_worker = None

        worker.progressed.connect(progressed)
        worker.done.connect(finished)
        dialog.canceled.connect(lambda: setattr(worker, "stop", True))
        worker.start()
        dialog.exec()

    # -- V0.14.4 : modèles, Mes styles, marqueurs -----------------------------------------

    def _new_project_from_template(self, key: str) -> None:
        self.inspector_widget.flush_title_edit()
        if self._confirm_discard_changes():
            self.silence_controller.cancel()
            self.ai_panel.clear_result()
            self.scene_detection_controller.cancel()
            self.transcription_controller.cancel()
            self.ai_panel.clear_scene_result()
            self._subject_clear()
            self.controller.new_project_from_template(key)

    def _need_markers(self) -> str | None:
        return None if self.controller.project.markers else "Pose d’abord un marqueur (M)."

    def _need_marker_here(self) -> str | None:
        if not self.controller.project.markers:
            return "Pose d’abord un marqueur (M)."
        if self.controller.marker_at(int(self.playback.timeline_position_us)) is None:
            return "Place la tête de lecture sur un marqueur."
        return None

    def _add_marker(self) -> None:
        marker = self.controller.add_marker()
        if marker is not None and not marker.name:
            self.statusBar().showMessage(
                "Marqueur posé. Double-clique dessus dans la règle pour le nommer.", 5000)

    def _rename_marker_at_playhead(self) -> None:
        marker = self.controller.marker_at(int(self.playback.timeline_position_us))
        if marker is not None:
            self._edit_marker(marker.id)

    def _edit_marker(self, marker_id: str) -> None:
        from PySide6.QtWidgets import QInputDialog

        marker = self.controller._marker(marker_id)
        if marker is None:
            return
        self.playback.seek_timeline(int(marker.time_us))
        name, ok = QInputDialog.getText(
            self, "Marqueur", "Nom du chapitre :", text=marker.name)
        if ok:
            self.controller.rename_marker(marker_id, name.strip())

    def _show_chapters(self) -> None:
        from cuvio.ui.styles_dialog import ChaptersDialog

        result = self.controller.youtube_chapters_text()
        dialog = ChaptersDialog(result, self)
        dialog.exec()

    def _open_my_styles(self) -> None:
        from cuvio.ui.styles_dialog import MyStylesDialog

        ids = self.timeline_panel.selected_clip_ids
        dialog = MyStylesDialog(
            self.controller, self,
            title_id=self.timeline_panel.selected_title_id,
            clip_id=ids[0] if len(ids) == 1 else None,
        )
        dialog.exec()

    # -- V0.14.5 : écran vide utile, exemple, visite guidée --------------------------

    def _refresh_recent_projects(self) -> None:
        """Fichier › Projets récents (V0.14.6, remplace l'écran « Commencer »)."""

        from cuvio.services.recent_projects import recent_projects

        menu = getattr(self, "recent_menu", None)
        if menu is None:
            return
        menu.clear()
        current = self.controller.project_path
        paths = [p for p in recent_projects() if current is None or p != current]
        for path in paths:
            name = Path(path).name
            for suffix in (".cuvio.json", ".cutdeck.json", ".json"):
                if name.lower().endswith(suffix):
                    name = name[: -len(suffix)]
                    break
            action = menu.addAction(name)
            action.setToolTip(str(path))
            action.triggered.connect(lambda _checked=False, p=str(path): self._open_recent_project(p))
        menu.setEnabled(bool(paths))
        if not paths:
            menu.addAction("Aucun projet récent").setEnabled(False)

    def _build_recent_menu(self) -> None:
        file_menu = self.menus.get("Fichier") if hasattr(self, "menus") else None
        if file_menu is None:
            return
        open_action = self.commands.action("file.open")
        from PySide6.QtWidgets import QMenu

        self.recent_menu = QMenu("Projets récents", file_menu)
        actions = file_menu.actions()
        anchor = None
        if open_action is not None and open_action in actions:
            index = actions.index(open_action)
            anchor = actions[index + 1] if index + 1 < len(actions) else None
        if anchor is not None:
            file_menu.insertMenu(anchor, self.recent_menu)
        else:
            file_menu.addMenu(self.recent_menu)
        self.controller.recentProjectsChanged.connect(self._refresh_recent_projects)
        self._refresh_recent_projects()

    def _open_recent_project(self, path: str) -> None:
        if not Path(path).is_file():
            from cuvio.services.recent_projects import forget_project

            forget_project(path)
            self._refresh_recent_projects()
            self.statusBar().showMessage("Ce projet n’existe plus à cet endroit.", 6000)
            return
        if not self._confirm_discard_changes():
            return
        self.controller.open_project(path)

    def _example_reason(self) -> str | None:
        from cuvio.services.examples import example_video

        return None if example_video() is not None else \
            "La vidéo d’exemple est introuvable (dossier « exemples » de Cuvio)."

    def _open_example(self) -> None:
        self.inspector_widget.flush_title_edit()
        if not self._confirm_discard_changes():
            return
        self.silence_controller.cancel()
        self.ai_panel.clear_result()
        self.scene_detection_controller.cancel()
        self.transcription_controller.cancel()
        self.ai_panel.clear_scene_result()
        self._subject_clear()
        if self.controller.open_example_project():
            clips = self.controller.project.timeline.clips
            if clips:
                self.timeline_panel.view.select_clip_ids([clips[0].id])

    def tour_steps(self) -> list:
        from cuvio.ui.guided_tour import TourStep

        def show_media() -> None:
            self.sidebar_tabs.show()
            self.sidebar_tabs.setCurrentWidget(self.media_widget)

        def show_assistant() -> None:
            self.sidebar_tabs.show()
            self.sidebar_tabs.setCurrentWidget(self.ai_tab)

        return [
            TourStep(
                "1. Tes médias",
                "Importe tes vidéos, sons et images (Ctrl+I) ou glisse-les ici. "
                "Pas de fichier sous la main ? Ouvre l’exemple.",
                lambda: self.sidebar_tabs, prepare=show_media,
                action=("▶  Ouvrir l’exemple", lambda: self.commands.trigger("help.example")),
            ),
            TourStep(
                "2. La timeline",
                "Glisse un média ici. C coupe à la tête de lecture, Suppr supprime, "
                "Maj+Suppr supprime et raccorde, Q / W rognent jusqu’à la tête. "
                "Clic droit : tout ce qu’on peut faire à cet endroit.",
                lambda: self.timeline_panel,
            ),
            TourStep(
                "3. Le lecteur",
                "Espace lit et met en pause, ← → avancent d’une image, Début / Fin. "
                "Ce que tu vois ici est exactement ce qui sera exporté.",
                lambda: self.monitor,
            ),
            TourStep(
                "4. Les outils IA",
                "Silences, scènes, autozoom, voix propre, stabilisation, visages, détourage… "
                "Choisis un clip puis un outil ; « ← Outils IA » pour revenir. "
                "Tout s’annule avec Ctrl+Z.",
                lambda: self.sidebar_tabs, prepare=show_assistant,
            ),
            TourStep(
                "5. Trouver et exporter",
                "Ctrl+K : tape ce que tu veux faire (« exporter », « marqueur »…). "
                "? montre les raccourcis. Ctrl+E pour exporter.",
                lambda: None,
            ),
        ]

    def start_tour(self) -> None:
        from cuvio.ui.guided_tour import GuidedTour

        if self._timeline_maximized:
            self._toggle_timeline_maximized()
        tour = getattr(self, "tour", None)
        if tour is None:
            self.tour = GuidedTour(self, self.tour_steps())
            self.tour.finished.connect(lambda done: self.statusBar().showMessage(
                "Visite terminée. Aide › Visite guidée pour la revoir." if done
                else "Visite passée. Aide › Visite guidée pour la reprendre.", 6000))
        self.tour.start(0)

    def _maybe_start_tour(self) -> None:
        import os

        from cuvio.ui.guided_tour import tour_done

        if os.environ.get("CUVIO_NO_TOUR") or tour_done():
            return
        self.start_tour()

    MENU_PLACES = {
        **{cid: "Édition" for cid in (
            "edit.undo", "edit.redo", "edit.cut", "edit.copy", "edit.paste",
            "edit.paste_color", "edit.select_all", "edit.delete", "edit.ripple_delete")},
        **{cid: "Montage/Lecture et navigation" for cid in (
            "play.toggle", "play.step_back", "play.step_forward", "play.step_back_5",
            "play.step_forward_5", "play.start", "play.end", "play.prev_edit", "play.next_edit")},
        **{cid: "Montage/Espace de travail" for cid in ("work.start", "work.end", "work.clear")},
        **{cid: "Montage/Marqueurs" for cid in (
            "marker.add", "marker.rename", "marker.remove", "marker.prev", "marker.next")},
        "file.chapters": "Montage/Marqueurs",
        # V0.22 : réglages automatiques regroupés (menu Montage pas trop long)
        "timeline.auto_blur": "Montage/Automatismes",
        "transition.auto_sound": "Montage/Automatismes",
    }

    def _load_montage_preferences(self) -> None:
        try:
            self.controller.auto_background_blur = bool(
                QSettings().value("montage/fond_flou_auto", True, type=bool))
            from cuvio.ui.transition_library_widget import SOUND_SETTINGS

            self.controller.auto_transition_sound = SOUND_SETTINGS.enabled()
            SOUND_SETTINGS.changed.connect(self._transition_sound_changed)
            SOUND_SETTINGS.removeRequested.connect(self.controller.remove_transition_sounds)
        except Exception:  # noqa: BLE001
            pass

    def _register_commands(self) -> None:
        """Toutes les commandes de la fenêtre, dans l'ordre des menus. Rien n'existe
        en dehors : menus, raccourcis, palette Ctrl+K et infobulles en viennent."""

        from cuvio.core.commands import CommandRegistry
        from cuvio.ui.command_center import CommandCenter

        registry = CommandRegistry()
        self.commands = CommandCenter(self, registry)
        self._load_montage_preferences()
        add = registry.add
        controller = self.controller
        history = controller.history

        # ---- Fichier -------------------------------------------------------
        add("file.new", "Nouveau projet", "Fichier", self._new_project,
            shortcuts="Ctrl+N", menu="Fichier", icon="🗎")
        from cuvio.services.project_templates import TEMPLATES

        for item in TEMPLATES:
            add(f"file.new_{item.key}", f"Nouveau projet : {item.label}", "Fichier",
                lambda key=item.key: self._new_project_from_template(key),
                menu="Fichier/Nouveau projet à partir d’un modèle",
                icon=item.icon, description=item.description,
                keywords=f"modèle template {item.description}")
        add("file.music_edit", "Nouveau montage sur la musique…", "Fichier",
            self._open_music_edit, shortcuts="Ctrl+Alt+B", menu="Fichier", icon="♫",
            description="Choisis une musique et des rushs : coupes sur les temps, meilleurs "
                        "moments, rythme qui suit la musique. Crée une séquence.",
            keywords="clip rythme beat temps automatique rushs musique montage auto bpm")
        add("file.open", "Ouvrir un projet…", "Fichier", self._open_project,
            shortcuts="Ctrl+O", menu="Fichier", icon="📂")
        add("file.import_project", "Importer un projet…", "Fichier", self._import_project,
            shortcuts="Ctrl+Alt+I", menu="Fichier", icon="⧉",
            description="Ajoute les séquences et les médias d’un autre projet à celui-ci : "
                        "Cuvio, Premiere Pro (.prproj) ou XML Premiere / DaVinci.",
            keywords="séquence fusionner combiner autre projet premiere prproj davinci xml")
        add("file.save", "Enregistrer", "Fichier", self._save_project,
            shortcuts="Ctrl+S", menu="Fichier", separator_before=True, icon="💾")
        add("file.save_as", "Enregistrer sous…", "Fichier", self._save_project_as,
            shortcuts="Ctrl+Shift+S", menu="Fichier")
        add("media.import", "Importer des médias…", "Médias", self._import_media,
            shortcuts="Ctrl+I", menu="Fichier", separator_before=True, icon="⤓",
            keywords="ajouter vidéo image son fichier")
        add("sounds.show", "Bibliothèque de sons", "Médias", self._show_sound_library,
            menu="Fichier", icon="♪",
            keywords="sons bruitages effets sonores mèmes whoosh pack bibliothèque sfx")
        add("sounds.online", "Sons et musiques en ligne", "Médias", self._show_online_sounds,
            menu="Fichier", icon="🌐",
            keywords="freesound openverse jamendo internet télécharger bruitages musique libre "
                     "sfx chercher web")
        add("sounds.add_files", "Ajouter des sons à Ma bibliothèque…", "Médias",
            lambda: self.sound_widget.add_files_dialog(), menu="Fichier",
            keywords="bruitages importer copier mèmes sfx")
        add("sounds.open_folder", "Ouvrir le dossier Ma bibliothèque", "Médias",
            lambda: self.sound_widget.open_folder(), keywords="sons dossier explorateur")
        add("media.to_sound_library", "Copier dans Ma bibliothèque (sons)", "Médias",
            self._copy_media_to_sound_library, enabled=self._need_media,
            keywords="sons bruitages garder réutiliser mèmes")
        add("media.relink_folder", "Retrouver les médias manquants…", "Médias",
            self._relink_missing_media, menu="Fichier", enabled=self._need_missing_media,
            icon="⚠", keywords="relier déplacé introuvable dossier hors ligne")
        add("media.relink_one", "Retrouver ce média…", "Médias", self._relink_selected_media,
            enabled=self._need_missing_selected, keywords="relier fichier introuvable")
        add("file.collect", "Rassembler le projet…", "Fichier", self._collect_project,
            menu="Fichier", enabled=self._need_timeline_or_media,
            keywords="copier médias dossier archiver déplacer sauvegarde")
        add("file.export", "Exporter…", "Fichier", self._export_project,
            shortcuts="Ctrl+E", menu="Fichier", enabled=self._need_timeline_clip, icon="⬆",
            keywords="rendu mp4 vidéo finale")
        add("file.export_frame", "Exporter l’image affichée…", "Fichier", self._export_frame,
            menu="Fichier", enabled=self._need_timeline_clip, keywords="capture photo png jpg")
        add("file.export_queue", "File d’exports…", "Fichier", self._show_export_queue,
            shortcuts="Ctrl+Shift+E", menu="Fichier")
        # V0.23 : échange avec Premiere Pro / DaVinci Resolve
        add("file.export_xml", "Exporter vers Premiere / DaVinci (XML)…", "Fichier",
            lambda: __import__("cuvio.ui.pro_tools", fromlist=["x"]).export_xml(self),
            menu="Fichier", separator_before=True, enabled=self._need_timeline_clip, icon="⇄",
            description="Le montage en XML (Final Cut Pro 7) : Premiere Pro et DaVinci Resolve "
                        "l'ouvrent avec les mêmes plans, sons, vitesses, cadrages et fondus.",
            keywords="premiere davinci resolve xml fcp final cut échange export timeline edl")
        add("file.import_xml", "Importer un montage Premiere / DaVinci…", "Fichier",
            lambda: __import__("cuvio.ui.pro_tools", fromlist=["x"]).import_xml(self),
            menu="Fichier", icon="⇄",
            description="Ouvre un projet Premiere Pro (.prproj), un XML de Premiere "
                        "(Final Cut Pro XML) ou de DaVinci Resolve (FCP 7 XML ou FCPXML) dans "
                        "une nouvelle séquence.",
            keywords="premiere davinci resolve xml fcpxml prproj fcp final cut importer timeline")
        add("file.import_transition", "Installer une transition V2…", "Fichier",
            self._import_transition_package, keywords="package effet")
        add("file.quit", "Quitter", "Fichier", self.close,
            shortcuts="Ctrl+Q", menu="Fichier", separator_before=True)

        # ---- Montage (édition) -----------------------------------------------
        add("edit.undo", "Annuler", "Édition", self._undo_project,
            shortcuts="Ctrl+Z", menu="Montage", application_wide=True, isolatable=True,
            enabled=lambda: None if history.can_undo else "Il n’y a rien à annuler.",
            dynamic_label=lambda: f"Annuler {history.undo_label}" if history.undo_label else "Annuler",
            icon="↶")
        add("edit.redo", "Rétablir", "Édition", self._redo_project,
            shortcuts=("Ctrl+Y", "Ctrl+Shift+Z"), menu="Montage", application_wide=True,
            isolatable=True,
            enabled=lambda: None if history.can_redo else "Il n’y a rien à rétablir.",
            dynamic_label=lambda: f"Rétablir {history.redo_label}" if history.redo_label else "Rétablir",
            icon="↷")
        add("edit.cut", "Couper les clips", "Édition", self._cut_selected,
            shortcuts="Ctrl+X", menu="Montage", separator_before=True, application_wide=True,
            isolatable=True, enabled=self._need_clip)
        add("edit.copy", "Copier les clips", "Édition", self._copy_selected,
            shortcuts="Ctrl+C", menu="Montage", application_wide=True, isolatable=True,
            enabled=self._need_clip)
        add("edit.paste", "Coller à la tête", "Édition", self._paste_at_playhead,
            shortcuts="Ctrl+V", menu="Montage", application_wide=True, isolatable=True,
            enabled=lambda: None if controller.clipboard_has_clips
            else "Rien à coller : copie d’abord des clips.")
        add("edit.paste_color", "Coller la couleur sur la sélection", "Édition",
            self._paste_color_to_selection, shortcuts="Ctrl+Shift+V", menu="Montage",
            application_wide=True, enabled=self._need_clip)
        add("edit.select_all", "Tout sélectionner", "Édition", self.timeline_panel.select_all_clips,
            shortcuts="Ctrl+A", menu="Montage", application_wide=True, isolatable=True)
        add("clip.split", "Couper à la tête", "Timeline", self._split_selected_at_playhead,
            shortcuts="C", menu="Montage", separator_before=True, application_wide=True,
            isolatable=True, enabled=self._need_timeline_clip, icon="✂",
            keywords="scinder diviser découper lame")
        add("work.start", "Début de l’espace de travail", "Timeline",
            lambda: controller.set_work_area(start_us=int(self.playback.timeline_position_us)),
            shortcuts=("A", "I"), menu="Montage", application_wide=True,
            keywords="marquer entrée in point")
        add("work.end", "Fin de l’espace de travail", "Timeline",
            lambda: controller.set_work_area(end_us=int(self.playback.timeline_position_us)),
            shortcuts=("Z", "O"), menu="Montage", application_wide=True,
            keywords="marquer sortie out point")
        add("work.clear", "Retirer l’espace de travail", "Timeline",
            lambda: controller.set_work_area(clear=True),
            shortcuts="Ctrl+Shift+X", menu="Montage", application_wide=True)
        add("clip.freeze", "Arrêt sur image…", "Timeline", self._create_freeze_frame,
            shortcuts="Shift+F", menu="Montage", application_wide=True,
            enabled=self._need_timeline_clip, keywords="figer pause image")
        add("clip.trim_before", "Supprimer le début jusqu’à la tête et raccorder", "Timeline",
            lambda: self._ripple_trim("before"), shortcuts="Q", menu="Montage",
            application_wide=True, isolatable=True, enabled=self._trim_reason, icon="⇤",
            keywords="rogner couper début ripple trim")
        add("clip.trim_after", "Supprimer la fin depuis la tête et raccorder", "Timeline",
            lambda: self._ripple_trim("after"), shortcuts="W", menu="Montage",
            application_wide=True, isolatable=True, enabled=self._trim_reason, icon="⇥",
            keywords="rogner couper fin ripple trim")
        add("edit.delete", "Supprimer — garder l’espace", "Édition", self._delete_selected,
            shortcuts="Delete", menu="Montage", application_wide=True, isolatable=True,
            enabled=self._delete_reason, icon="🗑", keywords="effacer retirer clip")
        add("edit.ripple_delete", "Supprimer + raccorder", "Édition",
            lambda: self._delete_selected(ripple=True), shortcuts="Shift+Delete",
            menu="Montage", application_wide=True, isolatable=True,
            enabled=self._ripple_delete_reason, keywords="effacer retirer boucher trou")
        add("play.toggle", "Lecture / Pause", "Lecture", self.playback.toggle,
            shortcuts="Space", menu="Montage", separator_before=True, application_wide=True,
            isolatable=True, icon="▶", keywords="play jouer arrêter")
        add("tool.text", "Outil Texte", "Texte", self._activate_text_tool,
            shortcuts="T", menu="Montage", application_wide=True, icon="T",
            keywords="titre écrire")
        add("play.step_back", "Image précédente", "Lecture",
            lambda: controller.step_playhead(-1), shortcuts="Left", menu="Montage",
            application_wide=True, isolatable=True)
        add("play.step_forward", "Image suivante", "Lecture",
            lambda: controller.step_playhead(1), shortcuts="Right", menu="Montage",
            application_wide=True, isolatable=True)
        add("play.step_back_5", "Reculer de 5 images", "Lecture",
            lambda: controller.step_playhead(-5), shortcuts="Shift+Left", menu="Montage",
            application_wide=True, isolatable=True)
        add("play.step_forward_5", "Avancer de 5 images", "Lecture",
            lambda: controller.step_playhead(5), shortcuts="Shift+Right", menu="Montage",
            application_wide=True, isolatable=True)
        add("clip.nudge_back", "Décaler les clips d’une image à gauche", "Timeline",
            lambda: controller.nudge_clips(self.timeline_panel.selected_clip_ids, -1),
            shortcuts="Alt+Left", menu="Montage", separator_before=True,
            application_wide=True, isolatable=True, enabled=self._need_clip)
        add("clip.nudge_forward", "Décaler les clips d’une image à droite", "Timeline",
            lambda: controller.nudge_clips(self.timeline_panel.selected_clip_ids, 1),
            shortcuts="Alt+Right", menu="Montage", application_wide=True, isolatable=True,
            enabled=self._need_clip)
        add("timeline.snapping", "Aimant", "Timeline",
            self.timeline_panel.toggle_snapping, shortcuts="S", menu="Montage",
            application_wide=True, isolatable=True, keywords="magnétisme accroche activer",
            checked=lambda: self.timeline_panel.snap_button.isChecked())
        add("timeline.auto_blur", "Fond flou automatique (rushs d’un autre format)", "Timeline",
            self._toggle_auto_blur, menu="Montage",
            keywords="paysage vertical bandes noires flou fond remplir format",
            checked=lambda: bool(controller.auto_background_blur))
        add("transition.auto_sound", "Son automatique des transitions (whoosh)", "Timeline",
            self._toggle_transition_sound, menu="Montage",
            keywords="whoosh bruitage son transition flash glitch automatique",
            checked=lambda: bool(controller.auto_transition_sound))
        add("timeline.follow", "Suivi de la tête de lecture", "Timeline",
            self.timeline_panel.toggle_follow, menu="Montage", application_wide=True,
            keywords="défilement suivre page",
            checked=lambda: self.timeline_panel.follow_enabled)

        add("clip.properties", "Afficher les propriétés du clip", "Timeline",
            self._show_clip_properties, enabled=self._need_clip, keywords="inspecteur réglages")
        add("clip.seek_start", "Placer la tête au début du clip", "Timeline",
            self._seek_clip_start, enabled=self._need_clip, keywords="aller début")
        add("clip.mute", "Mettre le clip en muet / rétablir le son", "Timeline",
            self._toggle_selected_mute, enabled=self._need_audio_clip,
            dynamic_label=self._mute_label, keywords="son silence audio")
        add("clip.scale_half", "Taille : échelle 50 %", "Timeline",
            lambda: self._for_selected_video(lambda c: controller.set_clip_scale(c.id, 50.0)),
            enabled=self._need_video_clip, keywords="réduire taille cadrage")
        add("clip.fit_frame", "Taille : ajuster à l’image", "Timeline",
            lambda: self._for_selected_video(lambda c: controller.fit_clip_to_frame(c.id, fill=False)),
            enabled=self._need_video_clip, keywords="cadrage taille")
        add("clip.fill_frame", "Taille : remplir l’image", "Timeline",
            lambda: self._for_selected_video(lambda c: controller.fit_clip_to_frame(c.id, fill=True)),
            enabled=self._need_video_clip, keywords="cadrage taille recadrer")
        add("clip.reset_transform", "Taille : réinitialiser la transformation", "Timeline",
            lambda: self._for_selected_video(lambda c: controller.reset_clip_transform(c.id)),
            enabled=self._need_video_clip, keywords="cadrage position échelle remettre")
        add("clip.other_moment", "Autre moment de ce rush", "Timeline",
            lambda: self._for_selected_video(lambda c: controller.swap_clip_moment(c.id)),
            enabled=self._need_video_clip, keywords="montage musique plan changer moment")
        add("clip.other_rush", "Autre rush pour ce plan", "Timeline",
            lambda: self._for_selected_video(
                lambda c: controller.swap_clip_moment(c.id, other_rush=True)),
            enabled=self._need_video_clip, keywords="montage musique plan changer rush")
        # ---- V0.16.0 ------------------------------------------------------------
        add("audio.duck", "Musique sous la voix (baisser quand ça parle)", "Audio",
            lambda: self._start_ducking([], -15.0, 800_000), menu="Montage",
            separator_before=True, icon="♪",
            keywords="ducking musique voix baisser volume parole automatique")
        add("audio.unduck", "Musique sous la voix : retirer", "Audio",
            lambda: self._remove_ducking([]), menu="Montage",
            keywords="ducking musique volume remettre")
        add("clip.match_color", "Harmoniser les couleurs de la sélection", "Timeline",
            self._harmonize_selected_colors, menu="Montage",
            enabled=self._need_two_video_clips,
            keywords="couleur étalonnage uniformiser rushs lumière température égaliser")
        add("subs.on_beats", "Sous-titres : poser sur les temps de la musique", "Sous-titres",
            lambda: controller.snap_subtitles_to_beats(), menu="Sous-titres",
            enabled=lambda: None if controller.project.subtitles
            and controller.project.timeline.beat_grid_us
            else "Il faut des sous-titres et une séquence faite sur la musique.",
            keywords="rythme musique caler synchroniser")
        add("subs.lyrics", "Paroles de la musique en sous-titres…", "Sous-titres",
            self._ask_lyrics, menu="Sous-titres", icon="♪",
            enabled=self._lyrics_reason,
            keywords="chanson texte karaoké rythme musique transcrire chant")
        add("subs.moments", "Meilleurs moments d’après la parole…", "Sous-titres",
            self._create_text_moments, menu="Sous-titres",
            enabled=lambda: None if controller.project.subtitles
            else "Lance d’abord la transcription (sous-titres).",
            keywords="best of recherche mot phrase thème assembler séquence")
        add("clip.close_gap_before", "Fermer l’espace avant le clip", "Timeline",
            self._close_gap_before_selected, enabled=self._gap_before_reason,
            keywords="boucher trou raccorder")
        add("track.add_video", "Ajouter une piste vidéo", "Timeline",
            controller.add_video_track, keywords="calque V2")
        add("track.remove_video", "Retirer la dernière piste vidéo", "Timeline",
            controller.remove_last_video_track)
        add("track.add_audio", "Ajouter une piste audio", "Timeline",
            controller.add_audio_track, keywords="son A2")
        add("track.remove_audio", "Retirer la dernière piste audio", "Timeline",
            controller.remove_last_audio_track)

        # ---- Navigation (touches comme Premiere) ----------------------------------
        add("play.start", "Aller au début de la séquence", "Lecture",
            lambda: controller.go_to_sequence_edge(False), shortcuts="Home", menu="Montage",
            separator_before=True, application_wide=True, isolatable=True, keywords="départ début")
        add("play.end", "Aller à la fin de la séquence", "Lecture",
            lambda: controller.go_to_sequence_edge(True), shortcuts="End", menu="Montage",
            application_wide=True, isolatable=True, keywords="fin")
        add("play.prev_edit", "Aller au point de montage précédent", "Lecture",
            lambda: controller.go_to_edit(-1), shortcuts="Up", menu="Montage",
            application_wide=True, isolatable=True, keywords="coupe précédente clip")
        add("play.next_edit", "Aller au point de montage suivant", "Lecture",
            lambda: controller.go_to_edit(1), shortcuts="Down", menu="Montage",
            application_wide=True, isolatable=True, keywords="coupe suivante clip")
        add("marker.add", "Ajouter un marqueur", "Marqueurs", self._add_marker,
            shortcuts="M", menu="Montage", separator_before=True, application_wide=True,
            isolatable=True, icon="⚑", keywords="chapitre repère flag",
            description="Pose un repère nommé à la tête de lecture ; un marqueur = un chapitre YouTube.")
        add("marker.rename", "Nommer le marqueur à la tête…", "Marqueurs",
            self._rename_marker_at_playhead, menu="Montage", enabled=self._need_marker_here,
            keywords="chapitre renommer titre")
        add("marker.remove", "Supprimer le marqueur à la tête", "Marqueurs",
            lambda: controller.remove_marker(), menu="Montage",
            enabled=self._need_marker_here, keywords="chapitre retirer")
        add("marker.prev", "Marqueur précédent", "Marqueurs",
            lambda: controller.go_to_marker(-1), shortcuts="Ctrl+Up", menu="Montage",
            application_wide=True, isolatable=True, enabled=self._need_markers)
        add("marker.next", "Marqueur suivant", "Marqueurs",
            lambda: controller.go_to_marker(1), shortcuts="Ctrl+Down", menu="Montage",
            application_wide=True, isolatable=True, enabled=self._need_markers)
        add("file.chapters", "Chapitres YouTube…", "Marqueurs", self._show_chapters,
            menu="Fichier", enabled=self._need_markers, icon="≡",
            keywords="description youtube timecodes sommaire",
            description="Texte « 00:00 Intro » à coller dans la description YouTube.")
        add("style.manage", "Mes styles…", "Styles", self._open_my_styles, menu="Montage",
            separator_before=True, shortcuts="Ctrl+Alt+S", icon="★",
            keywords="habillage enregistrer réappliquer sous-titres titres effets voix",
            description="Enregistre l’habillage du projet et le réapplique à un autre.")
        add("view.zoom_in", "Zoom avant sur la timeline", "Affichage",
            lambda: self.timeline_panel.zoom_step(1), shortcuts=("=", "+"), application_wide=True,
            keywords="agrandir zoomer")
        add("view.zoom_out", "Zoom arrière sur la timeline", "Affichage",
            lambda: self.timeline_panel.zoom_step(-1), shortcuts="-", application_wide=True,
            keywords="réduire dézoomer")
        add("view.zoom_fit", "Voir toute la séquence", "Affichage",
            self.timeline_panel._fit_timeline, shortcuts="\\", application_wide=True,
            keywords="ajuster tout zoom")

        add("view.center_playhead", "Recentrer sur la tête de lecture", "Affichage",
            self.timeline_panel.center_playhead, menu="Affichage", keywords="timeline recentrer")
        add("view.goto_time", "Aller à un instant…", "Affichage",
            self._go_time, shortcuts="Ctrl+G", menu="Affichage", keywords="temps timecode")
        # ---- Affichage ---------------------------------------------------------
        add("view.sources", "Panneau Médias / Sons / IA", "Affichage",
            lambda: self.sidebar_tabs.setVisible(self.sidebar_tabs.isHidden()),
            menu="Affichage", checked=lambda: not self.sidebar_tabs.isHidden())
        add("view.inspector", "Inspecteur et texte", "Affichage",
            lambda: self.inspector_widget.setVisible(self.inspector_widget.isHidden()),
            menu="Affichage", checked=lambda: not self.inspector_widget.isHidden())
        add("view.focus_monitor", "Agrandir le lecteur", "Affichage", self._focus_monitor,
            shortcuts="Ctrl+Shift+Space", menu="Affichage")
        add("view.reset", "Réinitialiser la disposition", "Affichage", self._reset_workspace,
            menu="Affichage")
        add("view.tab_media", "Aller à l’onglet Médias", "Affichage",
            lambda: self._go_sidebar_tab(self.media_widget), keywords="bibliothèque fichiers")
        add("view.tab_text", "Aller à l’onglet Texte", "Affichage",
            self._show_text_page, keywords="titres")
        add("view.tab_ai", "Aller à l’onglet IA", "Affichage",
            lambda: self._go_sidebar_tab(self.ai_tab), keywords="outils intelligents silences scènes autozoom")
        add("view.timeline_maximize", "Agrandir / restaurer la timeline", "Affichage",
            self._toggle_timeline_maximized)

        # ---- Médias ---------------------------------------------------------------
        add("media.add", "Ajouter les médias choisis au montage", "Médias",
            self.media_widget._add_selected, enabled=self._need_media)
        add("media.remove", "Retirer les médias choisis de la bibliothèque", "Médias",
            lambda: controller.remove_media(self.media_widget.selected_media_ids),
            enabled=self._need_media, keywords="supprimer effacer")

        # ---- Séquence (V0.14.6) : plusieurs séquences par projet -------------------
        add("sequence.new", "Nouvelle séquence", "Séquence", self._new_sequence,
            shortcuts="Ctrl+Alt+N", menu="Séquence", icon="＋",
            description="Une timeline de plus dans le projet ; le premier clip vidéo fixe son format.",
            keywords="timeline ajouter onglet")
        add("sequence.duplicate", "Dupliquer la séquence", "Séquence",
            lambda: self._duplicate_sequence(None), menu="Séquence",
            keywords="copie version variante")
        add("sequence.rename", "Renommer la séquence…", "Séquence",
            lambda: self._rename_sequence(None), menu="Séquence")
        add("sequence.delete", "Supprimer la séquence", "Séquence",
            lambda: self._delete_sequence(None), menu="Séquence",
            enabled=lambda: None if len(self.controller.project.sequences) > 1
            else "Le projet garde au moins une séquence.")
        add("sequence.next", "Séquence suivante", "Séquence",
            lambda: self._cycle_sequence(1), shortcuts="Ctrl+PgDown", menu="Séquence",
            separator_before=True, enabled=self._need_several_sequences)
        add("sequence.prev", "Séquence précédente", "Séquence",
            lambda: self._cycle_sequence(-1), shortcuts="Ctrl+PgUp", menu="Séquence",
            enabled=self._need_several_sequences)

        # ---- V0.23 : best of et recadrage automatiques (V1.13.0 : onglet IA > Montage) ----
        add("sequence.highlights", "Best of automatique…", "Séquence",
            lambda: __import__("cuvio.ui.pro_tools", fromlist=["x"]).start_highlights(self),
            icon="★",
            enabled=self._need_timeline_clip,
            description="Garde les meilleurs moments du montage (énergie, rires, réactions, "
                        "marqueurs, action) jusqu'à la durée voulue, dans une nouvelle séquence.",
            keywords="best of moments forts résumé réel short teaser highlights extraits "
                     "meilleurs passages automatique")
        add("sequence.auto_reframe", "Recadrage automatique (9:16, 1:1…)…", "Séquence",
            lambda: __import__("cuvio.ui.pro_tools", fromlist=["x"]).start_auto_reframe(self),
            icon="▯",
            enabled=self._need_timeline_clip,
            description="Une version verticale (ou carrée) du montage en un clic : chaque plan "
                        "garde son sujet dans le cadre.",
            keywords="recadrage vertical 9:16 tiktok reels shorts carré suivi sujet visage "
                     "auto reframe format")

        # ---- V1.12.0 : carte d'ennui et style copié ----------------------------------
        add("sequence.attention", "Carte d'ennui…", "Séquence",
            lambda: __import__("cuvio.ui.attention_tools", fromlist=["x"]).start_attention_map(self),
            icon="◔",
            enabled=self._need_timeline_clip,
            description="Repère où le spectateur risque de décrocher (blancs, plans figés, voix "
                        "plate, hésitations, début lent) et propose de corriger.",
            keywords="ennui attention rétention décrocher rythme lent blancs silences plan fixe "
                     "hésitations euh accroche retention boring analyse dynamique")
        add("sequence.copy_style", "Copier le style d'une vidéo…", "Séquence",
            lambda: __import__("cuvio.ui.attention_tools", fromlist=["x"]).start_copy_style(self),
            icon="⧉",
            enabled=self._need_timeline_clip,
            description="Choisis une vidéo dont tu aimes le montage : Cuvio en copie le rythme, "
                        "les transitions, les pauses, les couleurs et les sous-titres.",
            keywords="style référence copier imiter comme cette vidéo rythme transitions "
                     "monter comme modèle inspiration youtubeur tiktok")

        # ---- V0.19.0 : multicam -----------------------------------------------------
        add("multicam.create", "Créer une séquence multicam…", "Séquence",
            self._create_multicam, menu="Séquence", separator_before=True, icon="▦",
            enabled=self._multicam_create_reason,
            description="Caméras et micros de la même scène calés par le son ; changer "
                        "d'angle avec les touches 1 à 9, même en lecture.",
            keywords="multicam multi camera angles interview synchroniser synchro son "
                     "plan large serré caméras")
        add("multicam.virtual", "Faux multicam (une seule caméra)…", "Séquence",
            self._create_virtual_multicam, menu="Séquence", icon="◫",
            enabled=self._virtual_multicam_reason,
            description="Une seule prise devient plusieurs angles : plan large et plans "
                        "serrés sur chaque personne, montés selon qui parle (reconnu à la "
                        "voix), plan large pendant les rires.",
            keywords="faux multicam une caméra recadrage serré punch in interview podcast "
                     "vlog qui parle voix rires")
        add("multicam.auto", "Montage multicam automatique…", "Séquence",
            self._show_multicam_auto, menu="Séquence", icon="✦",
            enabled=self._multicam_reason,
            description="Cuvio change d'angle tout seul : sur les temps de la musique ou "
                        "selon qui parle ; rythme posé, normal ou dynamique.",
            keywords="multicam automatique monter auto angles rythme dynamique musique "
                     "interview qui parle")
        add("multicam.view", "Vue des angles", "Séquence", self._show_angles_view,
            menu="Séquence", icon="▦", enabled=self._multicam_reason,
            description="Une vignette par caméra à la tête de lecture ; clic = changer d'angle.",
            keywords="multicam angles caméras moniteur")
        for number in range(1, 10):
            add(f"multicam.angle_{number}", f"Angle {number}", "Séquence",
                lambda n=number: self._multicam_key(n - 1), shortcuts=str(number),
                enabled=lambda n=number: self._multicam_angle_reason(n - 1),
                dynamic_label=lambda n=number: self._multicam_label(n - 1, "Couper vers "),
                keywords="multicam angle caméra changer couper")
        for number in range(1, 5):
            add(f"multicam.set_{number}", f"Angle {number}", "Séquence",
                lambda n=number: self._multicam_set_selected(n - 1),
                enabled=lambda n=number: self._multicam_set_reason(n - 1),
                dynamic_label=lambda n=number: self._multicam_label(n - 1, ""),
                keywords="multicam angle caméra plan")

        # ---- Fréquence -------------------------------------------------------------
        frame_rates = (
            ("23,976 i/s", 24_000, 1_001), ("24 i/s", 24, 1), ("25 i/s", 25, 1),
            ("29,97 i/s", 30_000, 1_001), ("30 i/s", 30, 1), ("50 i/s", 50, 1),
            ("59,94 i/s", 60_000, 1_001), ("60 i/s", 60, 1),
        )
        for label, numerator, denominator in frame_rates:
            add(f"fps.{numerator}_{denominator}", label, "Fréquence",
                lambda n=numerator, d=denominator: controller.set_sequence_frame_rate(n, d),
                menu="Séquence/Fréquence d’image", exclusive="fps",
                checked=lambda n=numerator, d=denominator: (
                    controller.project.settings.fps_numerator == n
                    and controller.project.settings.fps_denominator == d),
                keywords="images par seconde cadence")

        # ---- Sous-titres ---------------------------------------------------------------
        add("subs.open", "Ouvrir l’éditeur de sous-titres…", "Sous-titres",
            self._open_subtitle_window, shortcuts="Ctrl+Shift+T", menu="Sous-titres",
            icon="CC", keywords="transcrire texte styles")
        add("subs.text_edit", "Montage par le texte…", "Sous-titres",
            self._open_text_edit_window, shortcuts="Ctrl+Shift+M", menu="Sous-titres",
            keywords="couper mots euh pauses barrer transcription")
        add("subs.style", "Sous-titres : choisir un style", "Sous-titres",
            lambda: self._open_subtitles_tab("style"), keywords="police animation couleur")
        add("subs.edit_text", "Sous-titres : corriger le texte et les lignes", "Sous-titres",
            lambda: self._open_subtitles_tab("text"), keywords="mots lignes ponctuation")

        # ---- Diagnostic et aide ----------------------------------------------------------
        add("diag.refresh", "Actualiser le fichier de diagnostic", "Diagnostic",
            self._write_diagnostic_report, menu="Diagnostic")
        add("diag.folder", "Ouvrir le dossier des diagnostics", "Diagnostic",
            self._open_diagnostic_folder, menu="Diagnostic")
        # ---- Claude (V0.18.0) -------------------------------------------------------
        add("claude.enable", "Autoriser Claude à piloter Cuvio", "Claude",
            lambda: self.claude_link.toggle(), menu="Claude",
            checked=lambda: bool(getattr(self, "claude_link", None) and self.claude_link.enabled),
            keywords="ia assistant connecteur mcp pilotage claude desktop",
            description="Claude Desktop peut lire le projet ouvert (sur ce PC seulement).")
        add("claude.install", "Installer le connecteur dans Claude Desktop…", "Claude",
            lambda: self.claude_link.install(), menu="Claude",
            keywords="ia assistant connecteur mcp extension mcpb claude desktop",
            description="Crée l'extension Cuvio pour Claude Desktop et l'installe.")
        add("claude.install_chatgpt", "Installer le connecteur dans ChatGPT…", "Claude",
            lambda: self.claude_link.install_chatgpt(), menu="Claude",
            keywords="ia assistant connecteur mcp chatgpt openai codex gpt",
            description="Branche Cuvio sur l'application ChatGPT pour ordinateur.")
        add("claude.keys", "Clés des banques d'images et de sons…", "Claude",
            lambda: self.claude_link.edit_keys(), menu="Claude",
            keywords="pexels pixabay freesound images videos sons musique b-roll illustration "
                     "internet cle api",
            description="Clés Pexels / Pixabay / Freesound : images, vidéos et sons pour Claude.")
        add("claude.export_direct", "Claude peut lancer l'export sans me demander", "Claude",
            lambda: self.claude_link.toggle_export_direct(), menu="Claude",
            checked=lambda: bool(getattr(self, "claude_link", None)
                                 and self.claude_link.export_direct),
            keywords="export automatique confirmation claude",
            description="V0.18.8 : export lancé directement par Claude (jamais d'écrasement : "
                        "un nouveau nom si le fichier existe).")
        # V0.18.12 : activité, arrêt, crédits, sons en ligne.
        add("claude.activity", "Activité de Claude…", "Claude",
            lambda: self.claude_link.show_activity(), menu="Claude", separator_before=True,
            keywords="journal historique actions outils claude annuler",
            description="Ce que Claude a fait, réussi ou refusé, et « Annuler jusqu'ici ».")
        add("claude.stop", "Stop Claude", "Claude",
            lambda: self.claude_link.stop_claude(), menu="Claude",
            keywords="arreter couper urgence claude taches",
            description="Arrête les tâches de Claude et coupe son accès à Cuvio.")
        add("claude.credits", "Crédits du projet…", "Claude",
            lambda: self.claude_link.show_credits(), menu="Claude",
            keywords="credits licences auteurs images sons description youtube",
            description="Images et sons d'internet utilisés, crédits à copier.")
        add("claude.sounds", "Sons et musiques en ligne…", "Claude",
            lambda: self.claude_link.show_online_sounds(), menu="Claude",
            keywords="freesound openverse son bruitage musique internet ecouter",
            description="Chercher, écouter et poser un son ou une musique libre.")
        add("claude.help", "Que peut faire Claude ?", "Claude",
            lambda: self.claude_link.show_help(), menu="Claude", separator_before=True,
            keywords="ia assistant aide exemples claude")
        add("help.palette", "Rechercher une commande…", "Aide", self._open_command_palette,
            shortcuts="Ctrl+K", menu="Aide", icon="⌕", keywords="palette trouver aide")
        add("help.tour", "Visite guidée", "Aide", self.start_tour, menu="Aide",
            icon="➜", keywords="tutoriel découvrir apprendre aide débuter",
            description="Cinq étapes pour découvrir Cuvio.")
        add("help.example", "Ouvrir l’exemple", "Aide", self._open_example, menu="Aide",
            icon="▶", keywords="démo essai tutoriel vidéo exemple",
            enabled=self._example_reason,
            description="Un Short 9:16 prêt à monter, pour tout essayer sans tes fichiers.")
        add("help.cheatsheet", "Aide-mémoire des raccourcis", "Aide", self._open_shortcut_sheet,
            shortcuts=("?", "F1"), menu="Aide", keywords="touches mémo liste clavier")
        add("help.shortcuts", "Raccourcis clavier…", "Aide", self._open_shortcut_editor,
            shortcuts="Ctrl+Alt+K", menu="Aide", keywords="touches personnaliser clavier")
        add("help.updates", "Rechercher les mises à jour…", "Aide", self._check_updates, menu="Aide",
            separator_before=True, keywords="version télécharger nouveauté installer",
            description="Télécharge la dernière version de Cuvio, sans tout réinstaller.")
        add("help.about", "À propos de Cuvio", "Aide", self._show_about, menu="Aide")

        # ---- Menus clic droit : mêmes commandes, mêmes états grisés -------------------
        from cuvio.core.commands import SEPARATOR as SEP, Submenu

        # 10 entrées au plus par menu, les plus utilisées en haut ; le reste se range
        # dans Édition / Effets / Audio.
        registry.set_context("clip", (
            "clip.split", "clip.freeze", SEP,
            "edit.copy", "edit.delete", "edit.ripple_delete", SEP,
            Submenu("Édition", (
                "edit.cut", "clip.trim_before", "clip.trim_after",
                "clip.close_gap_before", "clip.seek_start")),
            Submenu("Effets", (
                "clip.scale_half", "clip.fit_frame", "clip.fill_frame", "clip.reset_transform",
                "clip.match_color")),
            Submenu("Audio", ("clip.mute",)),
            # V0.19.0 : les angles multicam rejoignent « Autre moment » (10 entrées au plus).
            Submenu("Autre moment ou angle", (
                "clip.other_moment", "clip.other_rush", SEP, "multicam.set_1", "multicam.set_2",
                "multicam.set_3", "multicam.set_4", "multicam.view")),
            "clip.properties",
        ))
        registry.set_context("timeline", (
            "edit.paste", "edit.select_all", SEP,
            "marker.add", "marker.rename", "marker.remove", SEP,
            "timeline.snapping", "view.zoom_fit", "view.timeline_maximize", SEP,
            Submenu("Espace de travail", ("work.start", "work.end", "work.clear")),
            Submenu("Pistes", (
                "track.add_video", "track.add_audio", "track.remove_video", "track.remove_audio")),
        ))
        registry.set_context("timeline_tools", (
            "track.add_video", "track.add_audio", "track.remove_video", "track.remove_audio", SEP,
            "timeline.follow", "timeline.snapping", SEP,
            "view.zoom_fit", "view.timeline_maximize",
        ))
        registry.set_context("media", (
            "media.add", "media.import", SEP, "media.relink_one", "media.relink_folder", SEP,
            "media.to_sound_library", "multicam.create", "multicam.virtual", SEP,
            "media.remove",
        ))
        registry.set_context("monitor", (
            "play.toggle", "play.start", "play.end", SEP,
            "tool.text", "file.export_frame", SEP,
            "view.focus_monitor", "view.reset",
        ))

        # V0.14.6 : menu Montage trop long → Édition, Montage et sous-menus.
        for command in registry:
            if command.id in self.MENU_PLACES:
                command.menu = self.MENU_PLACES[command.id]
        self.commands.build()
        self.commands.messageRequested.connect(
            lambda message: self.statusBar().showMessage(message, 5000))
        # Les noms historiques restent pour le reste de la fenêtre.
        for alias, command_id in {
            "new": "file.new", "open": "file.open", "save": "file.save", "save_as": "file.save_as",
            "import": "media.import", "export": "file.export", "export_queue": "file.export_queue",
            "export_frame": "file.export_frame", "import_transition": "file.import_transition",
            "quit": "file.quit", "undo": "edit.undo", "redo": "edit.redo", "clip_cut": "edit.cut",
            "copy": "edit.copy", "paste": "edit.paste", "paste_color": "edit.paste_color",
            "select_all": "edit.select_all", "split": "clip.split", "work_start": "work.start",
            "work_end": "work.end", "work_clear": "work.clear", "freeze_frame": "clip.freeze",
            "delete": "edit.delete", "ripple_delete": "edit.ripple_delete", "play": "play.toggle",
            "text_tool": "tool.text", "step_back": "play.step_back",
            "step_forward": "play.step_forward", "step_back_five": "play.step_back_5",
            "step_forward_five": "play.step_forward_5", "nudge_back": "clip.nudge_back",
            "nudge_forward": "clip.nudge_forward", "snapping": "timeline.snapping",
            "sources": "view.sources", "inspector": "view.inspector",
            "subtitles": "subs.open", "text_edit": "subs.text_edit",
            "refresh_diagnostic": "diag.refresh", "open_diagnostic_folder": "diag.folder",
            "about": "help.about",
        }.items():
            setattr(self, f"action_{alias}", self.commands.action(command_id))
        self.fps_actions = {
            (numerator, denominator): self.commands.action(f"fps.{numerator}_{denominator}")
            for _label, numerator, denominator in frame_rates
        }
        self.action_text_edit.setToolTip(
            "Couper des mots, des « euh » et des pauses en les barrant dans la transcription.")

    def _build_actions(self) -> None:
        self._register_commands()

    def _build_menus(self) -> None:
        self.menus = self.commands.build_menus(self.menuBar())
        self._build_recent_menu()
        self._build_sequence_tabs()
        self.ai_panel.toolPageShown.connect(self._fit_sidebar_to_tool)
        self.ai_panel.pickClipRequested.connect(self._pick_under_playhead)
        # V1.13.0 : onglet IA > Montage (best of, recadrage, carte d'ennui, style copié)
        self.ai_panel.montageToolRequested.connect(self._run_montage_tool)
        self.sidebar_tabs.currentChanged.connect(self._sidebar_changed)
        self.monitor.context_menu_extender = lambda menu: self._add_title_style_menu(
            menu, self.timeline_panel.selected_title_id)
        self.timeline_panel.view.title_menu_extender = self._add_title_style_menu

    def _go_time(self) -> None:
        field = self.timeline_panel.navigator.time
        field.setFocus()
        field.selectAll()

    def _go_sidebar_tab(self, widget) -> None:
        self.sidebar_tabs.show()
        self.sidebar_tabs.setCurrentWidget(widget)

    def _open_subtitles_tab(self, name: str) -> None:
        self._open_subtitle_window()
        self.subtitle_window.show_tab(name)

    def _open_command_palette(self) -> None:
        from cuvio.ui.command_palette import CommandPalette

        if getattr(self, "_palette", None) is None:
            self._palette = CommandPalette(self.commands, self)
        self._palette.open_palette()

    def _toggle_timeline_maximized(self) -> None:
        """Premiere-like panel maximise: the timeline occupies the workspace."""
        if not self._timeline_maximized:
            self._timeline_restore_sizes = self.center_splitter.sizes()
            self.workspace_splitter.hide()
            self._timeline_maximized = True
            self.timeline_panel.maximize_button.setText("↙")
            self.timeline_panel.maximize_button.setToolTip(
                "Restaurer l’espace de travail (double-clic possible)"
            )
            diagnostic_log("timeline_panel_maximized")
        else:
            self.workspace_splitter.show()
            if self._timeline_restore_sizes:
                self.center_splitter.setSizes(self._timeline_restore_sizes)
            else:
                self.center_splitter.setSizes([500, 285])
            self._timeline_maximized = False
            self.timeline_panel.maximize_button.setText("⛶")
            self.timeline_panel.maximize_button.setToolTip(
                "Agrandir la timeline (double-clic possible)"
            )
            diagnostic_log("timeline_panel_restored")

    def _focus_monitor(self) -> None:
        if self._timeline_maximized:
            self._toggle_timeline_maximized()
        self.sidebar_tabs.hide()
        self.inspector_widget.hide()
        self.commands.request_refresh()
        self.center_splitter.setSizes([max(1, self.height() - 210), 160])

    def _reset_workspace(self) -> None:
        if self._timeline_maximized:
            self._toggle_timeline_maximized()
        self.sidebar_tabs.show()
        self.inspector_widget.show()
        self.commands.request_refresh()
        self.workspace_splitter.setSizes([292, max(200, self.width() - 652), 348])
        self.center_splitter.setSizes([max(220, self.height() - 335), 285])

    def _connect_signals(self) -> None:
        self.media_widget.importRequested.connect(self._import_media)
        self.media_widget.addRequested.connect(self.controller.add_media_to_timeline)
        self.media_widget.addManyRequested.connect(self.controller.add_media_list_at)
        self.media_widget.removeRequested.connect(self.controller.remove_media)
        self.media_widget.relinkRequested.connect(
            lambda: self.commands.trigger("media.relink_folder"))
        self.media_widget.imageDurationChanged.connect(
            self.controller.set_default_image_duration
        )
        self.monitor.playPauseRequested.connect(self.playback.toggle)
        self.monitor.seekRequested.connect(self.playback.seek_timeline)
        self.monitor.sequenceFormatRequested.connect(
            self.controller.set_sequence_format
        )
        self.monitor.textPlacementRequested.connect(self._place_title_from_monitor)
        self.monitor.textToolChanged.connect(self.text_widget.set_tool_active)
        self.text_widget.toolRequested.connect(self._toggle_text_placement)
        self.text_widget.newRequested.connect(self._new_title_draft)
        self.text_widget.addRequested.connect(self._add_title_at_centre)
        self.inspector_tabs.currentChanged.connect(self._leave_text_page)
        self.monitor.titleSelected.connect(self._select_title_from_monitor)
        self.monitor.titleTextEdited.connect(
            lambda title_id, text: self.controller.update_title(str(title_id), {"text": str(text)}))
        self.monitor.subtitleSelected.connect(
            lambda cue_id: self.timeline_panel.view.select_subtitle(cue_id)
        )
        self.monitor.subtitleEditRequested.connect(self._open_subtitle_editor_for)
        # V0.13.9 : retour à la ligne choisi dans le lecteur (Entrée / Suppr).
        self.monitor.subtitleTextEditRequested.connect(self.controller.set_subtitle_text)
        self.timeline_panel.seekRequested.connect(self.playback.seek_timeline)
        self.timeline_panel.scrubRequested.connect(self.playback.scrub_timeline)
        self.timeline_panel.textToolRequested.connect(self._activate_text_tool)
        self.timeline_panel.layerToolRequested.connect(self._show_layer_tab)
        self.timeline_panel.gapCloseRequested.connect(self.controller.close_gap)
        self.timeline_panel.cutRequested.connect(
            self._split_selected_at_playhead
        )
        self.timeline_panel.deleteRequested.connect(
            lambda ids: self.controller.delete_clips(ids, ripple=False)
        )
        self.timeline_panel.rippleDeleteRequested.connect(
            lambda ids: self.controller.delete_clips(ids, ripple=True)
        )
        self.timeline_panel.moveRequested.connect(self.controller.move_clips)
        self.timeline_panel.trimStartRequested.connect(self.controller.trim_start)
        self.timeline_panel.trimEndRequested.connect(self.controller.trim_end)
        self.timeline_panel.insertMediaRequested.connect(self.controller.add_media_at)
        self.timeline_panel.insertMediaListRequested.connect(self.controller.add_media_list_at)
        self.timeline_panel.trackStateRequested.connect(self._set_track_state)
        self.timeline_panel.addVideoTrackRequested.connect(
            self.controller.add_video_track
        )
        self.timeline_panel.removeVideoTrackRequested.connect(
            self.controller.remove_last_video_track
        )
        self.timeline_panel.addAudioTrackRequested.connect(
            self.controller.add_audio_track
        )
        self.timeline_panel.removeAudioTrackRequested.connect(
            self.controller.remove_last_audio_track
        )
        self.timeline_panel.maximizeRequested.connect(self._toggle_timeline_maximized)
        self.timeline_panel.transitionDurationRequested.connect(
            self._change_transition_duration
        )
        self.timeline_panel.transitionRemoveRequested.connect(
            self._remove_transition
        )
        self.timeline_panel.transitionDropRequested.connect(
            self._drop_transition
        )
        self.timeline_panel.soundDropRequested.connect(self._add_library_sounds)
        self.sound_widget.addRequested.connect(
            lambda ids: self._add_library_sounds(ids, None, None))
        self.sound_widget.effectAddRequested.connect(self._add_library_sound_with_effect)
        self.sound_widget.filesAddRequested.connect(
            lambda paths: self.controller.add_library_files(list(paths)))
        self.sound_widget.statusMessage.connect(
            lambda message: self.statusBar().showMessage(message, 5000))
        self.playback.playingChanged.connect(
            lambda playing: self.sound_widget.stop_preview() if playing else None)
        self.timeline_panel.transitionSelected.connect(
            self._transition_selected
        )
        self.timeline_panel.transitionEditRequested.connect(
            self._open_transition_editor
        )
        self.timeline_panel.editPointSelected.connect(
            self._edit_point_selected
        )
        self.timeline_panel.freezeFrameRequested.connect(self._create_freeze_frame)
        self.timeline_panel.markerEditRequested.connect(self._edit_marker)
        self.timeline_panel.set_command_center(self.commands)
        self.media_widget.set_command_center(self.commands)
        self.monitor.set_command_center(self.commands)
        self.timeline_panel.keyframeMoveRequested.connect(
            self.controller.move_transform_keyframe
        )
        self.timeline_panel.keyframeDeleteRequested.connect(
            self.controller.remove_transform_keyframe
        )
        self.timeline_panel.keyframeSelected.connect(self._keyframe_selected)
        self.timeline_panel.titleSelected.connect(self._title_selected)
        self.timeline_panel.titleDeleteRequested.connect(self._delete_title)
        self.timeline_panel.titleBehindSubjectRequested.connect(self._title_behind_subject)
        self.timeline_panel.titleDurationRequested.connect(
            self.controller.set_title_duration
        )
        self.timeline_panel.titleMoveRequested.connect(self.controller.move_title)
        self.timeline_panel.subtitleSelected.connect(self._subtitle_selected)
        self.timeline_panel.subtitleDeleteRequested.connect(
            self._delete_subtitle
        )
        self.timeline_panel.subtitlesDeleteRequested.connect(
            self._delete_subtitles
        )
        self.timeline_panel.subtitleTimingRequested.connect(
            self._change_subtitle_timing
        )
        self.timeline_panel.subtitleEditRequested.connect(
            self._open_subtitle_editor_for
        )
        self.inspector_widget.speedChangeRequested.connect(self._change_clip_speed)
        # V0.10.0 : pile d'effets et effets combinés.
        effects_panel = self.inspector_widget.clip_effects_panel
        effects_panel.addRequested.connect(self._add_clip_effect)
        effects_panel.amountChanged.connect(
            lambda effect_id, value: self._with_effect_clip(
                lambda clip_id: self.controller.update_clip_effect(clip_id, effect_id, amount=value)
            )
        )
        effects_panel.enabledToggled.connect(
            lambda effect_id, value: self._with_effect_clip(
                lambda clip_id: self.controller.update_clip_effect(clip_id, effect_id, enabled=value)
            )
        )
        effects_panel.removeRequested.connect(
            lambda effect_id: self._with_effect_clip(
                lambda clip_id: self.controller.remove_clip_effect(clip_id, effect_id)
            )
        )
        effects_panel.moveRequested.connect(
            lambda effect_id, offset: self._with_effect_clip(
                lambda clip_id: self.controller.move_clip_effect(clip_id, effect_id, offset)
            )
        )
        effects_panel.keyframeToggleRequested.connect(self._toggle_effect_keyframe)
        effects_panel.animationRemoveRequested.connect(
            lambda group: self._with_effect_clip(
                lambda clip_id: self.controller.remove_clip_animation(clip_id, group)
            )
        )
        effects_panel.recipeRequested.connect(self._apply_effect_recipe)
        effects_panel.alternateZoomRequested.connect(
            lambda intensity, percent: self.controller.apply_alternating_zoom(
                list(self.timeline_panel.selected_clip_ids), intensity=intensity,
                percent=percent,
            )
        )
        effects_panel.backgroundBlurRequested.connect(
            lambda: self.controller.apply_background_blur(
                list(self.timeline_panel.selected_clip_ids)
            )
        )
        effects_panel.kenBurnsPhotosRequested.connect(
            lambda intensity: self.controller.apply_ken_burns_to_photos(intensity=intensity)
        )
        effects_panel.copyEffectsRequested.connect(
            lambda: self._with_effect_clip(
                lambda clip_id: self.controller.copy_effects_to_clips(
                    clip_id, list(self.timeline_panel.selected_clip_ids)
                )
            )
        )
        # V0.10.7 : onglet Calque.
        layer_panel = self.inspector_widget.layer_panel
        layer_panel.layerChangeRequested.connect(
            lambda values: self.controller.set_clip_layer(
                list(self.timeline_panel.selected_clip_ids), dict(values)
            )
        )
        # V0.10.8 : masques.
        self._mask_target: tuple[str, str | None] | None = None
        layer_panel.maskDrawRequested.connect(lambda shape: self._start_mask_draw(shape))
        layer_panel.maskRedrawRequested.connect(
            lambda mask_id, shape: self._start_mask_draw(shape, mask_id)
        )
        layer_panel.maskChangeRequested.connect(
            lambda mask_id, values: self._with_layer_clip(
                lambda clip_id: self.controller.update_clip_mask(clip_id, mask_id, dict(values))
            )
        )
        layer_panel.maskRemoveRequested.connect(
            lambda mask_id: self._with_layer_clip(
                lambda clip_id: self.controller.remove_clip_mask(clip_id, mask_id)
            )
        )
        self.monitor.maskRectDrawn.connect(self._mask_rect_drawn)
        # V0.10.9 : fond vert.
        layer_panel.chromaToggleRequested.connect(
            lambda enabled: self.controller.enable_chroma_key(
                list(self.timeline_panel.selected_clip_ids), enabled
            )
        )
        layer_panel.chromaPickRequested.connect(self._start_color_pick)
        self.monitor.colorPicked.connect(
            lambda payload: self.controller.pick_chroma_color(*payload)
        )
        # V0.10.9 : onglet Calque ouvert -> les masques se déplacent à la souris.
        self.monitor.maskEdited.connect(
            lambda payload: self.controller.update_clip_mask(
                payload[0], payload[1],
                dict(zip(("x", "y", "w", "h"), payload[2])),
            )
        )
        self.inspector_tabs.currentChanged.connect(
            lambda index: self.monitor.set_mask_edit_mode(
                index == self.inspector_widget.layer_tab_index
            )
        )
        layer_panel.presetRequested.connect(
            lambda key: self.controller.apply_layer_preset(
                list(self.timeline_panel.selected_clip_ids), key
            )
        )
        # V0.10.10 : vitesse, rembobinage, coupes J / L.
        inspector = self.inspector_widget
        inspector.speedRampRequested.connect(
            lambda clip_id, kind: self.controller.apply_speed_ramp(clip_id, kind)
        )
        inspector.reverseRequested.connect(self._reverse_requested)
        inspector.rewindRequested.connect(
            lambda clip_id: self.controller.apply_rewind_effect(clip_id)
        )
        inspector.detachAudioRequested.connect(
            lambda clip_id: self.controller.detach_audio_action(
                list(self.timeline_panel.selected_clip_ids) or [clip_id]
            )
        )
        inspector.jlCutRequested.connect(
            lambda clip_id, kind, seconds: self.controller.apply_jl_cut(clip_id, kind, seconds)
        )
        self.inspector_widget.transitionApplyRequested.connect(
            self._apply_transition_from_effects
        )
        self.inspector_widget.transitionConfigureRequested.connect(
            self._configure_transition_family
        )
        self.inspector_widget.transitionEditRequested.connect(
            self._open_transition_editor
        )
        self.inspector_widget.transitionDurationChangeRequested.connect(
            self._change_transition_duration
        )
        self.inspector_widget.transitionRemoveRequested.connect(
            self._remove_transition
        )
        self.inspector_widget.transitionResetRequested.connect(
            self._reset_transition
        )
        self.inspector_widget.volumePreviewRequested.connect(
            self.controller.preview_clip_volume
        )
        self.inspector_widget.volumePreviewRequested.connect(
            self.timeline_panel.preview_clip_volume
        )
        self.inspector_widget.volumeChangeRequested.connect(
            self.controller.set_clip_volume
        )
        self.inspector_widget.muteChangeRequested.connect(
            self.controller.set_clip_muted
        )
        self.inspector_widget.audioResetRequested.connect(
            self.controller.reset_clip_audio
        )
        self.inspector_widget.transformChangeRequested.connect(
            self.controller.set_clip_transform
        )
        self.inspector_widget.keyframeTransformChangeRequested.connect(
            self.controller.set_transform_keyframe_values
        )
        self.inspector_widget.transformResetRequested.connect(
            self.controller.reset_clip_transform
        )
        self.inspector_widget.keyframeAddRequested.connect(
            self.controller.add_transform_keyframe
        )
        self.inspector_widget.keyframeRemoveRequested.connect(
            self.controller.remove_transform_keyframe
        )
        self.inspector_widget.keyframeClearRequested.connect(
            self.controller.clear_transform_keyframes
        )
        self.inspector_widget.keyframeInterpolationRequested.connect(
            self.controller.set_transform_keyframe_interpolation
        )
        self.inspector_widget.propertyKeyframeToggleRequested.connect(
            self.controller.toggle_property_keyframe
        )
        self.inspector_widget.propertyKeyframeInterpolationRequested.connect(
            self.controller.set_property_keyframe_interpolation
        )
        self.inspector_widget.propertyResetRequested.connect(
            self.controller.reset_clip_property
        )
        self.inspector_widget.propertiesCopyRequested.connect(
            self.controller.copy_clip_properties
        )
        self.inspector_widget.propertiesPasteRequested.connect(
            self.controller.paste_clip_properties
        )
        self.inspector_widget.keyframeSeekRequested.connect(
            self.playback.seek_timeline
        )
        self.inspector_widget.fadeChangeRequested.connect(
            self.controller.set_clip_fades
        )
        self.inspector_widget.cropChangeRequested.connect(
            self.controller.set_clip_crop
        )
        self.inspector_widget.cropModeRequested.connect(
            self.monitor.set_crop_mode
        )
        self.inspector_widget.fitRequested.connect(
            self.controller.fit_clip_to_frame
        )
        self.inspector_widget.flipChangeRequested.connect(
            self.controller.set_clip_flips
        )
        self.inspector_widget.colorPreviewRequested.connect(
            self.controller.preview_clip_color
        )
        self.inspector_widget.colorChangeRequested.connect(
            self.controller.commit_clip_color
        )
        self.inspector_widget.colorEnabledRequested.connect(
            self.controller.set_clip_color_enabled
        )
        self.inspector_widget.colorResetRequested.connect(
            self.controller.reset_clip_color
        )
        self.inspector_widget.colorAutoRequested.connect(
            self._start_auto_color
        )
        self.inspector_widget.colorCopyRequested.connect(
            self.controller.copy_clip_color
        )
        self.inspector_widget.colorPasteRequested.connect(
            self.controller.paste_clip_color
        )
        self.inspector_widget.lutImportRequested.connect(self._import_lut)
        self.inspector_widget.lutGalleryRequested.connect(self._open_lut_gallery)
        self.inspector_widget.lutRelinkRequested.connect(self._relink_lut)
        self.inspector_widget.lutSelectionRequested.connect(
            self.controller.select_clip_lut
        )
        self.inspector_widget.lutPreviewRequested.connect(
            self.controller.preview_clip_lut_intensity
        )
        self.inspector_widget.lutChangeRequested.connect(
            self.controller.commit_clip_lut_intensity
        )
        self.inspector_widget.lutEnabledRequested.connect(
            self.controller.set_clip_lut_enabled
        )
        self.inspector_widget.lutClearRequested.connect(
            self.controller.clear_clip_lut
        )
        self.inspector_widget.titleChangeRequested.connect(self.controller.update_title)
        self.inspector_widget.titleDeleteRequested.connect(self._delete_title)
        self.inspector_widget.titlePropertyKeyframeToggleRequested.connect(
            self.controller.toggle_title_property_keyframe
        )
        self.inspector_widget.titlePropertyKeyframeInterpolationRequested.connect(
            self.controller.set_title_property_keyframe_interpolation
        )
        self.inspector_widget.titleKeyframePointRequested.connect(
            self.controller.set_title_keyframe_point
        )
        self.inspector_widget.titleKeyframePointRemoveRequested.connect(
            self.controller.remove_title_keyframe_point
        )
        self.inspector_widget.titleKeyframePointInterpolationRequested.connect(
            self.controller.set_title_keyframe_point_interpolation
        )
        self.inspector_widget.titleRestoreRequested.connect(self.controller.restore_title)
        self.inspector_widget.titleKeyframesClearRequested.connect(
            self.controller.clear_title_keyframes
        )
        self.inspector_widget.titleAnimationSetRequested.connect(
            self.controller.set_title_animation
        )
        self.inspector_widget.titleAnimationRemoveRequested.connect(
            self.controller.remove_title_animation
        )
        self.inspector_widget.subtitleChangeRequested.connect(
            self.controller.update_subtitle_cue
        )
        self.inspector_widget.subtitleTrackChangeRequested.connect(
            self.controller.set_subtitle_track_settings
        )
        self.inspector_widget.subtitleDeleteRequested.connect(
            self._delete_subtitle
        )
        self.inspector_widget.subtitleEditorRequested.connect(
            self._open_subtitle_editor_for
        )
        self.monitor.directEditStarted.connect(
            self.controller.begin_direct_visual_edit
        )
        self.monitor.transformPreviewRequested.connect(
            self.controller.preview_direct_transform
        )
        self.monitor.transformCommitted.connect(
            self.controller.commit_direct_transform
        )
        self.monitor.cropPreviewRequested.connect(
            self.controller.preview_direct_crop
        )
        self.monitor.cropCommitted.connect(
            self.controller.commit_direct_crop
        )
        self.monitor.titleDirectEditStarted.connect(
            self.controller.begin_direct_title_edit
        )
        self.monitor.titleTransformPreviewRequested.connect(
            self.controller.preview_direct_title_transform
        )
        self.monitor.titleTransformCommitted.connect(
            self.controller.commit_direct_title_transform
        )
        self.monitor.subtitleDirectEditStarted.connect(
            self.controller.begin_direct_subtitle_edit
        )
        self.monitor.subtitlePositionPreviewRequested.connect(
            self.controller.preview_direct_subtitle_position
        )
        self.monitor.subtitlePositionCommitted.connect(
            self.controller.commit_direct_subtitle_position
        )
        self.ai_panel.analysisRequested.connect(self._start_silence_analysis)
        self.ai_panel.applyRequested.connect(self._apply_silence_proposals)
        self.ai_panel.speedUpRequested.connect(self._speed_up_silence_proposals)
        self.ai_panel.autoZoomRequested.connect(self._start_autozoom)
        self.ai_panel.sceneDetectionRequested.connect(self._start_scene_detection)
        self.ai_panel.sceneApplyRequested.connect(self._apply_scene_cuts)
        self.ai_panel.audioEnhancementRequested.connect(
            self.controller.set_voice_enhancement
        )
        # V0.13.5 : son de la voix.
        voice = self.ai_panel.voice_panel
        voice.analyzeRequested.connect(
            lambda ids, settings: self._start_voice_task("analyze", ids, settings))
        voice.compareToggled.connect(self._compare_voice)
        voice.cleanApplyRequested.connect(self._apply_clean_voice)
        voice.cleanRemoveRequested.connect(self._remove_clean_voice)
        voice.duckRequested.connect(self._start_ducking)
        voice.duckRemoveRequested.connect(self._remove_ducking)
        voice.loudnessRequested.connect(lambda ids: self._start_voice_task("loudness", ids))
        voice.cancelRequested.connect(self.voice_controller.cancel)
        self.voice_controller.started.connect(
            lambda _task: voice.set_running(True, "Analyse du son…"))
        self.voice_controller.progress.connect(voice.set_progress)
        self.voice_controller.done.connect(self._voice_task_done)
        self.voice_controller.failed.connect(lambda message: voice.set_status(message))
        self.voice_controller.finished.connect(lambda: voice.set_running(False))
        self.ai_panel.cancelRequested.connect(self.silence_controller.cancel)
        self.ai_panel.cancelRequested.connect(self.autozoom_controller.cancel)
        self.ai_panel.cancelRequested.connect(self.scene_detection_controller.cancel)
        self.ai_panel.cancelRequested.connect(self.stabilization_controller.cancel)
        self.ai_panel.stabilizeRequested.connect(self._start_stabilization)
        self.ai_panel.stabilizeRemoveRequested.connect(
            lambda clip_id: self.controller.set_stabilization(clip_id, "")
        )
        self.ai_panel.stabilizeCompareToggled.connect(self._compare_stabilization)
        self.stabilization_controller.analysisStarted.connect(
            self.ai_panel.set_stabilize_running
        )
        self.stabilization_controller.analysisProgress.connect(
            self.ai_panel.set_stabilize_progress
        )
        self.stabilization_controller.analysisCompleted.connect(
            self._stabilization_completed
        )
        self.stabilization_controller.analysisFailed.connect(self._stabilization_failed)
        self.stabilization_controller.analysisCancelled.connect(
            lambda: self.ai_panel.set_stabilize_finished("Analyse annulée.")
        )
        # V0.8.0 visages
        self.ai_panel.faceAnalysisRequested.connect(self._start_face_analysis)
        self.ai_panel.faceCancelRequested.connect(self.face_blur_controller.cancel)
        self.ai_panel.faceBlurApplyRequested.connect(self._apply_face_blur)
        self.ai_panel.faceBlurRemoveRequested.connect(
            lambda clip_id: self.controller.set_face_blur(clip_id, ())
        )
        self.ai_panel.faceBlurCompareToggled.connect(self._compare_face_blur)
        # V0.12.0 détourage
        self.ai_panel.cutoutAnalysisRequested.connect(self._start_cutout)
        self.ai_panel.cutoutChangeRequested.connect(
            lambda clip_id, values: self.controller.set_subject_cutout(clip_id, dict(values))
        )
        self.ai_panel.cutoutRemoveRequested.connect(
            lambda clip_id: self.controller.set_subject_cutout(clip_id, {"subject_mode": ""})
        )
        self.ai_panel.cutoutCompareToggled.connect(self._compare_cutout)
        self.ai_panel.cutoutTextBehindRequested.connect(self._add_text_behind_subject)
        self.ai_panel.cutoutCancelRequested.connect(self._cancel_cutout)
        self.cutout_controller.analysisStarted.connect(self.ai_panel.set_cutout_running)
        self.cutout_controller.analysisProgress.connect(self.ai_panel.set_cutout_progress)
        self.cutout_controller.analysisCompleted.connect(self._cutout_completed)
        self.cutout_controller.analysisFailed.connect(self._cutout_failed)
        self.cutout_controller.analysisCancelled.connect(
            lambda: self.ai_panel.set_cutout_finished("Détourage annulé.")
        )
        self.ai_panel.subjectDrawRequested.connect(self._subject_draw)
        self.ai_panel.subjectTrackRequested.connect(self._subject_track)
        self.ai_panel.subjectFollowRequested.connect(self._subject_follow)
        self.ai_panel.subjectFrameRequested.connect(self._subject_frame)
        self.ai_panel.subjectRectVisibleChanged.connect(self._subject_rect_visible_changed)
        try:
            shown = QSettings().value("ai/subject_rect_visible", True, type=bool)
        except Exception:  # noqa: BLE001 - préférence facultative
            shown = True
        self.ai_panel.subject_show_rect.setChecked(bool(shown))
        self.monitor.set_subject_rect_visible(bool(shown))
        self.ai_panel.subjectClearRequested.connect(self._subject_clear)
        self.ai_panel.subjectCancelRequested.connect(self.subject_controller.cancel)
        self.monitor.subjectRectDrawn.connect(self._subject_rect_drawn)
        self.monitor.subjectDrawModeChanged.connect(self._subject_draw_mode_changed)
        self.subject_controller.trackingProgress.connect(self.ai_panel.set_subject_progress)
        self.subject_controller.trackingCompleted.connect(self._subject_track_completed)
        self.subject_controller.trackingFailed.connect(self._subject_track_failed)
        self.subject_controller.trackingCancelled.connect(
            lambda: self._subject_refresh("Suivi annulé.", running=False)
        )
        self.face_blur_controller.analysisStarted.connect(self.ai_panel.set_faces_running)
        self.face_blur_controller.analysisProgress.connect(self.ai_panel.set_faces_progress)
        self.face_blur_controller.analysisCompleted.connect(self._face_analysis_completed)
        self.face_blur_controller.analysisFailed.connect(self._face_analysis_failed)
        self.face_blur_controller.analysisCancelled.connect(
            lambda: self.ai_panel.set_faces_finished("Analyse annulée.")
        )
        self.ai_panel.previewRangesChanged.connect(
            self.timeline_panel.set_silence_preview_ranges
        )
        self.ai_panel.scenePreviewPointsChanged.connect(
            self.timeline_panel.set_scene_preview_points
        )
        self.ai_panel.seekRequested.connect(self.playback.seek_timeline)
        self.silence_controller.analysisStarted.connect(
            self.ai_panel.set_analysis_running
        )
        self.silence_controller.analysisProgress.connect(self.ai_panel.set_progress)
        self.silence_controller.analysisCompleted.connect(
            self.ai_panel.set_analysis_result
        )
        self.silence_controller.analysisFailed.connect(self._silence_analysis_failed)
        self.silence_controller.analysisCancelled.connect(
            self.ai_panel.set_analysis_cancelled
        )
        self.autozoom_controller.started.connect(
            self.ai_panel.set_autozoom_job_started
        )
        self.autozoom_controller.progress.connect(
            self.ai_panel.set_autozoom_progress
        )
        self.autozoom_controller.completed.connect(self._autozoom_completed)
        self.autozoom_controller.failed.connect(self._autozoom_failed)
        self.autozoom_controller.cancelled.connect(self.ai_panel.set_autozoom_cancelled)
        self.autozoom_controller.queued.connect(self.ai_panel.set_autozoom_queued)
        self.autozoom_controller.queueChanged.connect(
            self.ai_panel.set_autozoom_queue
        )
        self.scene_detection_controller.analysisStarted.connect(
            self.ai_panel.set_scene_running
        )
        self.scene_detection_controller.analysisProgress.connect(
            self.ai_panel.set_scene_progress
        )
        self.scene_detection_controller.analysisCompleted.connect(
            self.ai_panel.set_scene_result
        )
        self.scene_detection_controller.analysisFailed.connect(
            self._scene_detection_failed
        )
        self.scene_detection_controller.analysisCancelled.connect(
            self.ai_panel.set_scene_cancelled
        )
        self.color_controller.started.connect(
            lambda clip_id: self.inspector_widget.set_auto_color_running(
                clip_id, True
            )
        )
        self.color_controller.completed.connect(self._auto_color_completed)
        self.color_controller.failed.connect(self._auto_color_failed)
        self.subtitle_window.transcriptionRequested.connect(
            self._start_transcription
        )
        self.subtitle_window.cancelRequested.connect(
            self.transcription_controller.cancel
        )
        self.subtitle_window.subtitlesChanged.connect(
            lambda cues, label, synced: self.controller.set_subtitles(
                list(cues),
                history_label=str(label),
                mark_timeline_synced=bool(synced),
            )
        )
        self.subtitle_window.transcriptionProfileChanged.connect(
            self.transcription_controller.preload
        )
        self.subtitle_window.trackSettingsChanged.connect(
            lambda values: self.controller.set_subtitle_track_settings(dict(values))
        )
        self.subtitle_window.shiftRequested.connect(
            lambda delta: self.controller.shift_subtitles(int(delta))
        )
        self.subtitle_window.removeOutsideRequested.connect(
            self.controller.remove_subtitles_outside_timeline
        )
        self.subtitle_window.convertToTitlesRequested.connect(
            self.controller.convert_subtitles_to_titles
        )
        self.subtitle_window.regroupRequested.connect(
            lambda words, lines: self.controller.regroup_subtitles(int(words), int(lines))
        )
        # V0.13.0 : langues des sous-titres.
        self.subtitle_window.languageSwitchRequested.connect(
            self.controller.switch_subtitle_language)
        self.subtitle_window.languageCodeRequested.connect(
            self.controller.set_subtitle_language_code)
        self.subtitle_window.languageRemoveRequested.connect(
            self.controller.remove_subtitle_language)
        self.subtitle_window.translationRequested.connect(self._start_translation)
        self.subtitle_window.translationCancelRequested.connect(
            self.translation_controller.cancel)
        self.translation_controller.started.connect(
            self.subtitle_window.set_translation_running)
        self.translation_controller.progress.connect(
            self.subtitle_window.set_translation_progress)
        self.translation_controller.translated.connect(self._translation_done)
        self.translation_controller.failed.connect(self._translation_failed)
        self.translation_controller.finished.connect(
            lambda: self.subtitle_window.set_translation_finished())
        self.subtitle_window.seekRequested.connect(self.playback.seek_timeline)
        self.subtitle_window.textEditRequested.connect(self._open_text_edit_window)
        # V0.13.3 : personnes qui parlent.
        speakers_dialog = self.subtitle_window.speakers_dialog
        speakers_dialog.detectRequested.connect(self._start_speaker_detection)
        speakers_dialog.cancelRequested.connect(self.speaker_controller.cancel)
        speakers_dialog.renameRequested.connect(self.controller.rename_speaker)
        speakers_dialog.colorRequested.connect(self.controller.set_speaker_color)
        speakers_dialog.mergeRequested.connect(self.controller.merge_speakers)
        speakers_dialog.colorsToggled.connect(self.controller.set_speaker_colors_enabled)
        speakers_dialog.forgetRequested.connect(self.controller.forget_speakers)
        self.subtitle_window.cueSpeakerRequested.connect(
            lambda ids, speaker: self.controller.set_cues_speaker(list(ids), str(speaker)))
        self.speaker_controller.started.connect(speakers_dialog.set_running)
        self.speaker_controller.progress.connect(speakers_dialog.set_progress)
        self.speaker_controller.detected.connect(self._speakers_detected)
        self.speaker_controller.failed.connect(self._speaker_detection_failed)
        self.speaker_controller.finished.connect(lambda: speakers_dialog.set_finished())
        self.text_edit_window.seekRequested.connect(self.playback.seek_timeline)
        self.text_edit_window.applyRequested.connect(
            lambda ranges, words, pauses: self.controller.remove_spoken_ranges(
                list(ranges), words=int(words), pauses=int(pauses)))
        self.subtitle_window.errorOccurred.connect(self._show_error)
        self.subtitle_window.shortcutIsolationChanged.connect(
            self._set_subtitle_shortcut_isolation
        )
        self.transcription_controller.started.connect(
            self.subtitle_window.set_transcription_running
        )
        self.transcription_controller.progress.connect(
            self.subtitle_window.set_transcription_progress
        )
        self.transcription_controller.completed.connect(
            self._transcription_completed
        )
        self.transcription_controller.failed.connect(
            self.subtitle_window.set_transcription_failed
        )
        self.transcription_controller.cancelled.connect(
            self.subtitle_window.set_transcription_cancelled
        )
        self.timeline_panel.view.selectionChanged.connect(self._selection_changed)

        self.playback.timelinePositionChanged.connect(self.monitor.set_position)
        self.playback.timelinePositionChanged.connect(self.timeline_panel.set_position)
        self.playback.timelinePositionChanged.connect(
            self.inspector_widget.set_playhead_position
        )
        self.playback.timelinePositionChanged.connect(
            self.subtitle_window.set_position
        )
        self.playback.durationChanged.connect(self.monitor.set_duration)
        self.playback.playingChanged.connect(self.monitor.set_playing)
        self.playback.playingChanged.connect(self._multicam_flush)
        self.playback.playingChanged.connect(self.timeline_panel.set_playing)
        self.timeline_panel.followModeChanged.connect(
            lambda enabled: diagnostic_log(
                "timeline_follow_changed", enabled=bool(enabled)
            )
        )
        self.timeline_panel.followSuspendedChanged.connect(
            lambda suspended: diagnostic_log(
                "timeline_follow_suspended", suspended=bool(suspended)
            )
        )
        self.playback.previewStatusChanged.connect(self.monitor.set_preview_status)
        self.playback.frameReady.connect(self.monitor.set_frame)
        self.playback.proxyProgressChanged.connect(self.monitor.set_proxy_progress)
        self.playback.loadingChanged.connect(self.monitor.set_loading)
        self.monitor.playbackResolutionRequested.connect(
            self.playback.set_playback_resolution
        )
        self.monitor.framePainted.connect(self.playback.record_frame_painted)
        self.playback.errorOccurred.connect(self._show_error)
        self.playback.statusMessage.connect(
            lambda message: self.statusBar().showMessage(message, 8000)
        )

        self.controller.projectChanged.connect(self._on_project_changed)
        self.controller.mediaChanged.connect(self.media_widget.set_media)
        # Les éditions réussies envoient les deux signaux consécutivement.
        # Si seul timelineChanged arrive (ex. déplacement refusé), remettre
        # quand même les éléments graphiques à leur place au prochain tour.
        self._timeline_fallback = QTimer(self)
        self._timeline_fallback.setSingleShot(True)
        self._timeline_fallback.timeout.connect(self.timeline_panel.refresh)
        self.controller.timelineChanged.connect(lambda _: self._timeline_fallback.start(0))
        self.controller.dirtyChanged.connect(lambda _dirty: self._update_title())
        self.controller.historyChanged.connect(self._history_changed)
        self.controller.lutLibraryChanged.connect(
            self.inspector_widget.set_lut_library
        )
        self.controller.statusMessage.connect(
            lambda message: self.statusBar().showMessage(message, 7000)
        )
        self.controller.errorOccurred.connect(self._show_error)

    def _new_project(self) -> None:
        self.inspector_widget.flush_title_edit()
        if self._confirm_discard_changes():
            self.silence_controller.cancel()
            self.ai_panel.clear_result()
            self.scene_detection_controller.cancel()
            self.transcription_controller.cancel()
            self.ai_panel.clear_scene_result()
            self._subject_clear()
            self.controller.new_project()

    def _open_project(self) -> None:
        self.inspector_widget.flush_title_edit()
        if not self._confirm_discard_changes():
            return
        self.silence_controller.cancel()
        self.ai_panel.clear_result()
        self.scene_detection_controller.cancel()
        self.transcription_controller.cancel()
        self.ai_panel.clear_scene_result()
        self._subject_clear()
        filename, _ = QFileDialog.getOpenFileName(
            self,
            "Ouvrir un projet Cuvio",
            "",
            "Projet Cuvio (*.cuvio.json *.cutdeck.json);;Fichier JSON (*.json)",
        )
        if filename:
            self.controller.open_project(filename)

    def _cancel_clip_jobs(self) -> None:
        """Analyses liées aux clips de la séquence ouverte (avant d'en changer)."""

        self.inspector_widget.flush_title_edit()
        self.silence_controller.cancel()
        self.ai_panel.clear_result()
        self.scene_detection_controller.cancel()
        self.transcription_controller.cancel()
        self.ai_panel.clear_scene_result()
        self._subject_clear()

    def _pick_under_playhead(self) -> None:
        timeline = self.controller.project.timeline
        t = int(self.playback.timeline_position_us)
        clip = timeline.clip_at(t)
        if clip is None:
            clip = next((c for c in timeline.clips
                         if not timeline.is_video_track(c.track)
                         and c.timeline_start_us <= t < c.timeline_end_us), None)
        if clip is None:
            self.statusBar().showMessage("Placez la tête de lecture sur un clip.", 4000)
            return
        self.timeline_panel.view.select_clip_ids([clip.id])

    def _sidebar_changed(self, *_args) -> None:
        tool = self.ai_panel.current_tool()
        if self.sidebar_tabs.currentWidget() is self.ai_tab and tool:
            self._fit_sidebar_to_tool(max(tool.body.minimumSizeHint().width(),
                                          tool.body.sizeHint().width()) + 46)
        else:
            self._fit_sidebar_to_tool(0)

    def _fit_sidebar_to_tool(self, needed: int) -> None:
        """V0.14.6 : une page d'outil IA élargit le panneau de gauche si ses
        réglages n'y tiennent pas ; le retour à la grille rend la largeur."""

        splitter = self.workspace_splitter
        sizes = splitter.sizes()
        if len(sizes) < 3 or self.sidebar_tabs.isHidden():
            return
        if needed <= 0:
            previous = getattr(self, "_sidebar_width_before_tool", None)
            self._sidebar_width_before_tool = None
            if previous is not None and sizes[0] > previous:
                sizes[1] += sizes[0] - previous
                sizes[0] = previous
                splitter.setSizes(sizes)
            return
        if self.sidebar_tabs.currentWidget() is not self.ai_tab:
            return
        target = min(int(needed), 480)
        if sizes[0] >= target:
            return
        if getattr(self, "_sidebar_width_before_tool", None) is None:
            self._sidebar_width_before_tool = sizes[0]
        grow = min(target - sizes[0], max(0, sizes[1] - 360))
        if grow > 0:
            sizes[0] += grow
            sizes[1] -= grow
            splitter.setSizes(sizes)

    # -- V0.14.6 : séquences ---------------------------------------------------------

    def _build_sequence_tabs(self) -> None:
        from cuvio.ui.sequence_tabs import SequenceTabs

        self.sequence_tabs = SequenceTabs()
        row = self.sequence_tabs.layout()
        row.removeItem(row.itemAt(row.count() - 1))
        row.addSpacing(12)
        row.addWidget(self.timeline_panel.navigator, 1)
        self.sequence_tabs.menu_shower = lambda menu, pos: self.commands.show_menu(menu, pos)
        layout = self.timeline_panel.layout()
        if layout is not None and hasattr(layout, "insertWidget"):
            layout.insertWidget(0, self.sequence_tabs)
        self.sequence_tabs.activateRequested.connect(self._activate_sequence)
        self.sequence_tabs.newRequested.connect(self._new_sequence)
        self.sequence_tabs.renameRequested.connect(self._rename_sequence)
        self.sequence_tabs.duplicateRequested.connect(self._duplicate_sequence)
        self.sequence_tabs.deleteRequested.connect(self._delete_sequence)
        self.sequence_tabs.moveRequested.connect(self.controller.move_sequence)
        self.controller.projectChanged.connect(lambda _p: self._refresh_sequence_tabs())
        self._refresh_sequence_tabs()

    def _refresh_sequence_tabs(self) -> None:
        tabs = getattr(self, "sequence_tabs", None)
        if tabs is None:
            return
        sequences = self.controller.sequence_list()
        active = self.controller.active_sequence_id
        if tabs.sequence_ids() == [i for i, _n in sequences] and tabs.names() == [
                n for _i, n in sequences] and tabs.current_id() == active:
            return
        tabs.set_sequences(sequences, active)

    def _need_several_sequences(self) -> str | None:
        return None if len(self.controller.project.sequences) > 1 else \
            "Une seule séquence dans ce projet (Séquence › Nouvelle séquence)."

    def _activate_sequence(self, sequence_id: str) -> None:
        if sequence_id == self.controller.active_sequence_id:
            return
        self._cancel_clip_jobs()
        self.controller.activate_sequence(sequence_id)
        self._refresh_sequence_tabs()

    def _cycle_sequence(self, step: int) -> None:
        ids = [i for i, _n in self.controller.sequence_list()]
        if len(ids) < 2:
            return
        index = ids.index(self.controller.active_sequence_id)
        self._activate_sequence(ids[(index + step) % len(ids)])

    def _new_sequence(self) -> None:
        self._cancel_clip_jobs()
        self.controller.new_sequence()
        self._refresh_sequence_tabs()

    def _duplicate_sequence(self, sequence_id: str | None) -> None:
        self._cancel_clip_jobs()
        self.controller.duplicate_sequence(sequence_id)
        self._refresh_sequence_tabs()

    def _rename_sequence(self, sequence_id: str | None) -> None:
        from PySide6.QtWidgets import QInputDialog

        slot = self.controller.project.sequence(sequence_id or self.controller.active_sequence_id)
        if slot is None:
            return
        name, accepted = QInputDialog.getText(
            self, "Renommer la séquence", "Nom de la séquence :", text=slot.name)
        if accepted:
            self.controller.rename_sequence(slot.id, name)
            self._refresh_sequence_tabs()

    def _delete_sequence(self, sequence_id: str | None) -> None:
        slot = self.controller.project.sequence(sequence_id or self.controller.active_sequence_id)
        if slot is None:
            return
        if slot.is_open:
            self._cancel_clip_jobs()
        self.controller.delete_sequence(slot.id)
        self._refresh_sequence_tabs()

    def _import_project(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(
            self,
            "Importer un projet (Cuvio, Premiere Pro ou DaVinci Resolve)",
            "",
            "Tous les projets (*.cuvio.json *.cutdeck.json *.json *.prproj *.xml *.fcpxml *.drp);;"
            "Projet Cuvio (*.cuvio.json *.cutdeck.json);;Projet Premiere Pro (*.prproj);;"
            "XML Premiere / DaVinci (*.xml *.fcpxml);;Fichier JSON (*.json)",
        )
        if filename and filename.lower().endswith(
                (".prproj", ".xml", ".fcpxml", ".fcpxmld", ".drp")):
            # V0.23.1 : un projet Premiere ou un XML arrive dans une nouvelle séquence
            from cuvio.ui import pro_tools

            self._cancel_clip_jobs()
            pro_tools.import_xml(self, filename)
            self._refresh_sequence_tabs()
            return
        if filename:
            self._cancel_clip_jobs()
            self.controller.import_project_sequences(filename)
            self._refresh_sequence_tabs()

    # -- V0.16.1 : paroles de la musique -----------------------------------------------

    def _lyrics_reason(self) -> str | None:
        from cuvio.services.lyrics import music_clip_for_lyrics

        if music_clip_for_lyrics(self.controller.project) is None:
            return "Pose d’abord une musique dans la séquence."
        if self.transcription_controller.is_running:
            return "Une transcription est déjà en cours."
        return None

    def _lyrics_song_guess(self) -> tuple[str, str]:
        from cuvio.services.lyrics import music_clip_for_lyrics
        from cuvio.services.lyrics_online import guess_song

        project = self.controller.project
        clip = music_clip_for_lyrics(project)
        media = project.media.get(clip.media_id) if clip is not None else None
        return guess_song(media.filename) if media is not None else ("", "")

    def _ask_lyrics(self) -> None:
        """Artiste, titre (devinés d'après le fichier), langue : les paroles sont
        d'abord cherchées en ligne (exactes et datées), sinon écoutées."""

        from PySide6.QtWidgets import (
            QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit,
        )

        from cuvio.core.subtitle_languages import LANGUAGES

        artist, title = self._lyrics_song_guess()
        dialog = QDialog(self)
        dialog.setWindowTitle("Paroles de la musique")
        form = QFormLayout(dialog)
        note = QLabel(
            "Les paroles exactes sont cherchées en ligne (LRCLIB), déjà calées sur la "
            "chanson. Si la chanson n’y est pas, Cuvio l’écoute (moins exact, plus long).")
        note.setWordWrap(True)
        form.addRow(note)
        artist_edit, title_edit = QLineEdit(artist), QLineEdit(title)
        form.addRow("Artiste", artist_edit)
        form.addRow("Titre", title_edit)
        online_box = QCheckBox("Chercher les paroles en ligne")
        online_box.setChecked(True)
        form.addRow(online_box)
        language_combo = QComboBox()
        language_combo.addItem("Détecter la langue (si écoute)", "")
        for code, name, _native in LANGUAGES[:12]:
            language_combo.addItem(name, code)
        form.addRow("Langue", language_combo)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        song = (artist_edit.text().strip(), title_edit.text().strip()) \
            if online_box.isChecked() else None
        self._start_lyrics(str(language_combo.currentData() or "") or None, song=song)

    def _start_lyrics(self, language: str | None = None, *, song="auto") -> None:
        reason = self._lyrics_reason()
        if reason:
            self.statusBar().showMessage(reason, 6000)
            return
        if song == "auto":
            song = self._lyrics_song_guess()
        self._lyrics_pending = True
        self._detect_speakers_after_transcription = False
        self._transcription_timeline_signature = timeline_audio_signature(
            self.controller.project)
        self._open_subtitle_window()
        self.transcription_controller.start(
            self.controller.project, language=language,
            profile=self.subtitle_window.transcription_profile(),
            lyrics=True, song=song)
        self.statusBar().showMessage(
            "Paroles de la musique : recherche en cours (voir la fenêtre Sous-titres)…", 8000)

    # -- V0.17.0 : bibliothèque de sons -----------------------------------------------

    def _show_sound_library(self) -> None:
        index = self.sidebar_tabs.indexOf(self.sound_widget)
        if index >= 0:
            self.sidebar_tabs.setCurrentIndex(index)
        self.sound_widget.focus_search()

    # -- V0.19.0 : multicam ----------------------------------------------------------

    def _run_montage_tool(self, command_id: str) -> None:
        result = self.commands.trigger(command_id)
        if not result.ok and result.reason:
            self.statusBar().showMessage(result.reason, 6000)

    def _ffmpeg_path(self) -> str:
        try:
            return self.controller.export_engine.tools.ffmpeg or ""
        except Exception:  # noqa: BLE001
            return ""

    def _multicam_create_reason(self) -> str | None:
        media = self.controller.project.media.values()
        videos = [m for m in media if m.has_video and not m.is_image]
        sounds = [m for m in media if m.has_audio]
        if not videos or len(videos) + len([m for m in sounds if not m.has_video]) < 2:
            return "Importe d'abord au moins deux caméras (ou une caméra et un micro à part)."
        return None

    def _virtual_multicam_media(self):
        """La prise du faux multicam : la vidéo choisie dans Médias, sinon le plan
        sélectionné de la timeline, sinon la seule vidéo du projet."""

        media = self.controller.project.media
        for media_id in self.media_widget.selected_media_ids:
            item = media.get(media_id)
            if item is not None and item.has_video and not item.is_image:
                return item
        for clip in self._selected_clips():
            item = media.get(clip.media_id)
            if item is not None and item.has_video and not item.is_image:
                return item
        videos = [m for m in media.values() if m.has_video and not m.is_image]
        return videos[0] if len(videos) == 1 else None

    def _virtual_multicam_reason(self) -> str | None:
        if self._virtual_multicam_media() is None:
            return "Choisis la vidéo (interview, podcast, vlog) dans l'onglet Médias."
        return None

    def _create_virtual_multicam(self, rhythm: str | None = None) -> None:
        """V0.19.6 : faux multicam. On cherche les visages (dans un fil), on crée la
        séquence (un Ctrl+Z), puis le montage automatique selon qui parle."""

        from PySide6.QtCore import QThread, Signal
        from PySide6.QtWidgets import QInputDialog, QProgressDialog

        from cuvio.services import virtual_multicam
        from cuvio.services.multicam import AngleSync

        media = self._virtual_multicam_media()
        if media is None:
            self.statusBar().showMessage("Choisis d'abord la vidéo dans l'onglet Médias.", 6000)
            return
        if rhythm is None:
            labels = ["Posé (plans de 6 à 12 s)", "Normal (3 à 7 s)", "Dynamique (1,5 à 4 s)"]
            keys = ["pose", "normal", "dynamique"]
            choice, ok = QInputDialog.getItem(
                self, "Faux multicam",
                f"« {media.filename} » : Cuvio fait un plan large et un plan serré sur "
                "chaque personne, puis monte selon qui parle.\nRythme :", labels, 1, False)
            if not ok:
                return
            rhythm = keys[labels.index(choice)]
        if getattr(self, "_virtual_worker", None) is not None:
            return
        analyzer = getattr(self, "_virtual_people_analyzer", None)
        ffmpeg = self._ffmpeg_path()
        progress = QProgressDialog("Je cherche les visages…", "Annuler", 0, 100, self)
        progress.setWindowTitle("Faux multicam")
        progress.setMinimumDuration(0)
        progress.setAutoClose(False)
        progress.setAutoReset(False)

        class _Worker(QThread):
            progressed = Signal(int, str)
            done = Signal(object, str)

            def __init__(self, parent) -> None:
                super().__init__(parent)
                self.stop = False

            def run(self) -> None:
                try:
                    if analyzer is not None:
                        people = analyzer(media)
                    else:
                        people = virtual_multicam.analyze_people(
                            media, ffmpeg=ffmpeg, cancel=lambda: self.stop,
                            progress=lambda p, t: self.progressed.emit(p, t))
                    self.done.emit(people, "annulé" if self.stop else "")
                except Exception as exc:  # noqa: BLE001
                    self.done.emit(None, str(exc))

        worker = _Worker(self)
        self._virtual_worker = worker
        progress.canceled.connect(lambda: setattr(worker, "stop", True))

        def progressed(value: int, text: str) -> None:
            progress.setValue(value)
            if text:
                progress.setLabelText(text)

        def finished(people, error: str) -> None:
            progress.close()
            self._virtual_worker = None
            if error or people is None:
                self.statusBar().showMessage(
                    "Faux multicam annulé." if error == "annulé"
                    else f"Faux multicam impossible : {error}", 8000)
                return
            if not people.people:
                self.statusBar().showMessage(
                    "Faux multicam : je ne vois pas de visage dans cette vidéo.", 8000)
                return
            virtual_multicam.remember_people(media.id, people)
            created = self.controller.create_multicam_sequence(
                [AngleSync(media.id, media.filename)], audio_ids=[],
                name="Faux multicam", virtual_people=people.people)
            if created:
                self._run_multicam_auto(rhythm, "parole", 0)

        worker.progressed.connect(progressed)
        worker.done.connect(finished)
        worker.start()

    def _multicam_reason(self) -> str | None:
        from cuvio.services import multicam_edit

        if not multicam_edit.is_multicam(self.controller.project.timeline):
            return "Ouvre une séquence multicam (Séquence › Créer une séquence multicam…)."
        return None

    def _multicam_angle_reason(self, index: int) -> str | None:
        from cuvio.services import multicam_edit

        reason = self._multicam_reason()
        if reason:
            return reason
        if index >= len(multicam_edit.angles(self.controller.project.timeline)):
            return f"Cette séquence multicam n'a pas d'angle {index + 1}."
        return None

    def _multicam_set_reason(self, index: int) -> str | None:
        reason = self._multicam_angle_reason(index)
        if reason:
            return reason
        if not any(c.multicam_angle >= 0 for c in self._selected_clips()):
            return "Sélectionne un plan de la séquence multicam (piste V1)."
        return None

    def _multicam_label(self, index: int, prefix: str) -> str:
        from cuvio.services import multicam_edit

        angles = multicam_edit.angles(self.controller.project.timeline)
        if index < len(angles):
            return f"{prefix}{angles[index]['label'].lower() if prefix else angles[index]['label']}" \
                   f" — {angles[index]['name'][:30]}"
        return f"{prefix}Angle {index + 1}"

    def _create_multicam(self) -> None:
        from cuvio.ui.multicam_dialog import MulticamDialog

        dialog = MulticamDialog(self.controller, list(self.media_widget.selected_media_ids), self,
                                ffmpeg=self._ffmpeg_path())
        self._multicam_dialog = dialog
        if dialog.exec() and dialog.created_id:
            if dialog.auto_rhythm != "un":
                self._run_multicam_auto(dialog.auto_rhythm, dialog.auto_mode, 0)
            self._show_angles_view()

    # -- V0.19.1 : montage multicam automatique ------------------------------------------

    def _show_multicam_auto(self) -> None:
        from cuvio.ui.multicam_dialog import MulticamAutoDialog

        dialog = getattr(self, "multicam_auto_dialog", None)
        if dialog is None:
            dialog = MulticamAutoDialog(self)
            dialog.monter.connect(self._run_multicam_auto)
            dialog.audioChosen.connect(self._multicam_main_audio)
            self.multicam_auto_dialog = dialog
        from cuvio.services import multicam_edit

        timeline = self.controller.project.timeline
        dialog.set_angles([a.get("name", "") for a in multicam_edit.angles(timeline)])
        dialog.set_sounds(multicam_edit.sound_sources(timeline), self._multicam_current_audio(),
                          self._multicam_best_audio())
        dialog.status.setText("")
        dialog.show()
        dialog.raise_()

    def _multicam_current_audio(self) -> str | None:
        from cuvio.core.models.timeline import AUDIO_TRACK_FIRST

        timeline = self.controller.project.timeline
        clips = sorted((c for c in timeline.clips if c.track == AUDIO_TRACK_FIRST),
                       key=lambda c: c.timeline_start_us)
        return clips[0].media_id if clips else (timeline.multicam or {}).get("main_audio")

    def _multicam_best_audio(self) -> str | None:
        from cuvio.services import multicam_edit

        sounds = multicam_edit.sound_sources(self.controller.project.timeline)
        if not sounds:
            return None
        return max(sounds, key=lambda s: (not s.get("video", True),
                                          float(s.get("audio_score", 0.0)),
                                          int(s.get("duration_us", 0))))["media_id"]

    def _multicam_main_audio(self, media_id: str) -> None:
        if media_id and media_id != self._multicam_current_audio():
            self.controller.multicam_set_main_audio(media_id)

    def _run_multicam_auto(self, rhythm: str, mode: str, variant: int = 0,
                           main: int = -1) -> None:
        """Analyse (une fois, dans un fil) puis montage, une étape d'annulation."""

        from PySide6.QtCore import QThread, Signal
        from PySide6.QtWidgets import QProgressDialog

        from cuvio.services import multicam_auto

        inputs = multicam_auto.auto_inputs(self.controller.project)
        if inputs is None:
            self.statusBar().showMessage("Ouvre une séquence multicam d'abord.", 6000)
            return
        request = (rhythm, mode, int(variant), inputs["key"], int(main))
        trim_dialog = getattr(self, "multicam_auto_dialog", None)
        trim = bool(trim_dialog.trim.isChecked()) if trim_dialog is not None else True
        decode = getattr(self, "_multicam_auto_decode", None)
        rushes = getattr(self, "_multicam_auto_rushes", None)
        hooks = dict(getattr(self, "_multicam_auto_hooks", None) or {})   # tests
        cached = multicam_auto.cached_analysis(inputs["key"]) if decode is None else None
        if cached is not None and cached.end_s <= 600:
            self._apply_multicam_auto(cached, request, inputs, None, trim)
            return
        if getattr(self, "_multicam_auto_worker", None) is not None:
            return
        auto_dialog = getattr(self, "multicam_auto_dialog", None)
        if auto_dialog is not None:
            auto_dialog.set_busy(True)
        progress = QProgressDialog("J'analyse les caméras…", "Annuler", 0, 100, self)
        progress.setWindowTitle("Montage multicam automatique")
        progress.setMinimumDuration(0)
        progress.setAutoClose(False)
        progress.setAutoReset(False)
        ffmpeg = self._ffmpeg_path()

        class _Worker(QThread):
            progressed = Signal(int, str)
            done = Signal(object, object, str)

            def __init__(self, parent) -> None:
                super().__init__(parent)
                self.stop = False

            def run(self) -> None:
                try:
                    result = multicam_auto.run_analysis(
                        inputs, ffmpeg=ffmpeg, progress=lambda p, t: self.progressed.emit(p, t),
                        cancel=lambda: self.stop, decode=decode, rush_analyzer=rushes,
                        **hooks)
                    planned = None
                    if not self.stop:
                        # V0.19.3 : le montage aussi dans le fil (une heure à 8 caméras :
                        # quelques secondes de calcul)
                        self.progressed.emit(99, "Je monte…")
                        planned = multicam_auto.plan(
                            result, rhythm=rhythm, mode=mode, preferred=inputs["preferred"],
                            variant=int(variant), main=main if main >= 0 else None,
                            trim=trim)
                    self.done.emit(result, planned, "annulé" if self.stop else "")
                except Exception as exc:  # noqa: BLE001
                    self.done.emit(None, None, str(exc))

        worker = _Worker(self)
        self._multicam_auto_worker = worker
        progress.canceled.connect(lambda: setattr(worker, "stop", True))

        def progressed(value: int, text: str) -> None:
            progress.setValue(value)
            if text:
                progress.setLabelText(text)

        def finished(result, planned, error: str) -> None:
            progress.close()
            self._multicam_auto_worker = None
            if auto_dialog is not None:
                auto_dialog.set_busy(False)
            if error or result is None:
                text = ("Montage automatique annulé." if error == "annulé"
                        else f"Montage automatique impossible : {error}")
                self.statusBar().showMessage(text, 8000)
                if auto_dialog is not None:
                    auto_dialog.status.setText(text)
                return
            self._apply_multicam_auto(result, request, inputs, planned, trim)

        worker.progressed.connect(progressed)
        worker.done.connect(finished)
        worker.start()

    def _apply_multicam_auto(self, analysis, request, inputs, planned=None,
                             trim: bool = True) -> None:
        from cuvio.services import multicam_auto

        rhythm, mode, variant, key, main = request
        current = multicam_auto.auto_inputs(self.controller.project)
        if current is None or current["key"] != key:
            self.statusBar().showMessage(
                "La séquence a changé pendant l'analyse : relance le montage automatique.", 8000)
            return
        result = planned or multicam_auto.plan(analysis, rhythm=rhythm, mode=mode,
                                               preferred=inputs["preferred"], variant=variant,
                                               main=main if main >= 0 else None, trim=trim)
        message = "Montage automatique : " + result.summary() + "." + (
            " " + " ".join(result.notes) if result.notes else "")
        if result.window:
            cut_start = result.window[0]
            cut_end = analysis.end_s - result.window[1]
            parts = []
            if cut_start >= 1.0:
                parts.append(f"{cut_start:.0f} s sans son au début")
            if cut_end >= 1.0:
                parts.append(f"{cut_end:.0f} s sans son à la fin")
            if parts:
                message += " Retiré : " + " et ".join(parts) + "."
        placed = self.controller.multicam_apply_plan(result.segments, message=message,
                                                     window=result.window)
        from cuvio.services.diagnostic_service import diagnostic_log

        diagnostic_log("multicam_auto", rhythm=result.rhythm, mode=result.mode,
                       requested_mode=mode, variant=variant, plans=placed,
                       bpm=analysis.bpm, pause_ratio=round(analysis.pause_ratio, 3),
                       usage=result.usage(analysis.angles), notes=result.notes,
                       main=main, roles=result.roles, voices=analysis.voice_count,
                       laughs=[list(x) for x in analysis.laughs[:40]],
                       looks={analysis.angles[i].get("name", str(i)): {
                           "motion": round(analysis.motion.get(i, 0.0), 4),
                           "faces": round(analysis.faces.get(i, 0.0), 3)}
                           for i in range(len(analysis.angles))})
        dialog = getattr(self, "multicam_auto_dialog", None)
        if dialog is not None and placed:
            dialog.status.setText(message + " Tu peux retoucher avec les touches 1 à 9.")

    def _show_angles_view(self) -> None:
        from cuvio.ui.multicam_dialog import AnglesView

        view = getattr(self, "angles_view", None)
        if view is None:
            view = AnglesView(self.controller, self, ffmpeg=self._ffmpeg_path())
            view.angleChosen.connect(self._multicam_key)
            self.playback.timelinePositionChanged.connect(lambda *_a: view.schedule())
            self.controller.timelineChanged.connect(lambda *_a: view.schedule())
            self.controller.projectChanged.connect(lambda *_a: view.rebuild()
                                                   if view.isVisible() else None)
            self.angles_view = view
        else:
            view.rebuild()
        view.show()
        view.raise_()

    def _multicam_key(self, index: int) -> None:
        """Touche 1-9 (ou clic dans la vue des angles) : en lecture, le changement
        est noté puis appliqué à l'arrêt (comme Premiere) ; à l'arrêt, tout de suite."""

        if self._multicam_angle_reason(index):
            return
        position = int(self.playback.timeline_position_us)
        if getattr(self.playback, "is_playing", False):
            pending = getattr(self, "_multicam_pending", None)
            if pending is None:
                pending = self._multicam_pending = []
            pending.append((position, index))
            self.statusBar().showMessage(
                f"Angle {index + 1} à {position / 1e6:.2f} s (appliqué à l'arrêt).", 3000)
            return
        self.controller.multicam_cut(position, index)

    def _multicam_flush(self, playing: bool) -> None:
        pending = getattr(self, "_multicam_pending", None)
        if playing or not pending:
            return
        self._multicam_pending = []
        self.controller.multicam_apply_cuts(pending)

    def _multicam_set_selected(self, index: int) -> None:
        ids = [c.id for c in self._selected_clips() if c.multicam_angle >= 0]
        if ids:
            self.controller.multicam_switch(ids, index)

    def _show_online_sounds(self) -> None:
        """V0.18.13 : onglet Sons, mode « 🌐 En ligne »."""

        self._show_sound_library()
        self.sound_widget.set_online(True)

    def _add_library_sounds(self, ids: list, position_us=None, track=None) -> None:
        """Sons choisis dans l'onglet Sons → timeline (sans rien décaler)."""

        library = self.sound_widget.library
        paths: list[str] = []
        missing: list[str] = []
        for entry_id in ids:
            entry = library.entry(str(entry_id))
            if entry is None:
                continue
            try:
                paths.append(str(library.stable_path(entry)))
            except OSError:
                missing.append(entry.title)
        if missing:
            self.statusBar().showMessage(
                "Fichier introuvable : " + ", ".join(missing), 6000)
        if not paths:
            return
        # V0.17.3 : effet choisi dans l'onglet Sons, posé avec un son seul.
        effect = self.sound_widget.current_effect()
        entry = library.entry(str(ids[0])) if len(ids) == 1 else None
        if effect and len(paths) == 1 and entry is not None and entry.kind == "audio":
            self.controller.add_library_sound_with_effect(
                paths[0], effect, None if position_us is None else int(position_us))
            return
        self.controller.add_library_files(
            paths, None if position_us is None else int(position_us),
            None if track is None else int(track))

    def _add_library_sound_with_effect(self, entry_id: str, effect: str) -> None:
        library = self.sound_widget.library
        entry = library.entry(str(entry_id))
        if entry is None:
            return
        try:
            path = str(library.stable_path(entry))
        except OSError:
            self.statusBar().showMessage(f"Fichier introuvable : {entry.title}", 6000)
            return
        self.controller.add_library_sound_with_effect(path, effect)

    def _copy_media_to_sound_library(self) -> None:
        paths = []
        for media_id in self.media_widget.selected_media_ids:
            media = self.controller.project.media.get(media_id)
            if media is not None and media.is_online:
                paths.append(media.source_path)
        if not paths:
            self.statusBar().showMessage("Aucun média en ligne à copier.", 4000)
            return
        if self.sound_widget.add_files(paths):
            self._show_sound_library()

    def _toggle_transition_sound(self) -> None:
        from cuvio.ui.transition_library_widget import SOUND_SETTINGS

        enabled = not bool(self.controller.auto_transition_sound)
        SOUND_SETTINGS.set_enabled(enabled)        # cases des panneaux + contrôleur
        self.statusBar().showMessage(
            "Son automatique des transitions : activé (whoosh, flash, glitch posés sur la "
            "coupe)." if enabled else "Son automatique des transitions : désactivé.", 6000)

    def _transition_sound_changed(self, enabled: bool) -> None:
        self.controller.auto_transition_sound = bool(enabled)

    def _toggle_auto_blur(self) -> None:
        enabled = not bool(self.controller.auto_background_blur)
        self.controller.auto_background_blur = enabled
        QSettings().setValue("montage/fond_flou_auto", enabled)
        self.statusBar().showMessage(
            "Fond flou automatique : activé (un rush d’un autre format arrive au milieu, sur "
            "fond flou)." if enabled else "Fond flou automatique : désactivé.", 6000)

    def _need_two_video_clips(self) -> str | None:
        media = self.controller.project.media
        count = sum(1 for clip in self._selected_clips()
                    if clip.media_id in media and media[clip.media_id].has_video)
        return None if count >= 2 else "Sélectionne au moins deux plans vidéo (Ctrl+clic)."

    def _harmonize_selected_colors(self) -> None:
        """Référence : le plan sélectionné sous la tête de lecture, sinon le premier."""

        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication

        clips = self._selected_clips()
        head = int(self.controller.playback.timeline_position_us)
        under = next((c for c in clips if c.timeline_start_us <= head < c.timeline_end_us), None)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self.controller.harmonize_colors(
                [c.id for c in clips], under.id if under is not None else None,
                progress=lambda done, total: (
                    self.statusBar().showMessage(f"Couleurs : plan {done + 1} / {total}…"),
                    QApplication.processEvents()))
        finally:
            QApplication.restoreOverrideCursor()

    def _create_text_moments(self) -> None:
        from PySide6.QtWidgets import QInputDialog

        query, ok = QInputDialog.getText(
            self, "Meilleurs moments d’après la parole",
            "Mots à chercher dans les sous-titres\n"
            "(plusieurs recherches séparées par des virgules) :")
        if ok and query.strip():
            self.controller.create_sequence_from_text(query)

    def _open_music_edit(self) -> None:
        """V0.15.0 : Fichier › Nouveau montage sur la musique."""

        from cuvio.ui.music_edit_dialog import MusicEditDialog

        self._cancel_clip_jobs()
        dialog = MusicEditDialog(self.controller, self)
        self.music_edit_dialog = dialog
        self._run_music_edit_dialog(dialog)
        self._refresh_sequence_tabs()

    def _run_music_edit_dialog(self, dialog) -> None:
        dialog.exec()
        if getattr(dialog, "created_sequence", None) and dialog.lyrics_box.isChecked():
            self._start_lyrics(None)

    # -- V0.14.6 : « Style de texte » au clic droit -------------------------------------

    def _add_title_style_menu(self, menu, title_id: str | None) -> None:
        """Ajoute en tête de ``menu`` un sous-menu des styles de titre."""

        if not title_id or self.controller.project.timeline.title_clip_index(title_id) < 0:
            return
        from PySide6.QtWidgets import QMenu

        store = self.text_widget.preset_library.store
        styles = QMenu("Style de texte", menu)
        styles.setToolTipsVisible(True)

        def add_preset(target, preset) -> None:
            if preset is None:
                return
            action = target.addAction(preset.name)
            action.setToolTip(preset.description or preset.category)
            action.triggered.connect(
                lambda _checked=False, p=preset: self._apply_title_style(title_id, p))

        recents = [store.get(i) for i in store.recents][:5]
        recents = [p for p in recents if p is not None]
        if recents:
            styles.addSection("Récents")
            for preset in recents:
                add_preset(styles, preset)
        favorites = [p for p in store.presets if p.id in store.favorites]
        if favorites:
            styles.addSection("Favoris")
            for preset in favorites:
                add_preset(styles, preset)
        styles.addSeparator()
        categories: dict[str, list] = {}
        for preset in store.presets:
            category = "Mes styles" if not preset.builtin else (preset.category or "Autres")
            categories.setdefault(category, []).append(preset)
        for category, presets in categories.items():
            sub = styles.addMenu(category)
            for preset in presets:
                add_preset(sub, preset)
        first = menu.actions()[0] if menu.actions() else None
        if first is not None:
            menu.insertMenu(first, styles)
            menu.insertSeparator(first)
        else:
            menu.addMenu(styles)
        self.title_style_menu = styles

    def _apply_title_style(self, title_id: str, preset) -> None:
        if self.timeline_panel.selected_title_id != title_id:
            self.timeline_panel.view.select_title(title_id)
        if self.text_widget.title_id != title_id:
            self.text_widget.set_title(self.controller.project, title_id)
        try:
            self.text_widget.preset_library.store.mark_recent(preset.id)
        except OSError:
            pass
        self.text_widget._apply_preset(preset.normalized_style())
        self.text_widget.flush_pending()
        self.statusBar().showMessage(f"Style « {preset.name} » appliqué.", 4000)

    def _save_project(self) -> bool:
        self.inspector_widget.flush_title_edit()
        if self.controller.project_path is None:
            return self._save_project_as()
        return self.controller.save_project() is not None

    def _save_project_as(self) -> bool:
        self.inspector_widget.flush_title_edit()
        suggested = f"{self.controller.project.name}.cuvio.json"
        filename, _ = QFileDialog.getSaveFileName(
            self,
            "Enregistrer le projet",
            suggested,
            "Projet Cuvio (*.cuvio.json)",
        )
        if not filename:
            return False
        return self.controller.save_project(filename) is not None

    def _import_media(self) -> None:
        if self._import_job is not None:
            self._import_dialog.show()
            self._import_dialog.raise_()
            return
        filenames, _ = QFileDialog.getOpenFileNames(
            self,
            "Importer des médias",
            "",
            IMPORT_FILTER,
        )
        if filenames:
            self._start_media_import(filenames)

    def _start_media_import(self, paths: list[str]) -> None:
        from PySide6.QtCore import QThreadPool
        from PySide6.QtWidgets import QProgressDialog
        from cuvio.controllers.import_job import ImportJob

        job = ImportJob(self.controller.project, paths)
        self._import_job = job
        self._import_tab = self.sidebar_tabs.currentWidget()
        dialog = QProgressDialog("Lecture des médias…", "Annuler", 0, len(paths), self)
        self._import_dialog = dialog
        dialog.setWindowTitle("Import dans Cuvio")
        dialog.setMinimumDuration(350)
        dialog.setAutoClose(False)
        dialog.setAutoReset(False)
        dialog.setValue(0)
        dialog.canceled.connect(job.cancelled.set)
        job.signals.progress.connect(dialog.setValue, Qt.ConnectionType.QueuedConnection)
        job.signals.completed.connect(self._finish_media_import, Qt.ConnectionType.QueuedConnection)
        QThreadPool.globalInstance().start(job)

    def _finish_media_import(self, job, assets, duplicates, errors) -> None:
        if job is not self._import_job:
            return
        self._import_job = None
        self._import_dialog.hide()
        self._import_dialog.deleteLater()
        if job.cancelled.is_set() or self.controller.project is not job.destination:
            self.statusBar().showMessage("Import annulé. Aucun média ajouté.", 4000)
            return
        self.controller.commit_import(assets, duplicates, errors)
        if assets and self.sidebar_tabs.currentWidget() is self._import_tab:
            self._go_sidebar_tab(self.media_widget)

    def _import_transition_package(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(
            self,
            "Installer une transition Cuvio",
            "",
            "Transition Cuvio (*.cuttransition)",
        )
        if not filename:
            return
        try:
            installed = TRANSITION_PACKAGES.install(Path(filename))
        except (OSError, TransitionPackageError) as exc:
            QMessageBox.critical(
                self, "Transition incompatible",
                f"Cuvio n’a pas installé ce paquet :\n\n{exc}",
            )
            return
        button = self.inspector_widget.transition_preset_buttons.get("package")
        if button is not None:
            button.kind = installed.id
        self.statusBar().showMessage(
            f"Transition installée : {installed.label}. Double-cliquez sur Créatif V2 pour la configurer.",
            10_000,
        )

    def _choose_lut_file(self, title: str) -> str:
        filename, _ = QFileDialog.getOpenFileName(
            self,
            title,
            "",
            "LUT 3D (*.cube);;Tous les fichiers (*.*)",
        )
        return filename

    def _open_lut_gallery(self, clip_id: str) -> None:
        index = self.controller.project.timeline.clip_index(str(clip_id))
        if index < 0:
            return
        clip = self.controller.project.timeline.clips[index]
        media = self.controller.project.media.get(clip.media_id)
        if media is None or not media.has_video:
            return
        luts = self.controller.available_luts()
        if not luts:
            QMessageBox.information(
                self,
                "Galerie LUT",
                "Importez d’abord au moins une LUT .cube.",
            )
            return
        dialog = LutBrowserDialog(
            media,
            clip,
            luts,
            self.playback.timeline_position_us,
            clip.lut_path,
            self,
        )
        dialog.lutSelected.connect(
            lambda path, target=clip.id: self.controller.select_clip_lut(target, path)
        )
        dialog.exec()

    def _import_lut(self, clip_id: str) -> None:
        filename = self._choose_lut_file("Importer une LUT .cube")
        if filename:
            self.controller.import_clip_lut(clip_id, filename)

    def _relink_lut(self, clip_id: str) -> None:
        filename = self._choose_lut_file("Relocaliser la LUT manquante")
        if filename:
            self.controller.relink_clip_lut(clip_id, filename)

    def _export_project(self) -> None:
        self.inspector_widget.flush_title_edit()
        if not self.controller.project.timeline.clips:
            self._show_error("Ajoutez au moins un clip à la timeline avant d’exporter.")
            return
        # V0.6.0: the file is chosen in the export window (its extension
        # follows the chosen format).
        project = self.controller.project
        selected = [
            clip for clip in project.timeline.clips
            if clip.id in set(self.timeline_panel.selected_clip_ids)
        ]
        selection_range = None
        if selected:
            selection_range = (
                min(clip.timeline_start_us for clip in selected),
                max(clip.timeline_end_us for clip in selected),
            )
        dialog = ExportDialog(
            self.controller.export_engine,
            project,
            None,
            self,
            selection_range=selection_range,
            work_area=project.timeline.work_area,
            queue=self.export_queue,
        )
        if dialog.exec() == dialog.DialogCode.Accepted:
            self._show_export_queue()

    # ------------------------------------------------------------ V0.6.1
    def _setup_export_queue(self) -> None:
        from cuvio.engines.export_engine import ExportEngine
        from cuvio.services.export_queue import ExportQueue

        tools = self.controller.export_engine.tools
        def background_engine() -> ExportEngine:
            engine = ExportEngine(tools)
            # V0.16.2 : l'export a toute la machine (priorité normale, montage
            # en pause) ; avant : priorité basse, en concurrence avec la lecture.
            engine.low_priority = False
            # V0.12.6 : morceaux calculés en parallèle (processeurs ≥ 6 fils).
            engine.parallel_segments = True
            return engine

        self.export_queue = ExportQueue(background_engine, self)
        self.export_queue_window: ExportQueueWindow | None = None
        self.export_queue.jobChanged.connect(self._export_queue_progress)
        self.export_queue.jobFinished.connect(self._export_job_finished)
        self.export_queue.queueIdle.connect(self._export_queue_idle)
        self.export_queue.jobAdded.connect(lambda _id: self._sync_export_exclusive())
        self.export_queue.jobChanged.connect(lambda _id: self._sync_export_exclusive())
        self.export_queue.jobFinished.connect(lambda _id: self._sync_export_exclusive())
        self.export_queue.queueIdle.connect(lambda _ids: self._sync_export_exclusive())
        self._export_exclusive = False

    def _sync_export_exclusive(self) -> None:
        """Export en cours : lecture, proxys et rendu d'aperçu en pause, montage
        bloqué par la fenêtre des exports ; tout reprend à la fin."""

        busy = bool(self.export_queue.busy)
        if busy == self._export_exclusive:
            return
        self._export_exclusive = busy
        setter = getattr(self.controller.playback, "set_export_busy", None)
        if callable(setter):
            setter(busy)
        if self.export_queue_window is None:
            self.export_queue_window = ExportQueueWindow(self.export_queue, self)
        self.export_queue_window.set_exclusive(busy)

    def _show_export_queue(self) -> None:
        if self.export_queue_window is None:
            self.export_queue_window = ExportQueueWindow(self.export_queue, self)
        self.export_queue_window.show()
        self.export_queue_window.raise_()
        self.export_queue_window.activateWindow()

    def _export_queue_progress(self, _job_id: str = "") -> None:
        running = self.export_queue.running
        if running is None:
            return
        done, total, percent = self.export_queue.overall_progress()
        prefix = f"Export {done + 1}/{total}" if total > 1 else "Export"
        text = f"{prefix} : {running.label} — {percent} %"
        if running.remaining_s is not None:
            from cuvio.services.export_queue import remaining_text

            text += f" — encore {remaining_text(running.remaining_s)}"
        self.statusBar().showMessage(text, 4000)

    def _export_job_finished(self, job_id: str) -> None:
        from cuvio.services.export_queue import FAILED

        job = self.export_queue.job(job_id)
        if job is not None and job.status == FAILED:
            diagnostic_log("user_visible_error", level="ERROR", message=job.error[-800:])
            self._show_export_queue()

    def _export_queue_idle(self, job_ids: list) -> None:
        from cuvio.services.export_queue import DONE, FAILED

        jobs = [job for job_id in job_ids if (job := self.export_queue.job(job_id))]
        done = [job for job in jobs if job.status == DONE]
        failed = [job for job in jobs if job.status == FAILED]
        if not jobs:
            return
        QApplication.alert(self)
        if failed:
            self.statusBar().showMessage(f"{len(failed)} export(s) en échec.", 8000)
            return
        if not done:
            self.statusBar().showMessage("Export annulé.", 5000)
            return
        names = "\n".join(str(job.output) for job in done)
        box = QMessageBox(self)
        box.setWindowTitle("Export terminé")
        box.setIcon(QMessageBox.Icon.Information)
        box.setText(
            ("Le fichier a été exporté avec succès :" if len(done) == 1
             else f"{len(done)} fichiers ont été exportés avec succès :") + f"\n\n{names}"
        )
        open_button = box.addButton("Ouvrir le dossier", QMessageBox.ButtonRole.ActionRole)
        box.addButton(QMessageBox.StandardButton.Ok)
        box.setModal(False)
        box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        box.buttonClicked.connect(
            lambda button: open_folder(done[0].output) if button is open_button else None
        )
        box.show()

    def _export_frame(self) -> None:
        from cuvio.engines.export_presets import frame_export_settings
        from cuvio.services.export_queue import ExportJob
        from cuvio.ui.export_dialog import short_time

        self.inspector_widget.flush_title_edit()
        project = self.controller.project
        if not project.timeline.clips:
            self._show_error("Ajoutez au moins un clip à la timeline avant d’exporter.")
            return
        position = int(self.playback.timeline_position_us)
        settings_store = QSettings()
        folder = str(settings_store.value("export/last_dir", "") or "")
        base = Path(folder) if folder and Path(folder).is_dir() else Path.home() / "Pictures"
        if not base.is_dir():
            base = Path.home()
        stamp = short_time(position).split(".")[0].replace(":", "-")
        suggested = base / f"{project.name or 'Image'} {stamp}.png"
        filename, chosen = QFileDialog.getSaveFileName(
            self, "Exporter l’image affichée", str(suggested),
            "Image PNG (*.png);;Image JPEG (*.jpg)",
        )
        if not filename:
            return
        container = "jpg" if filename.lower().endswith((".jpg", ".jpeg")) or "JPEG" in chosen else "png"
        output = Path(filename)
        if output.suffix.lower() not in (".png", ".jpg", ".jpeg"):
            output = output.with_suffix(f".{container}")
        settings_store.setValue("export/last_dir", str(output.parent))
        self.export_queue.add(ExportJob(
            label=f"Image à {short_time(position)}", output=output,
            settings=frame_export_settings(project, position, container), project=project,
        ))
        self.statusBar().showMessage("Image en cours d’export…", 4000)

    def _copy_selected(self) -> None:
        self.controller.copy_clips(self.timeline_panel.selected_clip_ids)
        self.commands.request_refresh()

    def _undo_project(self) -> None:
        self.inspector_widget.flush_title_edit()
        self.controller.undo()

    def _redo_project(self) -> None:
        self.inspector_widget.flush_title_edit()
        self.controller.redo()

    def _add_text_behind_subject(self, clip_id: str) -> None:
        """V0.12.4 : IA › Détourage › « Ajouter un texte derrière le sujet »."""

        clip = self.controller._clip(clip_id)  # noqa: SLF001
        if clip is None:
            return
        position = self.playback.timeline_position_us
        if not clip.timeline_start_us <= position < clip.timeline_end_us - 200_000:
            position = clip.timeline_start_us
        duration = max(500_000, min(3_000_000, clip.timeline_end_us - position))
        title_id = self.controller.add_title_at(
            "TEXTE", position, duration_us=duration,
            style_values={"font_size_px": 180, "font_weight": 800})
        if not title_id:
            return
        self.controller.update_title(title_id, {"behind_subject": True})
        self.timeline_panel.view.select_title(title_id)

    def _title_behind_subject(self, title_id: str, behind: bool) -> None:
        """V0.12.4 : clic droit sur un titre › Passer derrière le sujet détouré."""

        self.inspector_widget.flush_title_edit()
        self.controller.update_title(title_id, {"behind_subject": bool(behind)})
        if not behind:
            return
        from cuvio.engines.subject_layer import subject_sources

        title = next((t for t in self.controller.project.timeline.title_clips
                      if t.id == title_id), None)
        if title is not None and not subject_sources(self.controller.project, [title]):
            self.statusBar().showMessage(
                "Titre derrière le sujet : détoure d’abord le clip en dessous "
                "(onglet IA › Détourage, « Fond d’origine »).", 8000)

    def _delete_title(self, title_id: str) -> None:
        # Commit a pending debounced edit before deleting the object. Undoing
        # the deletion then restores the exact text the user had just typed.
        self.inspector_widget.flush_title_edit()
        self.controller.delete_title(title_id)

    def _create_freeze_frame(self) -> None:
        position = self.playback.timeline_position_us
        clip = self.controller.project.timeline.clip_at(position)
        if clip is None:
            QMessageBox.information(
                self,
                "Arrêt sur image",
                "Placez la tête de lecture à l’intérieur d’un clip vidéo.",
            )
            return
        dialog = FreezeFrameDialog(self)
        if dialog.exec() != dialog.DialogCode.Accepted:
            return
        self.playback.pause()
        freeze_id = self.controller.create_freeze_frame(
            position,
            dialog.duration_us,
            replace_following=dialog.replace_following,
        )
        if freeze_id:
            self.timeline_panel.view.select_clip_ids([freeze_id])

    def _split_selected_at_playhead(self) -> None:
        self.controller.split_at(
            self.playback.timeline_position_us,
            self.timeline_panel.selected_clip_ids or None,
        )

    def _cut_selected(self) -> None:
        self.controller.cut_clips(self.timeline_panel.selected_clip_ids)
        self.commands.request_refresh()

    def _paste_at_playhead(self) -> None:
        ids = self.controller.paste_clips(self.playback.timeline_position_us)
        if ids:
            self.timeline_panel.view.select_clip_ids(ids)

    def _paste_color_to_selection(self) -> None:
        self.controller.paste_clip_color_to_clips(
            self.timeline_panel.selected_clip_ids
        )

    def _delete_selected(self, ripple: bool = False) -> None:
        if QApplication.activeWindow() is self.subtitle_window:
            self.subtitle_window.delete_selected()
            return
        if self.timeline_panel.selected_subtitle_id:
            self._delete_subtitle(self.timeline_panel.selected_subtitle_id)
            return
        if self.timeline_panel.selected_title_id:
            self._delete_title(self.timeline_panel.selected_title_id)
            return
        selected_keyframe = self.timeline_panel.selected_keyframe
        if selected_keyframe is not None:
            self.controller.remove_transform_keyframe(*selected_keyframe)
            return
        gap = self.timeline_panel.selected_gap
        if gap is not None and not self.timeline_panel.selected_clip_ids:
            # V0.9.0.1 : Suppr sur un espace vide ramène les clips suivants.
            self.controller.close_gap(*gap)
            return
        self.controller.delete_clips(
            self.timeline_panel.selected_clip_ids, ripple=ripple
        )

    def _export_succeeded(self, output: str) -> None:
        box = QMessageBox(self)
        box.setWindowTitle("Export terminé")
        box.setIcon(QMessageBox.Icon.Information)
        box.setText(f"Le fichier a été exporté avec succès :\n\n{output}")
        open_button = box.addButton("Ouvrir le dossier", QMessageBox.ButtonRole.ActionRole)
        box.addButton(QMessageBox.StandardButton.Ok)
        box.exec()
        if box.clickedButton() is open_button:
            open_folder(Path(output))

    def _export_failed(self, message: str) -> None:
        if message == "Export annulé.":
            self.statusBar().showMessage(message, 5000)
            return
        self._show_error(message)

    def _on_project_changed(self, project: Project) -> None:
        self._timeline_fallback.stop()
        self.timeline_panel.set_project(project)
        self.inspector_widget.set_selection(
            project,
            self.timeline_panel.selected_clip_ids,
        )
        self.inspector_widget.set_transition_selection(
            project, self.timeline_panel.view.selected_transition_id
        )
        self.inspector_widget.set_title_selection(
            project, self.timeline_panel.selected_title_id
        )
        self.inspector_widget.set_subtitle_selection(
            project, self.timeline_panel.selected_subtitle_id
        )
        self.ai_panel.set_selection(
            project,
            self.timeline_panel.selected_clip_ids,
        )
        selected = self.timeline_panel.selected_clip_ids
        self.monitor.set_context(
            project,
            selected[0] if len(selected) == 1 else None,
            self.timeline_panel.selected_title_id,
            self.timeline_panel.selected_subtitle_id,
        )
        self.subtitle_window.set_project(project)
        if self.text_edit_window.isVisible():
            self.text_edit_window.set_project(project)
        self.commands.request_refresh()
        self._update_title()

    def _open_subtitle_window(self) -> None:
        # Prepare Whisper while the user looks at the window (~1 min saved).
        self.transcription_controller.preload(self.subtitle_window.transcription_profile())
        self.subtitle_window.set_project(self.controller.project)
        self.subtitle_window.set_position(self.playback.timeline_position_us)
        self.subtitle_window.show()
        self.subtitle_window.raise_()
        self.subtitle_window.activateWindow()

    def _open_text_edit_window(self) -> None:
        self.text_edit_window.set_project(self.controller.project)
        self.text_edit_window.show()
        self.text_edit_window.raise_()
        self.text_edit_window.activateWindow()

    def _open_subtitle_editor_for(self, cue_id: str) -> None:
        self._open_subtitle_window()
        self.subtitle_window.select_cue(str(cue_id))

    def _set_track_state(self, track: int, field: str, value: bool) -> None:
        if int(track) == SUBTITLE_TRACK_ID:
            self.controller.set_subtitle_track_settings({str(field): bool(value)})
            return
        self.controller.set_track_state(int(track), str(field), bool(value))

    def _set_subtitle_shortcut_isolation(self, isolated: bool) -> None:
        # V0.14.0 : le registre grise les commandes d'édition de la timeline tant
        # que la fenêtre Sous-titres a le clavier.
        self.commands.set_isolated(bool(isolated))

    def _start_transcription(self, choice) -> None:
        self._lyrics_pending = False
        self._transcription_timeline_signature = timeline_audio_signature(
            self.controller.project
        )
        if not isinstance(choice, tuple):
            choice = (choice, "fast")
        language, profile = choice[0], choice[1]
        keep_fillers = bool(choice[2]) if len(choice) > 2 else False
        self._detect_speakers_after_transcription = bool(choice[3]) if len(choice) > 3 else False
        vocabulary = str(choice[4]) if len(choice) > 4 else ""
        self.transcription_controller.start(
            self.controller.project,
            language=str(language) if language else None,
            profile=str(profile),
            keep_fillers=keep_fillers,
            vocabulary=vocabulary,
        )

    def _start_translation(self, targets, mode: str) -> None:
        project = self.controller.project
        source = project.subtitle_language or "fr"
        self.translation_controller.start(
            list(project.subtitles), source, [str(code) for code in targets],
            mode=str(mode), max_lines=project.subtitle_track.max_lines,
        )

    def _translation_done(self, target: str, cues, source: str) -> None:
        from cuvio.core.subtitle_languages import language_name

        self.controller.add_translated_subtitles(str(target), list(cues), str(source))
        self.subtitle_window.set_translation_progress(
            100, f"Sous-titres traduits en {language_name(target).lower()} : "
                 "vérifiez-les avant l’export.")

    def _translation_failed(self, message: str) -> None:
        self.subtitle_window.set_translation_finished("La traduction a échoué.")
        self._show_error(str(message))

    def _transcription_completed(self, cues) -> None:
        cue_list = list(cues)
        lyrics = bool(getattr(self, "_lyrics_pending", False)) or bool(
            getattr(self.transcription_controller, "auto_lyrics", False))
        self._lyrics_pending = False
        self.controller.set_subtitles(
            cue_list,
            history_label="Paroles de la musique" if lyrics else "Transcription du montage",
            source_timeline_signature=self._transcription_timeline_signature,
            language=self.transcription_controller.last_language or None,
        )
        self.subtitle_window.set_transcription_completed(cue_list)
        if lyrics:
            # Les paroles se lisent dans la vidéo : texte incrusté, une ligne.
            self.controller.set_subtitle_track_settings(
                {"burn_in": True, "visible": True, "max_lines": 1},
                history_label="Paroles : texte incrusté")
            origin = getattr(self.transcription_controller, "lyrics_source", "") or "écoute"
            self.statusBar().showMessage(
                f"{len(cue_list)} ligne(s) de paroles posées sur les temps — source : {origin}. "
                "Corrige les mots dans Sous-titres si besoin.", 12000)
        if self._detect_speakers_after_transcription and cue_list:
            self._detect_speakers_after_transcription = False
            self.subtitle_window.open_speakers_dialog()
            self._start_speaker_detection(None)

    # -- V0.13.3 : qui parle ? --------------------------------------------

    def _start_speaker_detection(self, count) -> None:
        possible, reason = self.controller.can_detect_speakers()
        if not possible:
            self.subtitle_window.speakers_dialog.set_finished(reason)
            return
        self.speaker_controller.start(
            self.controller.project, int(count) if count else None,
            tools=self.controller.export_engine.tools)

    def _speakers_detected(self, result) -> None:
        if self.controller.apply_speaker_detection(dict(result)):
            count = len(self.controller.project.speakers)
            self.subtitle_window.speakers_dialog.set_finished(
                f"{count} personne reconnue." if count == 1 else
                f"{count} personnes reconnues : donnez-leur un nom.")

    # -- son de la voix (V0.13.5) ------------------------------------------
    def _start_voice_task(self, task: str, clip_ids, settings=None) -> None:
        self._voice_duck_options = getattr(self, "_voice_duck_options", None)
        self.voice_controller.start(self.controller.project, task, list(clip_ids or []),
                                    settings=settings)

    def _compare_voice(self, original: bool) -> None:
        """V0.13.6 : écouter la voix d'origine (lecteur seulement)."""

        from cuvio.core.audio_enhancement import PREVIEW_VOICE_BYPASS

        PREVIEW_VOICE_BYPASS.clear()
        if original:
            PREVIEW_VOICE_BYPASS.add("*")
        diagnostic_log("clean_voice_compare", original=bool(original))
        self.controller.playback.refresh_timeline()

    def _apply_clean_voice(self, clip_ids, settings) -> None:
        count = self.controller.apply_clean_voice(list(clip_ids or []), dict(settings))
        if count:
            self.ai_panel.voice_panel.set_status(
                f"Voix propre appliquée à {count} clip(s). Ctrl+Z pour revenir.")

    def _remove_clean_voice(self, clip_ids) -> None:
        count = self.controller.remove_clean_voice(list(clip_ids or []))
        self.ai_panel.voice_panel.set_status(
            f"Voix propre retirée de {count} clip(s)." if count else "Aucune voix propre à retirer.")

    def _start_ducking(self, clip_ids, depth_db: float, fade_us: int) -> None:
        self._voice_duck_options = (list(clip_ids or []), float(depth_db), int(fade_us))
        self.voice_controller.start(self.controller.project, "speech", list(clip_ids or []))

    def _remove_ducking(self, clip_ids) -> None:
        count = self.controller.remove_music_ducking(list(clip_ids or []) or None)
        self.ai_panel.voice_panel.set_status(
            "Musique remise à son volume." if count else "Aucune musique baissée à retirer.")

    def _voice_task_done(self, task: str, result) -> None:
        panel = self.ai_panel.voice_panel
        if task == "analyze":
            panel.suggest(result)
        elif task == "speech":
            clip_ids, depth, fade = getattr(self, "_voice_duck_options", None) or ([], -15.0, 800_000)
            ranges = result.get("ranges", [])
            if not ranges:
                panel.set_status("Aucun passage parlé trouvé.")
                return
            # Les clips choisis sont des musiques ? on les baisse ; sinon toutes.
            backgrounds = self.controller.audio_target_clips(clip_ids, voices=False)
            count = self.controller.apply_music_ducking(
                ranges, depth_db=depth, fade_us=fade,
                clip_ids=[c.id for c in backgrounds] if clip_ids and backgrounds else None)
            seconds = sum(end - start for start, end in ranges) / 1e6
            if count:
                panel.set_status(
                    f"Musique baissée de {abs(depth):.0f} dB sous {len(ranges)} passage(s) "
                    f"parlé(s) ({seconds:.0f} s, d’après les {result.get('source')}). "
                    "Les images-clés de volume sont sur la timeline. Ctrl+Z pour revenir.")
        elif task == "loudness":
            count = self.controller.apply_loudness(dict(result))
            values = [v["lufs"] if isinstance(v, dict) else v
                      for v in result.values() if v is not None]
            panel.set_status(
                f"Volume égalisé sur {count} clip(s) (mesuré de {min(values):.0f} à "
                f"{max(values):.0f} LUFS)." if count and values else "Aucun son à mesurer.")

    def _speaker_detection_failed(self, message: str) -> None:
        self.subtitle_window.speakers_dialog.set_finished("La reconnaissance a échoué.")
        if "annulée" not in str(message):
            self._show_error(str(message))

    def _write_diagnostic_report(self) -> None:
        try:
            path = diagnostic_bundle(
                self.controller.project,
                self.controller.project_path,
            )
        except OSError as exc:
            diagnostic_log(
                "manual_diagnostic_error",
                level="ERROR",
                error=repr(exc),
            )
            self._show_error(f"Impossible de créer le diagnostic : {exc}")
            return
        QMessageBox.information(
            self,
            "Diagnostic actualisé",
            "Le paquet de diagnostic complet a été actualisé.\n\n"
            f"Transmettez uniquement ce fichier :\n{path.name}\n\n"
            f"Dossier :\n{path.parent}",
        )

    def _open_diagnostic_folder(self) -> None:
        path = diagnostic_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        diagnostic_project_snapshot(
            self.controller.project,
            "diagnostic_folder_opened",
        )
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))

    def _selection_changed(self, clip_ids: list[str]) -> None:
        title_selected = bool(self.timeline_panel.selected_title_id)
        subtitle_selected = bool(self.timeline_panel.selected_subtitle_id)
        has_selection = bool(clip_ids)
        self.commands.request_refresh()
        if (title_selected or subtitle_selected) and not clip_ids:
            self.ai_panel.set_selection(self.controller.project, [])
            return
        single_clip = len(clip_ids) == 1
        changed_clip = single_clip and self.inspector_widget.clip_id != clip_ids[0]
        self.inspector_widget.set_selection(self.controller.project, clip_ids)
        if clip_ids:
            self.inspector_widget.set_title_selection(self.controller.project, None)
        self.ai_panel.set_selection(self.controller.project, clip_ids)
        self._subject_refresh()
        self.monitor.set_context(
            self.controller.project,
            clip_ids[0] if len(clip_ids) == 1 else None,
            None,
            None,
        )
        self.inspector_tabs.setTabEnabled(0, single_clip)
        self.inspector_tabs.setTabEnabled(2, True)
        if has_selection:
            self.inspector_widget.set_transition_selection(self.controller.project, None)
        if changed_clip:
            self.inspector_tabs.setCurrentIndex(0)

    def _with_layer_clip(self, action) -> None:
        clip = self.inspector_widget.layer_panel._clip
        if clip is not None:
            action(clip.id)

    def _start_color_pick(self) -> None:
        clip = self.inspector_widget.layer_panel._clip
        if clip is None:
            self.statusBar().showMessage("Fond vert : sélectionne d’abord un clip vidéo.", 4000)
            return
        self.playback.pause()
        position = self.playback.timeline_position_us
        if not clip.timeline_start_us <= position < clip.timeline_end_us:
            self.playback.seek_timeline(clip.timeline_start_us + clip.duration_us // 2)
        self.monitor.set_color_pick_mode(True)
        self.statusBar().showMessage("Pipette : clique sur le fond vert, dans le lecteur.", 6000)

    def _start_mask_draw(self, shape: str, mask_id: str | None = None) -> None:
        clip = self.inspector_widget.layer_panel._clip
        if clip is None:
            self.statusBar().showMessage("Masque : sélectionne d’abord un clip vidéo.", 4000)
            return
        self.playback.pause()
        position = self.playback.timeline_position_us
        if not clip.timeline_start_us <= position < clip.timeline_end_us:
            # Le clip doit être à l'image pour qu'on y dessine.
            self.playback.seek_timeline(clip.timeline_start_us + clip.duration_us // 2)
        self._mask_target = (clip.id, mask_id)
        self.monitor.set_mask_draw_mode(shape)
        self.statusBar().showMessage(
            "Masque : dessine la forme sur le clip, dans le lecteur.", 6000
        )

    def _mask_rect_drawn(self, payload) -> None:
        target, self._mask_target = self._mask_target, None
        if target is None:
            return
        shape, area = payload
        clip_id, mask_id = target
        if mask_id:
            x, y, w, h = area
            self.controller.update_clip_mask(clip_id, mask_id, {"x": x, "y": y, "w": w, "h": h})
        else:
            self.controller.add_clip_mask(clip_id, shape, area)

    def _show_layer_tab(self) -> None:
        """V0.10.7.1 : bouton ⧉ du coin de la timeline."""

        if self._timeline_maximized:
            self._toggle_timeline_maximized()
        self.inspector_widget.show()
        self.commands.request_refresh()
        self.inspector_widget.reveal_layer_tab()
        if not self.timeline_panel.selected_clip_ids:
            self.statusBar().showMessage(
                "Calque : sélectionne un clip vidéo dans la timeline.", 4000
            )

    def _show_text_page(self) -> None:
        if self._timeline_maximized:
            self._toggle_timeline_maximized()
        self.inspector_widget.show()
        sizes = self.workspace_splitter.sizes()
        if not sizes[2]:
            sizes[2] = 348
            sizes[1] = max(200, sizes[1] - 348)
            self.workspace_splitter.setSizes(sizes)
        self.inspector_tabs.setCurrentIndex(3)
        self.commands.request_refresh()

    def _new_title_draft(self) -> None:
        self.inspector_widget.flush_title_edit()
        if self.timeline_panel.selected_title_id:
            self.timeline_panel.view.select_title(None)
        self._show_text_page()
        self.text_widget.scroll.verticalScrollBar().setValue(0)
        self.text_widget.focus_text()

    def _toggle_text_placement(self) -> None:
        if self.text_widget.tool_button.isChecked():
            self._activate_text_tool()
        else:
            self.monitor.set_text_tool_active(False)

    def _leave_text_page(self, index: int) -> None:
        if index != 3 and self.text_widget.tool_button.isChecked():
            self.monitor.set_text_tool_active(False)

    def _activate_text_tool(self) -> None:
        self.playback.pause()
        self._new_title_draft()
        self.monitor.set_text_tool_active(True)
        self.statusBar().showMessage("Cliquez dans l’image pour placer le titre.", 5000)

    def _add_title_at_centre(self, text: str, values: dict[str, object]) -> None:
        self._create_title(text, values, 0.0, 0.0)

    def _place_title_from_monitor(self, position: dict[str, object]) -> None:
        text, values = self.text_widget.draft()
        self._create_title(
            text, values,
            float(position.get("position_x", 0.0)),
            float(position.get("position_y", 0.0)),
        )

    def _create_title(
        self, text: str, values: dict[str, object], position_x: float, position_y: float
    ) -> None:
        style = values.get("style", {})
        title_id = self.controller.add_title_at(
            text, self.playback.timeline_position_us,
            position_x=position_x, position_y=position_y,
            duration_us=int(values.get("duration_us", 5_000_000)),
            style_values=dict(style) if isinstance(style, dict) else {},
        )
        if not title_id:
            return
        self.monitor.set_text_tool_active(False)
        self.timeline_panel.view.select_title(title_id)
        self._show_text_page()
        self.inspector_widget.focus_title_text()
        self.statusBar().showMessage(
            "Titre ajouté. Modifiez-le dans l’onglet Texte à droite.", 4000
        )

    def _title_selected(self, title_id: str | None) -> None:
        self._subject_refresh()
        self.inspector_widget.set_title_selection(self.controller.project, title_id)
        self.monitor.set_title_selection(title_id)
        if title_id:
            self.inspector_widget.set_transition_selection(self.controller.project, None)
            self.monitor.set_text_tool_active(False)
            self._show_text_page()
        elif (not self.timeline_panel.selected_clip_ids
              and not self.timeline_panel.selected_subtitle_id
              and not self.timeline_panel.view.selected_transition_id):
            self.inspector_widget.name_label.set_full_text("Inspecteur")

    def _subtitle_selected(self, cue_id: str | None) -> None:
        self.inspector_widget.set_subtitle_selection(
            self.controller.project, cue_id
        )
        self.monitor.set_subtitle_selection(cue_id)
        if cue_id:
            self.inspector_widget.set_title_selection(self.controller.project, None)
            self.inspector_widget.set_transition_selection(self.controller.project, None)
            self.inspector_tabs.setTabEnabled(4, True)
            self.inspector_tabs.setCurrentIndex(4)
            self.commands.request_refresh()
            cue = next(
                (cue for cue in self.controller.project.subtitles if cue.id == str(cue_id)),
                None,
            )
            if cue is not None and not (
                cue.start_us <= self.playback.timeline_position_us < cue.end_us
            ):
                self.playback.seek_timeline(cue.start_us)
        else:
            self.inspector_tabs.setTabEnabled(4, False)

    def _delete_subtitles(self, cue_ids) -> None:
        if self.controller.delete_subtitle_cues(list(cue_ids)):
            self.timeline_panel.view.select_subtitle(None)

    def _delete_subtitle(self, cue_id: str) -> None:
        if self.controller.delete_subtitle_cue(str(cue_id)):
            self.timeline_panel.view.select_subtitle(None)

    def _change_subtitle_timing(
        self, cue_id: str, start_us: int, end_us: int
    ) -> None:
        self.controller.update_subtitle_cue(
            str(cue_id),
            {"start_us": int(start_us), "end_us": int(end_us)},
            history_label="Déplacement d’un sous-titre",
        )

    def _select_title_from_monitor(self, title_id: str | None) -> None:
        self.timeline_panel.view.select_title(title_id)

    def _keyframe_selected(self, clip_id: str, time_us: int) -> None:
        index = self.controller.project.timeline.clip_index(str(clip_id))
        if index < 0:
            return
        clip = self.controller.project.timeline.clips[index]
        relative_time = max(0, min(int(time_us), clip.duration_us))
        target = clip.timeline_start_us + relative_time
        self.playback.seek_timeline(target)
        self.inspector_widget.select_keyframe(clip.id, relative_time)
        self.inspector_tabs.setCurrentIndex(0)
        self.statusBar().showMessage(
            "Keyframe sélectionnée : les réglages modifient uniquement ce point.",
            3500,
        )

    def _start_auto_color(self, clip_id: str, intensity_percent: float) -> None:
        self.playback.pause()
        intensity = max(0.0, min(100.0, float(intensity_percent)))
        self._auto_color_intensity_by_clip[str(clip_id)] = intensity
        self.inspector_widget.set_auto_color_running(clip_id, True)
        self.statusBar().showMessage(
            f"Analyse couleur automatique — intensité {intensity:.0f} %…"
        )
        self.color_controller.start(self.controller.project, clip_id)

    def _auto_color_completed(self, clip_id: str, values: object) -> None:
        self.inspector_widget.set_auto_color_running(clip_id, False)
        if isinstance(values, dict):
            intensity = self._auto_color_intensity_by_clip.pop(str(clip_id), 50.0)
            self.controller.apply_automatic_color(
                clip_id,
                values,
                intensity_percent=intensity,
            )

    def _auto_color_failed(self, message: str) -> None:
        self._auto_color_intensity_by_clip.clear()
        self.inspector_widget.set_auto_color_running(None, False)
        self._show_error(message)

    def _start_silence_analysis(
        self,
        clip_id: str,
        parameters: dict,
    ) -> None:
        self.playback.pause()
        self.silence_controller.start(
            self.controller.project,
            clip_id,
            parameters,
        )

    def _start_autozoom(self, clip_id: str, parameters: dict) -> None:
        self.playback.pause()
        self.autozoom_controller.start(self.controller.project, clip_id, parameters)

    # ------------------------------------------------------- V0.7.0 stabilisation
    def _start_stabilization(self, clip_id: str, mode: str) -> None:
        self.playback.pause()
        self._stabilize_modes[str(clip_id)] = str(mode)
        self.stabilization_controller.start(self.controller.project, clip_id)

    def _stabilization_completed(self, result: dict) -> None:
        clip_id = str(result.get("clip_id", ""))
        mode = self._stabilize_modes.pop(clip_id, "douce")
        zoom = float(result.get("zooms", {}).get(mode, 1.0))
        shake = float(result.get("shake_percent", 0.0))
        changed = self.controller.set_stabilization(
            clip_id, mode, str(result.get("key", "")), zoom
        )
        if shake < 0.15:
            message = (
                "Le clip bouge très peu : la stabilisation change peu de chose."
            )
        elif changed:
            reduction = float(result.get("reductions", {}).get(mode, 0.0))
            message = (
                f"Stabilisation {mode} appliquée — zoom {zoom * 100:.0f} %, "
                f"tremblement réduit d’environ {reduction * 100:.0f} %. "
            )
            if reduction < 0.5 and mode != "maximale":
                message += "Mouvement trop ample pour ce mode : essaie « Forte » ou « Maximale ». "
            elif reduction < 0.5:
                message += "Mouvement très ample : l’image garde un peu de tremblement. "
            message += "Ctrl+Z pour annuler."
        else:
            message = "Stabilisation déjà appliquée avec ces réglages."
        self.ai_panel.set_stabilize_finished(message)
        if shake < 0.15:
            self.statusBar().showMessage(message, 8_000)

    def _stabilization_failed(self, message: str) -> None:
        self.ai_panel.set_stabilize_finished(message)
        self.statusBar().showMessage(message, 10_000)

    def _compare_stabilization(self, clip_id: str, before: bool) -> None:
        from cuvio.services.stabilization_service import PREVIEW_BYPASS

        PREVIEW_BYPASS.clear()
        if before and clip_id:
            PREVIEW_BYPASS.add(str(clip_id))
        diagnostic_log("stabilization_compare", clip_id=clip_id, before=bool(before))
        self.controller.playback.refresh_timeline()

    # ------------------------------------------------------------ V0.12.0 détourage
    def _start_cutout(self, clip_id: str, values: dict) -> None:
        clip = self.controller._clip(clip_id)  # noqa: SLF001
        if clip is None:
            return
        if values.get("target") == "objet":
            # V0.12.3 : objet ou zone : rectangle dessiné dans le lecteur.
            position = self.playback.timeline_position_us
            if not (clip.timeline_start_us <= position < clip.timeline_end_us):
                self.ai_panel.set_cutout_finished(
                    "Place la tête de lecture sur le clip, sur une image où l’objet est visible.")
                return
            self.playback.pause()
            self._cutout_draw = {"clip_id": clip.id, "values": dict(values)}
            self.monitor.set_subject_draw_mode(True)
            self.ai_panel.set_cutout_drawing()
            return
        from cuvio.services.subject_cutout_service import shared_service

        meta = shared_service().load_meta(clip.subject_key) if clip.subject_key else None
        wanted_fast = bool(values.get("fast"))
        same_quality = meta is not None and (
            (str(meta.get("model", "")) == "modnet") != wanted_fast)
        if meta is not None and same_quality \
                and int(meta.get("start_us", 1)) <= clip.source_in_us \
                and int(meta.get("end_us", 0)) >= clip.source_out_us:
            # Masques déjà prêts (détourage retiré puis remis, clip coupé…).
            values = {k: v for k, v in values.items() if k != "fast"}
            self.controller.set_subject_cutout(clip_id, values)
            self.ai_panel.set_cutout_finished("")
            return
        self.playback.pause()
        self._cutout_requests[str(clip_id)] = dict(values)
        self.cutout_controller.start(self.controller.project, clip_id,
                                     fast=bool(values.get("fast")))

    def _cutout_completed(self, result: dict) -> None:
        clip_id = str(result.get("clip_id", ""))
        values = self._cutout_requests.pop(clip_id, None) or self.ai_panel.cutout_values()
        percent = float(result.get("subject_percent", 0.0))
        self.controller.set_subject_cutout(clip_id, values, str(result.get("key", "")))
        objet = values.get("target") == "objet"
        if percent < (0.05 if objet else 0.5):
            message = (("L’objet n’a pas été trouvé : redessine un rectangle bien ajusté "
                        "autour de lui.") if objet else
                       ("Aucune personne nette trouvée dans ce clip : le détourage ne garde "
                        "presque rien. Il marche le mieux sur une personne de face, en buste."))
        else:
            seconds = float(result.get("duration_ms", 0)) / 1000
            where = {"gpu": "carte graphique", "cpu": "processeur"}.get(
                str(result.get("device", "")), "")
            message = (("Objet" if objet else "Personne") + f" détouré{'' if objet else 'e'} en {seconds:.0f} s"
                       + (f" (sur la {where})" if where == "carte graphique"
                          else (f" (sur le {where})" if where else ""))
                       + ". Ctrl+Z pour annuler.")
        self.ai_panel.set_cutout_finished(message)
        self.statusBar().showMessage(message, 8_000)

    def _cutout_failed(self, message: str) -> None:
        self.ai_panel.set_cutout_finished(message)
        self.statusBar().showMessage(message, 10_000)

    def _compare_cutout(self, clip_id: str, original: bool) -> None:
        from cuvio.services.subject_cutout_service import PREVIEW_BYPASS

        PREVIEW_BYPASS.clear()
        if original and clip_id:
            PREVIEW_BYPASS.add(str(clip_id))
        diagnostic_log("subject_cutout_compare", clip_id=clip_id, original=bool(original))
        self.controller.playback.refresh_timeline()

    # ------------------------------------------------------------ V0.8.0 visages
    def _start_face_analysis(self, clip_id: str) -> None:
        self.playback.pause()
        self.face_blur_controller.start(self.controller.project, clip_id)

    def _face_analysis_completed(self, result: dict) -> None:
        clip_id = str(result.get("clip_id", ""))
        persons = int(result.get("persons", 0))
        doubtful = int(result.get("doubtful", 0))
        if persons == 0 and doubtful == 0:
            message = "Aucun visage trouvé dans ce clip."
        else:
            message = (
                f"{persons} personne{'s' if persons > 1 else ''} trouvée{'s' if persons > 1 else ''}"
                + (f" (+ {doubtful} détection{'s' if doubtful > 1 else ''} douteuse{'s' if doubtful > 1 else ''})"
                   if doubtful else "")
                + ". Cochez celles à flouter (par défaut : toutes sauf la personne principale), "
                "puis « Flouter les personnes cochées »."
            )
        self.ai_panel.set_faces_result(clip_id, str(result.get("key", "")), message)

    def _face_analysis_failed(self, message: str) -> None:
        self.ai_panel.set_faces_finished(message)
        self.statusBar().showMessage(message, 10_000)

    def _apply_face_blur(self, clip_id: str, tracks, key: str, style: str) -> None:
        if not tracks:
            changed = self.controller.set_face_blur(clip_id, ())
            self.ai_panel.set_faces_finished(
                "Personne n’est cochée : flou retiré." if changed else "Cochez au moins une personne."
            )
            return
        changed = self.controller.set_face_blur(clip_id, tracks, key, style)
        self.ai_panel.set_faces_finished(
            "Flou appliqué aux personnes cochées. Ctrl+Z pour annuler."
            if changed else "Le flou est déjà réglé ainsi."
        )

    def _compare_face_blur(self, clip_id: str, without: bool) -> None:
        from cuvio.services.face_blur_service import PREVIEW_BYPASS

        PREVIEW_BYPASS.clear()
        if without and clip_id:
            PREVIEW_BYPASS.add(str(clip_id))
        diagnostic_log("face_blur_compare", clip_id=clip_id, without=bool(without))
        self.controller.playback.refresh_timeline()

    # ------------------------------------------------------- V0.8.3 suivi de sujet
    def _subject_clip(self):
        """Clip vidéo sélectionné (seul), avec son média, ou (None, None)."""

        ids = self.timeline_panel.selected_clip_ids
        project = self.controller.project
        if len(ids) != 1:
            return None, None
        index = project.timeline.clip_index(ids[0])
        if index < 0:
            return None, None
        clip = project.timeline.clips[index]
        media = project.media.get(clip.media_id)
        if media is None or not media.has_video or media.is_image or clip.is_freeze_frame \
                or not media.is_online:
            return None, None
        return clip, media

    def _subject_target(self):
        """(type, id, libellé) de l'élément qui peut suivre le sujet, ou None."""

        project = self.controller.project
        title_id = self.timeline_panel.selected_title_id
        if title_id:
            found = self.controller.follow_target("title", title_id)
            if found is not None:
                text = " ".join(str(found[0].text).split())
                return "title", title_id, f"titre « {text[:28]}{'…' if len(text) > 28 else ''} »"
        ids = self.timeline_panel.selected_clip_ids
        if len(ids) == 1 and ids[0] != self._subject.get("clip_id"):
            index = project.timeline.clip_index(ids[0])
            if index >= 0:
                media = project.media.get(project.timeline.clips[index].media_id)
                name = media.filename if media is not None else "clip"
                return "clip", ids[0], f"clip « {name} »"
        return None

    def _subject_refresh(self, message: str = "", running: bool | None = None) -> None:
        if running is not None:
            self._subject["running"] = bool(running)
        clip, _media = self._subject_clip()
        target = self._subject_target()
        state = {
            "can_draw": clip is not None,
            "drawn": bool(self._subject.get("rect")) and not self._subject.get("track"),
            "tracked": bool(self._subject.get("track")),
            "running": bool(self._subject.get("running")),
            "drawing": bool(self._subject.get("drawing")),
            "target": target[2] if target else "",
        }
        if message:
            state["message"] = message
        self.ai_panel.set_subject_state(state)

    def _subject_draw(self) -> None:
        clip, _media = self._subject_clip()
        if clip is None:
            self._subject_refresh("Sélectionnez d’abord le clip vidéo où se trouve le sujet.")
            return
        position = self.playback.timeline_position_us
        if not (clip.timeline_start_us <= position < clip.timeline_end_us):
            self._subject_refresh("Placez la tête de lecture sur le clip, sur une image où le sujet est visible.")
            return
        self.playback.pause()
        self._subject.update({"clip_id": clip.id, "drawing": True})
        self.monitor.set_subject_draw_mode(True)
        self._subject_refresh("Dessinez un rectangle autour du sujet dans le lecteur.")

    def _cancel_cutout(self) -> None:
        if getattr(self, "_cutout_draw", None):
            self.monitor.set_subject_draw_mode(False)   # « Dessin annulé. »
            return
        self.cutout_controller.cancel()

    def _cutout_rect_drawn(self, corners) -> None:
        """V0.12.3 : rectangle autour de l'objet à détourer."""

        from cuvio.engines.ai.subject_tracking import canvas_to_source, source_time

        request, self._cutout_draw = self._cutout_draw, None
        self.monitor.set_subject_draw_mode(False)
        project = self.controller.project
        clip = self.controller._clip(request["clip_id"])  # noqa: SLF001
        media = project.media.get(clip.media_id) if clip is not None else None
        if clip is None or media is None:
            self.ai_panel.set_cutout_finished("Le clip n’existe plus.")
            return
        position = self.playback.timeline_position_us
        settings = project.settings
        x0, y0 = canvas_to_source(clip, media, settings.width, settings.height, position,
                                  corners[0], corners[1])
        x1, y1 = canvas_to_source(clip, media, settings.width, settings.height, position,
                                  corners[2], corners[3])
        left, right = max(0.0, min(x0, x1)), min(1.0, max(x0, x1))
        top, bottom = max(0.0, min(y0, y1)), min(1.0, max(y0, y1))
        if right - left < 0.01 or bottom - top < 0.01:
            self.ai_panel.set_cutout_finished("Le rectangle est hors de l’image du clip : recommence.")
            return
        target = {"rect": (left, top, right - left, bottom - top),
                  "ref_us": int(source_time(clip, position))}
        diagnostic_log("subject_cutout_object_drawn", clip_id=clip.id,
                       rect=[round(v, 3) for v in target["rect"]], ref_us=target["ref_us"])
        self._cutout_requests[str(clip.id)] = dict(request["values"])
        self.cutout_controller.start(project, clip.id, target=target)

    def _subject_draw_mode_changed(self, active: bool) -> None:
        if not active and getattr(self, "_cutout_draw", None):
            self._cutout_draw = None
            self.ai_panel.set_cutout_finished("Dessin annulé.")
            return
        if not active and self._subject.get("drawing"):
            self._subject["drawing"] = False
            self._subject_refresh()

    def _subject_rect_drawn(self, corners) -> None:
        from cuvio.engines.ai.subject_tracking import (
            SubjectSample, SubjectTrack, canvas_to_source, source_time,
        )

        if getattr(self, "_cutout_draw", None):
            self._cutout_rect_drawn(corners)
            return

        project = self.controller.project
        clip_id = self._subject.get("clip_id")
        index = project.timeline.clip_index(clip_id) if clip_id else -1
        if index < 0:
            return
        clip = project.timeline.clips[index]
        media = project.media.get(clip.media_id)
        if media is None:
            return
        position = self.playback.timeline_position_us
        settings = project.settings
        x0, y0 = canvas_to_source(clip, media, settings.width, settings.height, position,
                                  corners[0], corners[1])
        x1, y1 = canvas_to_source(clip, media, settings.width, settings.height, position,
                                  corners[2], corners[3])
        left, right = max(0.0, min(x0, x1)), min(1.0, max(x0, x1))
        top, bottom = max(0.0, min(y0, y1)), min(1.0, max(y0, y1))
        if right - left < 0.01 or bottom - top < 0.01:
            self._subject_refresh("Le rectangle est hors de l’image du clip : recommencez.")
            return
        rect = (left, top, right - left, bottom - top)
        self._subject.update({
            "clip_id": clip.id, "rect": rect, "ref_us": int(position), "track": None,
            "drawing": False,
        })
        draft = SubjectTrack("", int(source_time(clip, position)),
                             (SubjectSample(int(source_time(clip, position)), *rect),))
        self.monitor.set_subject_track(clip.id, draft, draft=True)
        diagnostic_log("subject_drawn", clip_id=clip.id, rect=[round(v, 3) for v in rect])
        self._subject_refresh("Sujet choisi (rectangle jaune). Cliquez sur « Suivre le sujet ».")

    def _subject_track(self) -> None:
        from cuvio.engines.ai.subject_tracking import source_time

        clip_id, rect = self._subject.get("clip_id"), self._subject.get("rect")
        project = self.controller.project
        index = project.timeline.clip_index(clip_id) if clip_id else -1
        if index < 0 or not rect:
            self._subject_refresh("Dessinez d’abord le sujet dans le lecteur.")
            return
        clip = project.timeline.clips[index]
        self.playback.pause()
        self._subject["running"] = True
        self.ai_panel.set_subject_progress(0)
        self._subject_refresh("Suivi du sujet en cours…")
        self.subject_controller.start(
            project, clip.id, int(source_time(clip, self._subject.get("ref_us", 0))), rect,
            object_mode=str(self.ai_panel.subject_kind.currentData() or "auto"),
        )

    def _subject_track_completed(self, track) -> None:
        from cuvio.engines.ai.subject_tracking import timeline_time

        project = self.controller.project
        clip_id = self._subject.get("clip_id")
        index = project.timeline.clip_index(clip_id) if clip_id else -1
        if index < 0:
            self._subject_refresh("Le clip du sujet n’existe plus.", running=False)
            return
        clip = project.timeline.clips[index]
        start = (timeline_time(clip, track.start_us) - clip.timeline_start_us) / 1_000_000
        end = (timeline_time(clip, track.end_us) - clip.timeline_start_us) / 1_000_000
        self._subject.update({"track": track, "running": False})
        self.monitor.set_subject_track(clip.id, track)
        text = f"Sujet suivi de {start:.1f} s à {end:.1f} s dans le clip"
        text += " (personne : suivie grâce à son visage)." if track.person else "."
        if track.lost_after or track.lost_before:
            text += " Ailleurs il est perdu : le cadrage garde sa dernière position."
        text += " Cadrez la vidéo sur lui, ou faites-le suivre par un texte / une image."
        self._subject_refresh(text)

    def _subject_track_failed(self, message: str) -> None:
        self._subject_refresh(message, running=False)
        self.statusBar().showMessage(message, 10_000)

    def _subject_follow(self) -> None:
        from cuvio.engines.ai.subject_tracking import follow_points

        project = self.controller.project
        track, clip_id = self._subject.get("track"), self._subject.get("clip_id")
        index = project.timeline.clip_index(clip_id) if clip_id else -1
        target = self._subject_target()
        if track is None or index < 0:
            self._subject_refresh("Suivez d’abord le sujet.")
            return
        if target is None:
            self._subject_refresh("Sélectionnez sur la timeline le texte ou l’image à faire suivre.")
            return
        kind, item_id, label = target
        found = self.controller.follow_target(kind, item_id)
        if found is None:
            return
        item, start_us, duration_us = found
        clip = project.timeline.clips[index]
        media = project.media.get(clip.media_id)
        position = int(self.playback.timeline_position_us)
        if kind == "title":
            current = (item.property_value_at("position_x", position),
                       item.property_value_at("position_y", position))
        else:
            current = (item.property_value_at("position_x", position),
                       item.property_value_at("position_y", position))
        from cuvio.engines.ai.subject_tracking import follow_offset

        offset = follow_offset(
            track, clip, media, project.settings.width, project.settings.height,
            position, current,
        )
        points = follow_points(
            track, clip, media, project.settings.width, project.settings.height,
            position, None, start_us, duration_us, offset=offset,
        )
        applied = self.controller.apply_subject_follow(kind, item_id, points)
        if applied:
            # Mémorisé : si on recadre la vidéo ensuite, l'élément se recale tout seul.
            self._subject.setdefault("followers", {})[item_id] = (kind, offset)
        self._subject_refresh(
            f"Le {label} suit le sujet. Ctrl+Z pour annuler." if applied
            else "Rien à changer : l’élément suit déjà le sujet."
        )

    def _subject_rect_visible_changed(self, visible: bool) -> None:
        self.monitor.set_subject_rect_visible(visible)
        try:
            QSettings().setValue("ai/subject_rect_visible", bool(visible))
        except Exception:  # noqa: BLE001
            pass

    def _subject_frame(self, zoom: float) -> None:
        from cuvio.engines.ai.subject_tracking import frame_on_subject

        project = self.controller.project
        track, clip_id = self._subject.get("track"), self._subject.get("clip_id")
        index = project.timeline.clip_index(clip_id) if clip_id else -1
        if track is None or index < 0:
            self._subject_refresh("Suivez d’abord le sujet.")
            return
        clip = project.timeline.clips[index]
        media = project.media.get(clip.media_id)
        if media is None:
            return
        scale, points = frame_on_subject(
            track, clip, media, project.settings.width, project.settings.height, zoom,
        )
        moving = len(points) > 1 or any(abs(v) > 0.5 for v in points[0][1:])
        applied = self.controller.apply_subject_framing(clip.id, scale, points)
        if applied:
            self._subject_refollow(clip, media)
        if not applied:
            self._subject_refresh("Rien à changer : la vidéo est déjà cadrée ainsi.")
        elif not moving:
            self._subject_refresh(
                "Sans zoom, la vidéo remplit déjà le cadre : elle ne peut pas bouger. "
                "Choisissez un zoom (×1,25 ou plus)."
            )
        else:
            self._subject_refresh(
                f"Vidéo cadrée sur le sujet (zoom {scale:.0f} %). Ctrl+Z pour annuler."
            )

    def _subject_refollow(self, clip, media) -> None:
        """Les textes / images déjà posés sur le sujet suivent la vidéo recadrée."""

        from cuvio.engines.ai.subject_tracking import follow_points

        project = self.controller.project
        track = self._subject.get("track")
        followers = self._subject.get("followers") or {}
        if track is None:
            return
        for item_id, (kind, offset) in list(followers.items()):
            found = self.controller.follow_target(kind, item_id)
            if found is None:
                followers.pop(item_id, None)
                continue
            _item, start_us, duration_us = found
            points = follow_points(
                track, clip, media, project.settings.width, project.settings.height,
                0, None, start_us, duration_us, offset=offset,
            )
            self.controller.apply_subject_follow(kind, item_id, points)

    def _subject_clear(self) -> None:
        self.subject_controller.cancel()
        self._subject = {}
        self.monitor.set_subject_draw_mode(False)
        self.monitor.set_subject_track(None, None)
        self._subject_refresh(
            "1. Sélectionnez le clip, placez la tête de lecture sur une image où le sujet "
            "est visible, puis dessinez un rectangle autour de lui."
        )

    def _start_scene_detection(self, clip_id: str, parameters: dict) -> None:
        self.playback.pause()
        self.scene_detection_controller.start(
            self.controller.project,
            clip_id,
            parameters,
        )

    def _autozoom_completed(
        self,
        clip_id: str,
        keyframes,
        _analysis,
        replace_existing: bool,
    ) -> None:
        clip_id = str(clip_id or getattr(_analysis, "clip_id", ""))
        if not clip_id:
            return
        self.controller.apply_autozoom_keyframes(
            clip_id,
            list(keyframes),
            replace_existing=bool(replace_existing),
            # The same bounded scale+crop path is faster and safer for centred
            # autozooms too; face points are optional inside that path.
            auto_reframe=bool(keyframes),
        )
        self.ai_panel.set_autozoom_result(clip_id, keyframes, _analysis)

    def _autozoom_failed(self, clip_id: str, message: str) -> None:
        self.ai_panel.set_autozoom_error(clip_id, message)
        self.statusBar().showMessage(message, 10_000)
        diagnostic_log(
            "autozoom_error",
            level="ERROR",
            clip_id=clip_id,
            message=message,
        )

    def _silence_analysis_failed(self, message: str) -> None:
        self.ai_panel.set_analysis_error(message)
        self.statusBar().showMessage(message, 10_000)
        diagnostic_log("silence_analysis_error", level="ERROR", message=message)

    def _scene_detection_failed(self, message: str) -> None:
        self.ai_panel.set_scene_error(message)
        self.statusBar().showMessage(message, 10_000)
        diagnostic_log("scene_detection_error", level="ERROR", message=message)

    def _apply_silence_proposals(
        self,
        result,
        proposals,
        close_gaps: bool,
    ) -> None:
        self.playback.pause()
        segment_ids = self.controller.apply_silence_proposals(
            result,
            list(proposals),
            close_gaps=bool(close_gaps),
        )
        if not segment_ids:
            return
        self.ai_panel.clear_result()
        self.timeline_panel.view.select_clip_ids(segment_ids)

    def _speed_up_silence_proposals(
        self,
        result,
        proposals,
        speed_factor: float,
    ) -> None:
        self.playback.pause()
        segment_ids = self.controller.apply_silence_speedup_proposals(
            result,
            list(proposals),
            speed_factor=float(speed_factor),
        )
        if not segment_ids:
            return
        self.ai_panel.clear_result()
        self.timeline_panel.view.select_clip_ids(segment_ids)

    def _apply_scene_cuts(self, result, cuts) -> None:
        self.playback.pause()
        segment_ids = self.controller.apply_scene_cuts(result, list(cuts))
        if not segment_ids:
            return
        self.ai_panel.clear_scene_result()
        self.timeline_panel.view.select_clip_ids(segment_ids)

    def _history_changed(
        self,
        can_undo: bool,
        can_redo: bool,
        undo_label: str,
        redo_label: str,
    ) -> None:
        self.commands.request_refresh()

    def _update_title(self) -> None:
        path_text = (
            self.controller.project_path.name
            if self.controller.project_path
            else self.controller.project.name
        )
        dirty_marker = " *" if self.controller.dirty else ""
        self.setWindowTitle(f"Cuvio V{__version__} — {path_text}{dirty_marker}")

    def _apply_transition_from_effects(self, kind: str, duration_us: int) -> None:
        self._apply_transition_config(kind, duration_us)

    def _apply_transition_config(
        self,
        kind: str,
        duration_us: int,
        *,
        alignment: str | None = None,
        easing: str = "smooth",
        recipe_parameters: dict | None = None,
        random_seed: int = 0,
    ) -> str | None:
        selected_cut = self.timeline_panel.selected_cut
        if selected_cut is not None:
            position_us, preferred_track, outgoing_id, incoming_id = selected_cut
            preferred_clip_ids = [outgoing_id, incoming_id]
        else:
            position_us = self.playback.timeline_position_us
            preferred_track = None
            preferred_clip_ids = self.timeline_panel.selected_clip_ids
        transition_id = self.controller.add_transition(
            kind,
            int(duration_us),
            int(position_us),
            preferred_clip_ids=preferred_clip_ids,
            preferred_track=preferred_track,
            alignment=alignment,
            easing=easing,
            recipe_parameters=recipe_parameters,
            random_seed=random_seed,
        )
        if transition_id:
            self.timeline_panel.view.select_transition(transition_id)
            self.inspector_widget.set_transition_selection(
                self.controller.project, transition_id
            )
            self.inspector_tabs.setCurrentIndex(self.inspector_widget.transitions_tab_index)
        return transition_id

    def _configure_transition_family(self, family: str) -> None:
        from cuvio.ui.transition_properties_dialog import transition_family
        value = str(family)
        initial_kind = value if value in TRANSITION_KINDS or transition_package(value) is not None else None
        resolved_family = transition_family(value) if initial_kind else value
        dialog = TransitionPropertiesDialog(
            family=resolved_family, initial_kind=initial_kind, parent=self
        )
        if dialog.exec() != dialog.DialogCode.Accepted:
            return
        self._apply_transition_config(
            dialog.kind,
            dialog.duration_us,
            alignment=dialog.alignment,
            easing=dialog.easing,
            recipe_parameters=dialog.recipe_parameters,
            random_seed=dialog.random_seed,
        )

    def _open_transition_editor(self, transition_id: str) -> None:
        project = self.controller.project
        index = project.timeline.transition_index(str(transition_id))
        if index < 0:
            return
        transition = project.timeline.transitions[index]
        if (
            transition.kind not in TRANSITION_KINDS
            and transition_package(transition.kind) is None
        ):
            QMessageBox.warning(
                self,
                "Transition V2 manquante",
                "Le paquet utilisé par cette transition n’est pas installé. "
                "Le projet est conservé sans modification et une coupe franche "
                "est rendue temporairement.",
            )
            return
        dialog = TransitionPropertiesDialog(transition=transition, parent=self)
        if dialog.exec() != dialog.DialogCode.Accepted:
            return
        if self.controller.set_transition_properties(
            transition.id,
            kind=dialog.kind,
            duration_us=dialog.duration_us,
            alignment=dialog.alignment,
            easing=dialog.easing,
            recipe_parameters=dialog.recipe_parameters,
            random_seed=dialog.random_seed,
        ):
            self.timeline_panel.view.select_transition(transition.id)
            self.inspector_widget.set_transition_selection(project, transition.id)
            self.inspector_tabs.setCurrentIndex(self.inspector_widget.transitions_tab_index)

    def _drop_transition(
        self, kind: str, position_us: int, track: int, duration_us: int
    ) -> None:
        transition_id = self.controller.add_transition(
            kind,
            int(duration_us),
            int(position_us),
            preferred_clip_ids=None,
            preferred_track=int(track),
        )
        if transition_id:
            self.timeline_panel.view.select_transition(transition_id)
            self.inspector_widget.set_transition_selection(
                self.controller.project, transition_id
            )
            self.inspector_tabs.setCurrentIndex(self.inspector_widget.transitions_tab_index)

    def _change_transition_duration(self, transition_id: str, duration_us: int) -> None:
        if self.controller.set_transition_duration(str(transition_id), int(duration_us)):
            self.timeline_panel.view.select_transition(str(transition_id))
            self.inspector_widget.set_transition_selection(
                self.controller.project, str(transition_id)
            )
            self.inspector_tabs.setCurrentIndex(self.inspector_widget.transitions_tab_index)


    def _reset_transition(self, transition_id: str) -> None:
        project = self.controller.project
        index = project.timeline.transition_index(str(transition_id))
        if index < 0:
            return
        transition = project.timeline.transitions[index]
        from cuvio.core.models.transition import default_transition_alignment
        from cuvio.core.transition_recipes import default_recipe_parameters
        package = transition_package(transition.kind)
        parameters = package.defaults if package is not None else default_recipe_parameters(transition.kind)
        if self.controller.set_transition_properties(
            transition.id,
            kind=transition.kind,
            duration_us=transition.duration_us,
            alignment=default_transition_alignment(transition.kind),
            easing="smooth",
            recipe_parameters=parameters,
            random_seed=transition.random_seed,
        ):
            self.timeline_panel.view.select_transition(transition.id)
            self.inspector_widget.set_transition_selection(project, transition.id)
            self.inspector_tabs.setCurrentIndex(self.inspector_widget.transitions_tab_index)

    def _remove_transition(self, transition_id: str) -> None:
        project = self.controller.project
        index = project.timeline.transition_index(str(transition_id))
        restore_cut = None
        if index >= 0:
            transition = project.timeline.transitions[index]
            outgoing = next(
                (clip for clip in project.timeline.clips if clip.id == transition.outgoing_clip_id),
                None,
            )
            incoming = next(
                (clip for clip in project.timeline.clips if clip.id == transition.incoming_clip_id),
                None,
            )
            if outgoing is not None and incoming is not None:
                restore_cut = (
                    int(outgoing.timeline_end_us),
                    int(outgoing.track),
                    outgoing.id,
                    incoming.id,
                )
        if self.controller.remove_transition(str(transition_id)):
            self.timeline_panel.view.select_transition(None)
            self.inspector_widget.set_transition_selection(self.controller.project, None)
            # Keep the edit point selected after removal. This makes "Retirer"
            # followed by choosing another library item a true replacement
            # workflow instead of losing the cut and producing a false error.
            if restore_cut is not None:
                self.timeline_panel.view.select_cut(*restore_cut, seek=True)
            self.inspector_tabs.setCurrentIndex(self.inspector_widget.transitions_tab_index)

    def _transition_selected(self, transition_id) -> None:
        if transition_id:
            # TimelineView has already applied the mutually-exclusive
            # transition/clip selection before emitting transitionSelected.
            # Re-entering the scene here used to touch ClipGraphicsItem
            # wrappers while a project update was rebuilding the scene.  Qt
            # had already deleted those C++ objects, which produced the
            # Windows crash "ClipGraphicsItem already deleted".
            self.inspector_widget.set_selection(self.controller.project, [])
            self.inspector_widget.set_transition_selection(
                self.controller.project, str(transition_id)
            )
            self.inspector_tabs.setCurrentIndex(self.inspector_widget.transitions_tab_index)
        else:
            self.inspector_widget.set_transition_selection(self.controller.project, None)

    def _edit_point_selected(self, edit_point) -> None:
        if not edit_point:
            return
        cut_us, _track, _outgoing_id, _incoming_id = edit_point
        self.inspector_widget.set_transition_selection(self.controller.project, None)
        self.inspector_tabs.setCurrentIndex(self.inspector_widget.transitions_tab_index)
        self.statusBar().showMessage(
            f"Coupe sélectionnée à {cut_us / 1_000_000:.3f} s — choisissez une transition.",
            4000,
        )

    def _change_clip_speed(self, clip_id: str, speed_percent: float, preserve_pitch: bool) -> None:
        clip = next((item for item in self.controller.project.timeline.clips if item.id == clip_id), None)
        if clip is None:
            return
        old_duration = clip.duration_us
        new_duration = round(clip.source_duration_us * 100.0 / max(25.0, min(400.0, speed_percent)))
        delta = new_duration - old_duration
        old_end = clip.timeline_end_us
        following = [
            item for item in self.controller.project.timeline.clips
            if item.id != clip.id and item.track == clip.track and item.timeline_start_us >= old_end
        ]
        ripple = False
        if delta and following:
            answer = QMessageBox.question(
                self, "Vitesse du clip",
                "La nouvelle durée change la place occupée sur la timeline.\n\nDécaler les clips suivants pour conserver leur enchaînement ?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Yes,
            )
            if answer == QMessageBox.StandardButton.Cancel:
                self.inspector_widget.set_selection(self.controller.project, [clip_id])
                return
            ripple = answer == QMessageBox.StandardButton.Yes
        self.controller.set_clip_speed(clip_id, speed_percent, preserve_pitch, ripple_following=ripple)

    def _confirm_discard_changes(self) -> bool:
        if not self.controller.dirty:
            return True
        answer = QMessageBox.question(
            self,
            "Projet non enregistré",
            "Voulez-vous enregistrer les modifications avant de continuer ?",
            QMessageBox.StandardButton.Save
            | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Save,
        )
        if answer == QMessageBox.StandardButton.Cancel:
            return False
        if answer == QMessageBox.StandardButton.Save:
            return self._save_project()
        self.controller.discard_autosave()
        return True

    def _offer_recovery(self) -> None:
        self._recovery_dialog()

    def _recovery_dialog(self) -> None:
        """V0.18.12 : après un plantage, propose la dernière sauvegarde automatique
        (30 s au plus de travail perdu), en disant de quand elle date et si elle est
        plus récente que le projet enregistré. « Plus tard » la range 7 jours."""

        crashed = bool(getattr(self, "_previous_session", None))
        candidate = self.controller.latest_recovery()
        if candidate is None:
            if crashed:
                self.statusBar().showMessage(
                    "Cuvio s'est mal fermé la dernière fois, mais tout était enregistré.", 10000)
            return
        from datetime import datetime

        try:
            when = datetime.fromisoformat(candidate.saved_at).astimezone().strftime(
                "%d/%m à %H:%M:%S")
        except (ValueError, TypeError):
            when = "date inconnue"
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning if crashed else QMessageBox.Icon.Question)
        box.setWindowTitle("Récupération après plantage" if crashed else "Récupération de projet")
        lines = []
        if crashed:
            lines.append("Cuvio ne s'est pas fermé normalement la dernière fois.")
        lines.append(f"Une sauvegarde automatique de « {candidate.project_name} » existe "
                     f"(faite le {when}).")
        original = candidate.original_project_path
        if original is not None and original.exists():
            lines.append("Elle est plus récente que le projet enregistré."
                         if candidate.newer_than_file else
                         "Attention : le projet enregistré est plus récent qu'elle.")
        lines.append("\nRécupérer rouvre le montage tel qu'il était (toutes les séquences). "
                     "Enregistre ensuite avec Ctrl+S.")
        box.setText("\n".join(lines))
        recover = box.addButton("Récupérer", QMessageBox.ButtonRole.AcceptRole)
        saved = None
        if original is not None and original.exists():
            saved = box.addButton("Ouvrir la version enregistrée", QMessageBox.ButtonRole.ActionRole)
        box.addButton("Plus tard", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(recover if candidate.newer_than_file or saved is None else saved)
        box.exec()
        clicked = box.clickedButton()
        diagnostic_log("recovery_offer", crashed=crashed,
                       choice="recuperer" if clicked is recover else
                       "enregistree" if clicked is saved else "plus_tard")
        if clicked is recover:
            self.controller.recover(candidate)
        elif saved is not None and clicked is saved:
            self.controller.ignore_recovery(candidate)
            self.controller.open_project(original)
        else:
            self.controller.ignore_recovery(candidate)
            self.statusBar().showMessage(
                "Sauvegarde automatique gardée 7 jours (dossier Autosave › Ignorées).", 10000)

    def _check_updates(self) -> None:
        if not hasattr(self, "_update_controller"):
            from cuvio.ui.update_ui import UpdateController
            self._update_controller = UpdateController(self)
        self._update_controller.check_manually()

    def check_updates_on_startup(self) -> None:
        from cuvio.ui.update_ui import UpdateController
        if not hasattr(self, "_update_controller"):
            self._update_controller = UpdateController(self)
        self._update_controller.check_on_startup()

    def _show_about(self) -> None:
        box = QMessageBox(self)
        box.setWindowTitle("À propos de Cuvio")
        logo = Path(__file__).resolve().parents[3] / "resources" / "icons" / "cuvio.png"
        if logo.is_file():
            from PySide6.QtGui import QPixmap
            box.setIconPixmap(QPixmap(str(logo)).scaled(
                84, 84, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        box.setTextFormat(Qt.TextFormat.RichText)
        box.setText(
            f"<b style='font-size:15pt'>Cuvio</b> <span style='color:#7B16FF'>●</span> "
            f"V{__version__}<br><br>"
            "Éditeur vidéo rapide pour les vlogs et les vidéos web.<br>"
            "Timeline multipiste, superposition composée, transformations et "
            "fondus vidéo/audio, suppression normale ou avec raccordement, "
            "auto-cut local des silences, détection de scènes, autozoom local, "
            "transcription locale et éditeur SRT, "
            "formes d’onde, inspecteur de clip, "
            "volume et muet, sélection "
            "multiple, copier/coller, annuler/rétablir, sauvegarde automatique "
            "et export MP4 H.264 accéléré.")
        box.exec()

    # -- V0.10.0 : effets -------------------------------------------------

    def _with_effect_clip(self, action) -> None:
        clip_id = self.inspector_widget.clip_id
        if clip_id:
            action(clip_id)

    def _add_clip_effect(self, kind: str) -> None:
        clip_ids = list(self.timeline_panel.selected_clip_ids)
        if clip_ids:
            self.controller.add_clip_effect(clip_ids, kind)

    def _toggle_effect_keyframe(self, effect_id: str) -> None:
        clip_id = self.inspector_widget.clip_id
        if not clip_id:
            return
        index = self.controller.project.timeline.clip_index(clip_id)
        if index < 0:
            return
        clip = self.controller.project.timeline.clips[index]
        effect = clip.effect(effect_id)
        if effect is None:
            return
        position = self.controller.playback.timeline_position_us
        value = self.inspector_widget.clip_effects_panel.amount_at(clip, effect_id, position)
        self.controller.toggle_property_keyframe(clip_id, effect.property_name, position, value)

    REVERSE_LONG_US = 30_000_000

    def _reverse_requested(self, clip_id: str) -> None:
        """V0.11.4 : prévenir avant d'inverser un long passage, pouvoir annuler."""

        ids = list(self.timeline_panel.selected_clip_ids) or [clip_id]
        if self.controller.reverse_in_progress():
            answer = QMessageBox.question(
                self, "Inverser",
                "Une lecture à l’envers est déjà en préparation (voir la barre d’état).\n"
                "Voulez-vous l’arrêter ?",
            )
            if answer == QMessageBox.StandardButton.Yes:
                self.controller.cancel_reverse_jobs()
            return
        length = self.controller.reverse_length_us(ids)
        if length > self.REVERSE_LONG_US:
            minutes = length / 60_000_000
            duration = (f"{minutes:.0f} min" if minutes >= 1.5
                        else f"{length / 1_000_000:.0f} s")
            answer = QMessageBox.question(
                self, "Inverser un long passage",
                f"Ce clip dure {duration}. Pour le lire à l’envers, Cuvio doit "
                "réécrire toute la vidéo : en 4K, compter à peu près autant de "
                "temps que la durée du clip.\n\n"
                "Conseil : coupez d’abord juste le passage à inverser (quelques "
                "secondes).\n\nInverser quand même ?",
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        self.controller.reverse_clips(ids)

    def _apply_effect_recipe(
        self, key: str, intensity: str, duration_us: int, sound: bool, scope: str = "auto",
        motion_blur: bool = False, zoom_percent: float = 115.0,
    ) -> None:
        self.controller.apply_effect_recipe(
            key,
            list(self.timeline_panel.selected_clip_ids),
            intensity=intensity,
            duration_us=duration_us,
            with_sound=sound,
            scope=scope,
            motion_blur=motion_blur,
            zoom_percent=zoom_percent,
        )

    def _show_error(self, message: str) -> None:
        diagnostic_log("user_visible_error", level="ERROR", message=message)
        QMessageBox.critical(self, "Cuvio", message)

    def _startup_status(self) -> str:
        tools = FFmpegTools.locate()
        if tools.available:
            return "Cuvio est prêt. Glissez une vidéo sur la timeline pour commencer."
        return "FFmpeg est introuvable : l’import et l’export nécessitent son installation."

    def closeEvent(self, event: QCloseEvent) -> None:
        self.inspector_widget.flush_title_edit()
        if self.export_queue.busy:
            answer = QMessageBox.question(
                self, "Cuvio",
                "Des exports sont en cours ou en attente. Quitter les annule.\n\nQuitter quand même ?",
            )
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
        if not self._confirm_discard_changes():
            event.ignore()
            return
        if self.export_queue.busy:
            self.export_queue.cancel_all()
            self.export_queue.wait(5000)
        if self._import_job is not None:
            self._import_job.cancelled.set()
            self._import_job = None
        self.timeline_panel.cancel_pending_waveforms()
        diagnostic_project_snapshot(self.controller.project, "application_close")
        diagnostic_log("main_window_close")
        if getattr(self, "claude_link", None) is not None:
            self.claude_link.shutdown()
        self.silence_controller.shutdown()
        self.autozoom_controller.shutdown()
        self.scene_detection_controller.shutdown()
        self.stabilization_controller.shutdown()
        self.face_blur_controller.shutdown()
        self.cutout_controller.shutdown()
        self.subject_controller.shutdown()
        self.transcription_controller.shutdown()
        self.translation_controller.cancel()
        self.translation_controller.wait(5_000)
        self.speaker_controller.cancel()
        self.speaker_controller.wait(5_000)
        self.voice_controller.cancel()
        self.voice_controller.wait(5_000)
        self.color_controller.shutdown()
        self.playback.shutdown()
        try:    # V0.18.12 : fermeture normale, pas de « plantage » au prochain lancement
            self.controller.autosave_manager.end_session()
        except Exception:  # noqa: BLE001
            pass
        event.accept()
