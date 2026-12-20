from __future__ import annotations

from copy import deepcopy
import os
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, QTimer, Signal

from cuvio.core.audio import clamp_volume_db
from cuvio.core.color import (
    COLOR_PROPERTY_DEFAULTS,
    COLOR_PROPERTY_NAMES,
    blend_automatic_color,
)
from cuvio.core.audio_enhancement import DUCKING_FILTER, VOICE_ENHANCEMENT_FILTERS
from cuvio.core.keyframes import PropertyKeyframe, TransformKeyframe
from cuvio.core.exceptions import CuvioError, TimelineError
from cuvio.core.models import (
    Project,
    SubtitleCue,
    SubtitleTrackSettings,
    SubtitleWord,
    TITLE_ANIMATABLE_PROPERTIES,
    TitleClip,
    TitleStyle,
    TimelineClip,
    normalized_subtitles,
)
from cuvio.core.models.timeline import AUDIO_TRACK_FIRST, video_track_number
from cuvio.core.models.media import DEFAULT_IMAGE_DURATION_US, MAX_IMAGE_DURATION_US
from cuvio.core.models.transition import TRANSITION_LABELS, transition_label
from cuvio.core.transition_package import transition_package
from cuvio.core.timecode import frame_duration_us, snap_to_frame
from cuvio.core.transform_geometry import (
    crop_for_ratio,
    cropped_media_size,
    fit_fill_scale_percent,
)
from cuvio.engines.export_engine import ExportEngine
from cuvio.engines.ai import (
    SceneCut,
    SceneDetectionResult,
    SilenceAnalysisResult,
    SilenceProposal,
)
from cuvio.engines.timeline_engine import TimelineEngine
from cuvio.infrastructure.live_playback_backend import LivePlaybackEngine
from cuvio.services.autosave_manager import AutosaveManager, RecoveryCandidate
from cuvio.services.diagnostic_service import (
    diagnostic_log,
    diagnostic_project_snapshot,
)
from cuvio.services.media_library import MediaLibrary
from cuvio.services.lut_library_service import LutLibraryService
from cuvio.services.project_manager import ProjectManager
from cuvio.services.subtitle_service import timeline_audio_signature
from cuvio.services.undo_manager import UndoManager


def _copy_json(value: Any) -> Any:
    """Copie profonde des données de ``to_dict`` (dict, list, tuple, valeurs)."""

    if isinstance(value, dict):
        return {key: _copy_json(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_copy_json(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_copy_json(item) for item in value)
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return deepcopy(value)


class AppController(QObject):
    projectChanged = Signal(object)
    mediaChanged = Signal(object)
    timelineChanged = Signal(object)
    dirtyChanged = Signal(bool)
    historyChanged = Signal(bool, bool, str, str)
    statusMessage = Signal(str)
    errorOccurred = Signal(str)
    lutLibraryChanged = Signal(object)

    def __init__(
        self, playback: LivePlaybackEngine, parent: QObject | None = None
    ) -> None:
        super().__init__(parent)
        self.playback = playback
        self.project_manager = ProjectManager()
        self.media_library = MediaLibrary()
        self.lut_library = LutLibraryService()
        self.export_engine = ExportEngine()
        self.autosave_manager = AutosaveManager()
        self.history = UndoManager(limit=100)
        self.project = self.project_manager.new_project()
        self.timeline_engine = TimelineEngine(
            self.project.timeline,
            transition_tolerance_us=self._transition_tolerance_us(self.project),
        )
        self.project_path: Path | None = None
        self._clipboard: list[dict[str, object]] = []
        self._properties_clipboard: dict[str, object] | None = None
        self._color_clipboard: dict[str, object] | None = None
        self._direct_edit_before: dict[str, Any] | None = None
        self._direct_edit_clip_id: str | None = None
        self._dirty = False
        self._default_image_duration_us = DEFAULT_IMAGE_DURATION_US
        # V0.22 : un whoosh (flash, glitch…) posé avec chaque transition
        self.auto_transition_sound = True
        self.playback.set_project(self.project)

        self._autosave_timer = QTimer(self)
        self._autosave_timer.setInterval(30_000)   # V0.18.12 : 45 → 30 s
        self._autosave_timer.timeout.connect(self.autosave_if_needed)
        self._autosave_timer.start()
        diagnostic_project_snapshot(self.project, "controller_initialized")

    @staticmethod
    def _transition_tolerance_us(project: Project) -> int:
        fps_n = max(1, int(project.settings.fps_numerator))
        fps_d = max(1, int(project.settings.fps_denominator))
        return max(1, round(500_000 * fps_d / fps_n))

    @property
    def dirty(self) -> bool:
        return self._dirty

    @property
    def clipboard_has_clips(self) -> bool:
        return bool(self._clipboard)

    def new_project(self) -> None:
        self.project = self.project_manager.new_project()
        self.project_path = None
        self._clipboard.clear()
        self._properties_clipboard = None
        self._color_clipboard = None
        self.history.clear()
        self._attach_project()
        self._set_dirty(False)
        self._emit_full_project()
        self._emit_history()
        self.statusMessage.emit("Nouveau projet créé.")

    def open_project(self, source: str | Path) -> None:
        try:
            project = self.project_manager.load(source)
        except CuvioError as exc:
            self.errorOccurred.emit(str(exc))
            return
        self.project = project
        self.project_path = Path(source).expanduser().resolve()
        self._remember_recent(self.project_path)
        self._clipboard.clear()
        self._properties_clipboard = None
        self._color_clipboard = None
        self.history.clear()
        self._attach_project()
        self._set_dirty(False)
        self._emit_full_project()
        self._emit_history()
        missing_count = sum(not media.is_online for media in project.media.values())
        self.ensure_media_fingerprints()        # V0.14.3 : projets d'avant
        missing_luts = sum(
            bool(clip.lut_path) and not Path(clip.lut_path).is_file()
            for clip in project.timeline.clips
        )
        missing_packages = sorted({
            transition.kind
            for transition in project.timeline.transitions
            if transition.kind.startswith("package_")
            and transition_package(transition.kind) is None
        })
        if missing_count or missing_luts or missing_packages:
            details = []
            if missing_count:
                details.append(f"{missing_count} média(s) manquant(s)")
            if missing_luts:
                details.append(f"{missing_luts} LUT manquante(s), temporairement ignorée(s)")
            if missing_packages:
                details.append(
                    f"{len(missing_packages)} transition(s) V2 manquante(s), "
                    "remplacée(s) temporairement par une coupe franche"
                )
            self.statusMessage.emit(
                "Projet ouvert avec " + " et ".join(details) + "."
            )
        else:
            self.statusMessage.emit("Projet ouvert.")

    def save_project(self, destination: str | Path | None = None) -> Path | None:
        target = Path(destination).expanduser() if destination else self.project_path
        if target is None:
            return None
        try:
            self.project_path = self.project_manager.save(self.project, target)
        except CuvioError as exc:
            self.errorOccurred.emit(str(exc))
            return None
        self.autosave_manager.remove(self.project.id)
        self._set_dirty(False)
        self.projectChanged.emit(self.project)
        self.statusMessage.emit(f"Projet enregistré : {self.project_path.name}")
        self._remember_recent(self.project_path)
        diagnostic_log("project_saved", path=str(self.project_path))
        diagnostic_project_snapshot(self.project, "project_saved")
        return self.project_path

    def remove_media(self, media_ids: list[str]) -> int:
        """V0.13.11 : retire des médias de la bibliothèque (Suppr dans l'onglet
        Médias), un seul Ctrl+Z. Un média utilisé dans le montage reste : il faut
        d'abord en retirer les clips."""

        wanted = [str(item) for item in dict.fromkeys(media_ids) if str(item) in self.project.media]
        if not wanted:
            return 0
        used = {clip.media_id for clip in self.project.timeline.clips}
        blocked = [item for item in wanted if item in used]
        removable = [item for item in wanted if item not in used]
        if blocked:
            names = ", ".join(self.project.media[item].filename for item in blocked[:3])
            more = f" (+{len(blocked) - 3})" if len(blocked) > 3 else ""
            self.errorOccurred.emit(
                f"Média utilisé dans le montage : {names}{more}. "
                "Retire d'abord ses clips de la timeline."
            )
        if not removable:
            return 0
        before = self._snapshot()
        for item in removable:
            self.project.media.pop(item, None)
        self.project.touch()
        self._record_history("Suppression de médias", before)
        self._mark_dirty()
        self.mediaChanged.emit(self.project.media)
        self.projectChanged.emit(self.project)
        self.statusMessage.emit(f"{len(removable)} média(s) retiré(s) de la bibliothèque.")
        diagnostic_log("media_removed", count=len(removable))
        return len(removable)

    def import_media(self, paths: list[str]) -> None:
        before = self._snapshot()
        imported = 0
        duplicates = 0
        errors: list[str] = []
        for path in paths:
            try:
                _, created = self.media_library.import_file(self.project, path)
                if created:
                    imported += 1
                else:
                    duplicates += 1
            except CuvioError as exc:
                errors.append(str(exc))
        self._report_import(before, imported, duplicates, errors)

    def commit_import(self, assets, duplicates: int, errors: list[str]) -> None:
        """Une seule étape d’annulation. Le montage a pu changer pendant la lecture."""
        before = self._snapshot()
        known = {m.source_path.casefold() for m in self.project.media.values()}
        imported = 0
        for asset in assets:
            key = asset.source_path.casefold()
            if key in known or asset.id in self.project.media:
                duplicates += 1
                continue
            self.project.media[asset.id] = asset
            known.add(key)
            imported += 1
        if imported:
            self.project.touch()
        self._report_import(before, imported, duplicates, errors)

    def _report_import(self, before, imported: int, duplicates: int, errors: list[str]) -> None:
        if imported:
            self._record_history("Import de médias", before)
            self._mark_dirty()
            self.mediaChanged.emit(self.project.media)
            self.projectChanged.emit(self.project)
            diagnostic_project_snapshot(self.project, "media_imported")
        parts: list[str] = []
        if imported:
            parts.append(f"{imported} média(s) importé(s)")
        if duplicates:
            parts.append(f"{duplicates} déjà présent(s)")
        if parts:
            self.statusMessage.emit(" • ".join(parts))
        if errors:
            self.errorOccurred.emit("\n\n".join(errors))
            diagnostic_log("media_import_error", level="ERROR", errors=errors)

    # -- V0.14.3 : médias manquants ------------------------------------------------

    def missing_media_ids(self) -> list[str]:
        return [media.id for media in self.project.media.values() if not media.is_online]

    def ensure_media_fingerprints(self) -> int:
        """Projets d'avant la V0.14.3 : calcule l'empreinte des médias en ligne qui
        n'en ont pas (2 Mo lus par fichier). Renvoie le nombre calculé."""

        from cuvio.services.media_relink import media_fingerprint

        count = 0
        for media in self.project.media.values():
            if media.fingerprint or not media.is_online:
                continue
            media.fingerprint = media_fingerprint(media.source_path)
            if media.fingerprint:
                count += 1
        return count

    def apply_media_paths(self, mapping: dict[str, str], *, label: str = "Médias retrouvés") -> int:
        """Nouveaux chemins pour des médias (une seule étape d'annulation)."""

        changes = {
            media_id: str(Path(path).expanduser().resolve())
            for media_id, path in mapping.items()
            if media_id in self.project.media and Path(path).is_file()
        }
        if not changes:
            return 0
        from cuvio.services.media_relink import media_fingerprint

        before = self._snapshot()
        for media_id, path in changes.items():
            media = self.project.media[media_id]
            media.source_path = path
            media.filename = Path(path).name
            media.relative_path = None
            if self.project_path is not None:
                try:
                    media.relative_path = os.path.relpath(path, self.project_path.parent)
                except ValueError:
                    media.relative_path = None
            if not media.fingerprint:
                media.fingerprint = media_fingerprint(path)
        self.project.touch()
        self._record_history(label, before)
        self._mark_dirty()
        self.mediaChanged.emit(self.project.media)
        self.timelineChanged.emit(self.project.timeline)
        self.projectChanged.emit(self.project)
        self.playback.refresh_timeline()
        diagnostic_log("media_paths_applied", label=label, count=len(changes))
        return len(changes)

    def _report_relink(self, report) -> None:
        if report.found:
            self.apply_media_paths(report.found)
            self.statusMessage.emit(report.summary)
        else:
            self.errorOccurred.emit(
                report.summary if (report.different or report.not_found)
                else "Aucun média manquant à retrouver.")

    def relink_media_folder(self, folder: str | Path, media_ids=None):
        """Retrouve d'un coup les médias manquants dans un dossier."""

        from cuvio.services.media_relink import find_media_in_folder

        report = find_media_in_folder(self.project, folder, media_ids)
        self._report_relink(report)
        return report

    def relink_media(self, media_id: str, new_path: str | Path):
        """Un média retrouvé à la main ; ses voisins manquants suivent."""

        from cuvio.services.media_relink import relink_single

        report = relink_single(self.project, media_id, new_path)
        self._report_relink(report)
        return report

    # -- V0.14.5 : projets récents et exemple -------------------------------------------

    recentProjectsChanged = Signal()

    def _remember_recent(self, path) -> None:
        try:
            from cuvio.services.recent_projects import remember_project

            remember_project(path)
            self.recentProjectsChanged.emit()
        except Exception as exc:  # noqa: BLE001 - jamais bloquant
            diagnostic_log("recent_project_failed", level="WARNING", error=str(exc))

    def open_example_project(self) -> bool:
        """Nouveau projet « Short 9:16 » avec la vidéo d'exemple déjà sur la
        timeline : de quoi essayer couper, silences, sous-titres et export."""

        from cuvio.services.examples import example_video

        video = example_video()
        if video is None:
            self.errorOccurred.emit(
                "La vidéo d’exemple est introuvable (dossier « exemples » de Cuvio).")
            return False
        if not self.new_project_from_template("short"):
            return False
        settings = self.project.settings.to_dict()
        try:
            asset, _created = self.media_library.import_file(self.project, video)
        except CuvioError as exc:
            self.errorOccurred.emit(str(exc))
            return False
        # Le premier média importé imposerait son format : on garde celui du modèle.
        from cuvio.core.models.project import ProjectSettings

        self.project.settings = ProjectSettings.from_dict(settings)
        self.project.name = "Exemple Cuvio"
        self.timeline_engine.set_timeline(
            self.project.timeline,
            transition_tolerance_us=self._transition_tolerance_us(self.project),
        )
        self.add_media_at(asset.id, 0)
        clip = self.project.timeline.clips[0] if self.project.timeline.clips else None
        if clip is not None:
            self.fit_clip_to_frame(clip.id, fill=True)
        # L'exemple est un point de départ, pas une suite de modifications.
        self.history.clear()
        self._emit_history()
        self._set_dirty(False)
        self._emit_full_project()
        self.playback.refresh_timeline()
        self.statusMessage.emit(
            "Exemple ouvert : essaie C pour couper, l’onglet IA pour enlever les silences "
            "ou sous-titrer, Ctrl+E pour exporter.")
        diagnostic_log("example_project_opened", media=str(video))
        return True

    # -- V0.14.4 : modèles de projet ---------------------------------------------------

    def new_project_from_template(self, key: str) -> bool:
        from cuvio.services.project_templates import apply_template, template

        chosen = template(key)
        if chosen is None:
            self.errorOccurred.emit("Ce modèle de projet n’existe pas.")
            return False
        self.new_project()
        apply_template(self.project, chosen)
        self._emit_full_project()
        self.playback.refresh_timeline()
        self.statusMessage.emit(
            f"Nouveau projet « {chosen.label} » : {chosen.width}×{chosen.height}, "
            f"{chosen.fps_numerator / chosen.fps_denominator:g} i/s.")
        diagnostic_log("project_template_applied", template=chosen.key)
        return True

    # -- V0.14.4 : Mes styles ------------------------------------------------------------

    def capture_style_bundle(self, name: str, *, title_id: str | None = None,
                             clip_id: str | None = None) -> dict:
        from cuvio.services.my_styles import capture_bundle

        title = next((t for t in self.project.timeline.title_clips if t.id == title_id), None) \
            if title_id else None
        clip = self._clip(clip_id) if clip_id else None
        return capture_bundle(self.project, name, title=title, clip=clip)

    def apply_style_bundle(self, bundle: dict, *, title_ids=None, clip_ids=None) -> dict[str, int]:
        """Réapplique un style enregistré au projet, en une seule étape d'annulation."""

        from cuvio.services.my_styles import apply_bundle

        before = self._snapshot()
        touched = apply_bundle(self.project, bundle, title_ids=title_ids, clip_ids=clip_ids)
        name = str(bundle.get("name", "style"))
        parts = []
        if touched["subtitles"]:
            parts.append("sous-titres")
        if touched["titles"]:
            parts.append(f"{touched['titles']} titre(s)")
        if touched["effects"]:
            parts.append(f"effets sur {touched['effects']} clip(s)")
        if touched["voice"]:
            parts.append(f"voix propre sur {touched['voice']} clip(s)")
        self._timeline_mutated(
            f"Style « {name} » appliqué : " + (", ".join(parts) if parts else "rien à changer") + ".",
            history_label=f"Style « {name} »",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )
        return touched

    # -- V0.14.4 : marqueurs ---------------------------------------------------------------

    def _marker(self, marker_id: str):
        return next((m for m in self.project.markers if m.id == str(marker_id)), None)

    def marker_at(self, time_us: int, tolerance_us: int | None = None):
        """Le marqueur sous ``time_us`` (à une demi-image près), ou None."""

        if tolerance_us is None:
            tolerance_us = max(1, frame_duration_us(
                self.project.settings.fps_numerator, self.project.settings.fps_denominator) // 2)
        position = int(time_us)
        return next((m for m in self.project.markers if abs(int(m.time_us) - position) <= tolerance_us), None)

    def add_marker(self, time_us: int | None = None, name: str = ""):
        """Pose un marqueur à la tête (ou le renomme s'il y en a déjà un là)."""

        from cuvio.core.models.marker import MARKER_COLORS, Marker

        position = int(self.playback.timeline_position_us if time_us is None else time_us)
        position = self._snap_project_frame(max(0, position))
        existing = self.marker_at(position)
        before = self._snapshot()
        if existing is not None:
            if name and existing.name != name:
                existing.name = str(name)
                self._timeline_mutated("Marqueur renommé.", history_label="Marqueur renommé",
                                       before=before, seek_position=position)
            return existing
        marker = Marker(time_us=position, name=str(name),
                        color=MARKER_COLORS[len(self.project.markers) % len(MARKER_COLORS)])
        self.project.markers.append(marker)
        self._timeline_mutated("Marqueur ajouté (M).", history_label="Marqueur",
                               before=before, seek_position=position)
        return marker

    def rename_marker(self, marker_id: str, name: str) -> bool:
        marker = self._marker(marker_id)
        if marker is None or marker.name == str(name):
            return False
        before = self._snapshot()
        marker.name = str(name)
        self._timeline_mutated("Marqueur renommé.", history_label="Marqueur renommé",
                               before=before, seek_position=self.playback.timeline_position_us)
        return True

    def move_marker(self, marker_id: str, time_us: int) -> bool:
        marker = self._marker(marker_id)
        if marker is None:
            return False
        position = self._snap_project_frame(max(0, int(time_us)))
        if position == int(marker.time_us):
            return False
        before = self._snapshot()
        marker.time_us = position
        self._timeline_mutated("Marqueur déplacé.", history_label="Marqueur déplacé",
                               before=before, seek_position=self.playback.timeline_position_us)
        return True

    def remove_marker(self, marker_id: str | None = None) -> bool:
        """Retire le marqueur donné, sinon celui sous la tête de lecture."""

        marker = self._marker(marker_id) if marker_id else self.marker_at(
            int(self.playback.timeline_position_us))
        if marker is None:
            self.errorOccurred.emit("Aucun marqueur sous la tête de lecture.")
            return False
        before = self._snapshot()
        self.project.markers = [m for m in self.project.markers if m.id != marker.id]
        self._timeline_mutated("Marqueur supprimé.", history_label="Marqueur supprimé",
                               before=before, seek_position=self.playback.timeline_position_us)
        return True

    def go_to_marker(self, direction: int) -> int | None:
        from cuvio.core.models.marker import sorted_markers

        here = int(self.playback.timeline_position_us)
        frame = frame_duration_us(self.project.settings.fps_numerator, self.project.settings.fps_denominator)
        tolerance = max(1, frame // 2)
        times = [int(m.time_us) for m in sorted_markers(self.project.markers)]
        if direction < 0:
            candidates = [t for t in times if t < here - tolerance]
            target = candidates[-1] if candidates else None
        else:
            candidates = [t for t in times if t > here + tolerance]
            target = candidates[0] if candidates else None
        if target is None:
            return None
        self.playback.pause()
        self.playback.seek_timeline(target)
        return target

    def youtube_chapters_text(self):
        from cuvio.services.youtube_chapters import youtube_chapters

        return youtube_chapters(self.project)

    # -- V0.14.6 : plusieurs séquences par projet ------------------------------------

    def sequence_list(self) -> list[tuple[str, str]]:
        return [(slot.id, slot.name) for slot in self.project.sequences]

    @property
    def active_sequence_id(self) -> str:
        return self.project.active_sequence_id

    def _show_active_sequence(self, playhead_us: int = 0) -> None:
        self._attach_project()
        self._emit_full_project()
        target = min(max(0, int(playhead_us)), self.project.timeline.duration_us)
        if target:
            self.playback.seek_timeline(target)

    def activate_sequence(self, sequence_id: str) -> bool:
        """Ouvre une séquence dans la timeline (pas une étape d'annulation)."""

        target = self.project.sequence(sequence_id)
        if target is None or target.is_open:
            return False
        self.playback.pause()
        playhead = int(target.playhead_us)
        if not self.project.activate_sequence(
                sequence_id, playhead_us=int(self.playback.timeline_position_us)):
            return False
        self._show_active_sequence(playhead)
        self.statusMessage.emit(f"Séquence « {target.name} » ouverte.")
        diagnostic_log("sequence_activated", sequence=target.name,
                       count=len(self.project.sequences))
        return True

    def new_sequence(self, name: str | None = None) -> str:
        """Ajoute une séquence vide et l'ouvre (une étape d'annulation)."""

        from cuvio.core.models.project import Project as _Project
        from cuvio.core.models.sequence import SequenceSlot, unique_sequence_name

        before = self._snapshot()
        blank = _Project()
        blank.settings.format_auto = True
        names = [slot.name for slot in self.project.sequences]
        slot = SequenceSlot(
            name=unique_sequence_name(names, (name or "").strip() or "Séquence"),
            data=blank.capture_sequence(),
        )
        self.project.sequences.append(slot)
        self.playback.pause()
        self.project.activate_sequence(slot.id, playhead_us=int(self.playback.timeline_position_us))
        self._show_active_sequence(0)
        self.project.touch()
        self._record_history("Nouvelle séquence", before)
        self._mark_dirty()
        self.statusMessage.emit(
            f"« {slot.name} » créée : le premier clip vidéo posé fixera son format.")
        return slot.id

    # -- V0.23 : échange avec Premiere Pro / DaVinci Resolve --------------------------------

    def export_interchange(self, path: str, target: str = "premiere"):
        """Séquence ouverte → XML FCP 7 (Premiere / Resolve). Renvoie le compte rendu."""

        from cuvio.services.interchange import export_xmeml

        slot = self.project.sequence(self.project.active_sequence_id)
        name = slot.name if slot is not None else None
        try:
            report = export_xmeml(self.project, path, target=target, name=name)
        except (OSError, ValueError) as exc:
            self.errorOccurred.emit(f"Export XML impossible : {exc}")
            return None
        app = "DaVinci Resolve" if target == "resolve" else "Premiere Pro"
        extra = (" Non exporté : " + " ; ".join(report.skipped) + ".") if report.skipped else ""
        self.statusMessage.emit(
            f"Montage exporté pour {app} : {report.clips} plan(s), {report.audio} son(s), "
            f"{report.transitions} transition(s).{extra}")
        diagnostic_log("interchange_export", target=target, clips=report.clips,
                       audio=report.audio, transitions=report.transitions)
        return report

    def import_interchange(self, path: str, sequence: str | None = None) -> dict | None:
        """XML Premiere / Resolve / FCPXML, ou projet Premiere (.prproj, V0.23.1) →
        nouvelle séquence (une étape d'annulation). V0.23.2 : tout ou rien — une
        erreur pendant l'import remet le projet comme avant."""

        safe = self._snapshot()
        try:
            return self._import_interchange(path, sequence)
        except (TimelineError, ValueError, TypeError, KeyError) as exc:
            diagnostic_log("interchange_import_failed", level="WARNING",
                           error=str(exc)[:300], suffix=Path(str(path)).suffix.lower())
            try:
                self._restore_snapshot(safe)
            except Exception:  # noqa: BLE001 - on garde l'erreur d'origine
                pass
            self.errorOccurred.emit(f"Import impossible : {exc}")
            return None

    def _import_interchange(self, path: str, sequence: str | None = None) -> dict | None:
        from cuvio.core.models.project import Project as _Project
        from cuvio.core.models.sequence import SequenceSlot, unique_sequence_name
        from cuvio.services import interchange

        try:
            imported = interchange.read_timeline(path, sequence)
        except (OSError, interchange.InterchangeError) as exc:
            self.errorOccurred.emit(str(exc))
            return None
        if not imported.clips:
            self.errorOccurred.emit("Ce montage ne contient aucun plan.")
            return None
        before = self._snapshot()
        media_by_path: dict[str, object] = {}
        missing: list[str] = []
        created_media = False
        for source in dict.fromkeys(c.path for c in imported.clips):
            found = interchange.find_media_file(source, path)
            if found is not None:
                try:
                    media, created = self.media_library.import_file(self.project, found)
                    media_by_path[source] = media
                    created_media = created_media or created
                    continue
                except CuvioError:
                    pass
            known = next((m for m in self.project.media.values()
                          if m.source_path.casefold() == str(source).casefold()), None)
            if known is None:
                known = interchange.offline_asset(source, imported.files.get(source, {}))
                self.project.media[known.id] = known
                created_media = True
            media_by_path[source] = known
            missing.append(known.filename)
        blank = _Project()
        names = [slot.name for slot in self.project.sequences]
        slot = SequenceSlot(name=unique_sequence_name(names, imported.name[:80] or "Import"),
                            data=blank.capture_sequence())
        self.project.sequences.append(slot)
        self.playback.pause()
        self.project.activate_sequence(slot.id, playhead_us=int(self.playback.timeline_position_us))
        settings = self.project.settings
        settings.format_auto = False
        settings.width, settings.height = int(imported.width), int(imported.height)
        settings.fps_numerator, settings.fps_denominator = (int(imported.fps[0]),
                                                            int(imported.fps[1]))
        placed, notes = interchange.build_timeline(self.project, imported, media_by_path)
        self.timeline_engine.set_timeline(
            self.project.timeline, transition_tolerance_us=self._transition_tolerance_us(self.project))
        # fondus : sur la coupe au milieu de chaque transition
        frame = frame_duration_us(settings.fps_numerator, settings.fps_denominator)
        transitions = 0
        for track_number, start, end in imported.transitions:
            from cuvio.core.models.timeline import video_track_id as _vid

            track = _vid(track_number)
            middle = (start + end) // 2
            on_track = sorted((c for c in self.project.timeline.clips if c.track == track),
                              key=lambda c: c.timeline_start_us)
            pair = next(((a, b) for a, b in zip(on_track, on_track[1:])
                         if abs(a.timeline_end_us - b.timeline_start_us) <= frame
                         and abs(a.timeline_end_us - middle) <= max(frame * 2, (end - start) // 2)),
                        None)
            if pair is None:
                continue
            try:
                self.timeline_engine.add_transition(
                    self.project, "crossfade", pair[0].id, pair[1].id,
                    max(frame * 2, int(end - start)), alignment="center")
                transitions += 1
            except TimelineError:
                continue
        self._show_active_sequence(0)
        if created_media:
            self.mediaChanged.emit(self.project.media)
        self.project.touch()
        self._record_history("Import d’un montage XML", before)
        self._mark_dirty()
        app = {"premiere": "Premiere Pro", "resolve": "DaVinci Resolve"}.get(
            imported.source_app, "XML")
        message = (f"Montage « {slot.name} » importé ({app}) : {placed} plan(s), "
                   f"{transitions} transition(s).")
        if missing:
            message += (f" {len(missing)} média(s) introuvable(s) : Fichier > Retrouver les "
                        "médias manquants.")
        if notes:
            message += " " + " ; ".join(notes) + "."
        self.statusMessage.emit(message)
        diagnostic_log("interchange_import", source_app=imported.source_app, clips=placed,
                       transitions=transitions, missing=len(missing))
        return {"sequence_id": slot.id, "clips": placed, "transitions": transitions,
                "missing": missing, "notes": notes, "source_app": imported.source_app}

    # -- V0.23 : best of et recadrage automatique ------------------------------------------

    def make_highlight_sequence(self, remove_ranges: list[tuple[int, int]], name: str,
                                format_key: str | None = None, *, extra=None,
                                history_label: str = "Best of") -> str | None:
        """Copie de la séquence ouverte, sans les passages ``remove_ranges`` (et au
        format voulu) : une seule étape d'annulation, l'original reste intact."""

        from cuvio.core.models.sequence import SequenceSlot, unique_sequence_name

        source = self.project.sequence(self.project.active_sequence_id)
        if source is None:
            return None
        before = self._snapshot()
        payload = self.project.capture_sequence()
        names = [slot.name for slot in self.project.sequences]
        slot = SequenceSlot(name=unique_sequence_name(names, name[:80] or "Best of"),
                            data=_copy_json(payload or {}))
        index = self.project.sequences.index(source)
        self.project.sequences.insert(index + 1, slot)
        self.playback.pause()
        self.project.activate_sequence(slot.id, playhead_us=int(self.playback.timeline_position_us))
        self.timeline_engine.set_timeline(
            self.project.timeline, transition_tolerance_us=self._transition_tolerance_us(self.project))
        settings = self.project.settings
        frame = frame_duration_us(settings.fps_numerator, settings.fps_denominator)
        near = max(self.timeline_engine.MIN_CLIP_DURATION_US, frame * 3)
        edges = sorted({e for c in self.project.timeline.clips
                        for e in (c.timeline_start_us, c.timeline_end_us)})

        def snap(point: int) -> int:
            close = [e for e in edges if 0 < abs(e - point) <= near]
            best = min(close, key=lambda e: abs(e - point)) if close else point
            return int(round(round(best / frame) * frame))

        fixed = [(max(0, snap(a)), snap(b)) for a, b in remove_ranges]
        fixed = [(a, b) for a, b in fixed if b > a]
        try:
            if fixed:
                inner_before = self._snapshot()
                self.timeline_engine.remove_time_ranges(fixed)
                self._follow_edit_with_subtitles(inner_before, "Best of")
            if format_key:
                size = self._sequence_size_for(format_key)
                if size is not None:
                    self._fill_frame(size)
            if extra is not None:
                # V1.12.0 : le style copié termine le travail dans la même étape
                extra()
        except TimelineError as exc:
            self._restore_snapshot(before)
            self.errorOccurred.emit(f"{history_label} impossible : {exc}")
            return None
        self._show_active_sequence(0)
        self.project.touch()
        self._record_history(history_label, before)
        self._mark_dirty()
        self.statusMessage.emit(
            f"« {slot.name} » créée ({self.project.timeline.duration_us / 1e6:.0f} s) : "
            "l'original est intact.")
        return slot.id

    # V1.12.0 : carte d'ennui et style copié (voir controllers/attention_style.py)
    def apply_attention_fixes(self, zones: list, all_zones: list | None = None) -> dict:
        from cuvio.controllers.attention_style import apply_attention_fixes

        return apply_attention_fixes(self, zones, all_zones)

    def make_styled_sequence(self, plan, name: str) -> dict | None:
        from cuvio.controllers.attention_style import make_styled_sequence

        return make_styled_sequence(self, plan, name)

    def _fill_frame(self, size: tuple[int, int]) -> int:
        """Format de séquence + chaque plan remplit le cadre (sans étape d'annulation)."""

        settings = self.project.settings
        settings.format_auto = False
        settings.width, settings.height = size
        framed = 0
        for clip in list(self.project.timeline.clips):
            media = self.project.media.get(clip.media_id)
            if (media is None or not media.has_video or media.width <= 0 or media.height <= 0
                    or not self.project.timeline.is_video_track(clip.track)):
                continue
            cropped_width, cropped_height = cropped_media_size(
                media.width, media.height, clip.crop_left_percent, clip.crop_right_percent,
                clip.crop_top_percent, clip.crop_bottom_percent)
            scale = fit_fill_scale_percent(cropped_width, cropped_height, settings.width,
                                           settings.height, fill=True)
            self.timeline_engine.set_clip_transform(
                clip.id, position_x=0.0, position_y=0.0, scale_percent=scale)
            framed += 1
        return framed

    def reframe_sequence_copy(self, format_key: str, name: str | None = None) -> str | None:
        """Copie de la séquence au nouveau format, chaque plan rempli (le suivi du
        sujet s'applique ensuite avec ``apply_auto_reframe``)."""

        from cuvio.core.models.sequence import SequenceSlot, unique_sequence_name

        size = self._sequence_size_for(format_key)
        source = self.project.sequence(self.project.active_sequence_id)
        if size is None or source is None:
            self.errorOccurred.emit("Ce format n’est pas reconnu.")
            return None
        before = self._snapshot()
        payload = self.project.capture_sequence()
        names = [slot.name for slot in self.project.sequences]
        slot = SequenceSlot(
            name=unique_sequence_name(names, name or f"{source.name} — {format_key}"),
            data=_copy_json(payload or {}))
        index = self.project.sequences.index(source)
        self.project.sequences.insert(index + 1, slot)
        self.playback.pause()
        self.project.activate_sequence(slot.id, playhead_us=int(self.playback.timeline_position_us))
        self.timeline_engine.set_timeline(
            self.project.timeline, transition_tolerance_us=self._transition_tolerance_us(self.project))
        try:
            self._fill_frame(size)
        except (TimelineError, TypeError) as exc:
            self._restore_snapshot(before)
            self.errorOccurred.emit(str(exc))
            return None
        self._show_active_sequence(0)
        self.project.touch()
        self._record_history(f"Version {format_key}", before)
        self._mark_dirty()
        return slot.id

    def apply_auto_reframe(self, framings: list) -> int:
        """Chaque plan suit son sujet (images-clés de position) : une étape d'annulation."""

        if not framings:
            return 0
        before = self._snapshot()
        applied = 0
        for framing in framings:
            clip = self._clip(framing.clip_id)
            if clip is None or not framing.points:
                continue
            try:
                for name in ("position_x", "position_y", "scale_percent"):
                    self.timeline_engine.clear_property_keyframes(clip.id, name)
                if clip.transform_keyframes:
                    self.timeline_engine.clear_transform_keyframes(clip.id)
                clip.auto_reframe = False
                first = framing.points[0]
                self.timeline_engine.set_clip_transform(
                    clip.id, position_x=float(first[1]), position_y=float(first[2]),
                    scale_percent=float(framing.scale_percent))
                if len(framing.points) > 1:
                    for time_us, x, y in framing.points:
                        for prop, value in (("position_x", x), ("position_y", y)):
                            self.timeline_engine.set_property_keyframe(
                                clip.id, prop, int(time_us), float(value), "linear")
                # V0.23.2 : scène entière plus étroite que le cadre → fond flou du plan
                if getattr(framing, "blur", False) and not any(
                        e.kind == "fond_flou" for e in clip.effects):
                    from cuvio.core.clip_effects import ClipEffect

                    clip.effects.insert(0, ClipEffect.create("fond_flou"))
                applied += 1
            except (TimelineError, TypeError, ValueError):
                continue
        if not applied:
            return 0
        self._timeline_mutated(
            f"Recadrage automatique : {applied} plan(s) suivent leur sujet. Ctrl+Z pour annuler.",
            history_label="Recadrage automatique", before=before)
        diagnostic_log("auto_reframe_applied", clips=applied)
        return applied

    # -- V0.19.0 : multicam ------------------------------------------------------------------

    def create_multicam_sequence(self, sync_angles: list, *, audio_ids: list[str],
                                 main_audio_id: str | None = None, preferred: int = 0,
                                 name: str = "Multicam", virtual_people=None) -> str | None:
        """Nouvelle séquence multicam (une étape d'annulation) : un angle par caméra
        calée (``services.multicam.AngleSync``, départs normalisés), le plan préféré
        sur V1, le(s) micro(s) choisi(s) en continu sur A1, A2…"""

        from cuvio.core.models.project import Project as _Project
        from cuvio.core.models.sequence import SequenceSlot, unique_sequence_name
        from cuvio.services import multicam_edit
        from cuvio.services.media_library import adopt_media_format

        videos = [a for a in sync_angles if a.media_id in self.project.media
                  and self.project.media[a.media_id].has_video
                  and not self.project.media[a.media_id].is_image]
        if not videos:
            self.errorOccurred.emit("Choisis au moins une vidéo pour la séquence multicam.")
            return None
        before = self._snapshot()
        blank = _Project()
        blank.settings.format_auto = True
        names = [slot.name for slot in self.project.sequences]
        slot = SequenceSlot(name=unique_sequence_name(names, name), data=blank.capture_sequence())
        self.project.sequences.append(slot)
        self.playback.pause()
        self.project.activate_sequence(slot.id, playhead_us=int(self.playback.timeline_position_us))
        first = self.project.media[videos[max(0, min(len(videos) - 1, preferred))].media_id]
        adopt_media_format(self.project, first)
        self.project.settings.format_auto = False
        try:
            if virtual_people is not None:
                # V0.19.6 : faux multicam (une prise, plusieurs cadrages)
                summary = multicam_edit.build_virtual(self.project, first, list(virtual_people))
            else:
                summary = multicam_edit.build(self.project, sync_angles,
                                              audio_ids=list(audio_ids),
                                              preferred=preferred, main_audio_id=main_audio_id)
        except multicam_edit.MulticamError as exc:
            self._restore_snapshot(before)
            self.errorOccurred.emit(str(exc))
            return None
        self.timeline_engine.set_timeline(
            self.project.timeline, transition_tolerance_us=self._transition_tolerance_us(self.project))
        self._show_active_sequence(0)
        self.project.touch()
        self._record_history("Séquence multicam", before)
        self._mark_dirty()
        doubtful = [a["name"] for a in self.project.timeline.multicam["angles"]
                    if a.get("method") == "debut" or (a.get("method") == "son"
                                                      and a.get("confidence", 0) < 1.6)]
        if virtual_people is not None:
            doubtful = []
        self.statusMessage.emit(
            f"« {slot.name} » : {summary['angles']} "
            + ("cadrage(s) de la même prise" if virtual_people is not None else "angle(s) calés")
            + ". Touches 1 à "
            f"{min(9, summary['angles'])} : changer d'angle à la tête de lecture."
            + (f" À vérifier : {', '.join(doubtful)}." if doubtful else ""))
        diagnostic_log("multicam_created", angles=summary["angles"], plans=summary["plans"],
                       audio=summary["son"], doubtful=doubtful,
                       virtual=virtual_people is not None,
                       offsets=[{k: a.get(k) for k in ("name", "start_us", "confidence", "method")}
                                for a in self.project.timeline.multicam["angles"]])
        return slot.id

    def multicam_switch(self, clip_ids: list[str], angle: int) -> int:
        """Les plans choisis passent sur l'angle ``angle`` (0 = Angle 1). Un Ctrl+Z."""

        from cuvio.services import multicam_edit

        timeline = self.project.timeline
        clips = [c for c in timeline.clips if c.id in set(clip_ids) and c.multicam_angle >= 0]
        if not clips:
            self.errorOccurred.emit("Choisis un plan de la séquence multicam (piste V1).")
            return 0
        before = self._snapshot()
        try:
            for clip in clips:
                multicam_edit.switch_clip(timeline, clip, int(angle))
        except multicam_edit.MulticamError as exc:
            self._restore_snapshot(before)
            self.errorOccurred.emit(str(exc))
            return 0
        label = multicam_edit.angles(timeline)[int(angle)]["label"]
        self._timeline_mutated(f"{len(clips)} plan(s) sur {label}.",
                               history_label="Changer d'angle", before=before)
        return len(clips)

    def multicam_cut(self, position_us: int, angle: int) -> bool:
        """Coupe le plan de V1 à ``position_us`` et passe la suite sur ``angle``."""

        return self.multicam_apply_cuts([(int(position_us), int(angle))]) > 0

    def multicam_apply_cuts(self, cuts: list[tuple[int, int]]) -> int:
        """Changements d'angle notés en lecture (touches 1-9), appliqués ensemble :
        à chaque temps, le plan de V1 est coupé et la suite passe sur l'angle.
        Une seule étape d'annulation. Renvoie le nombre de changements faits."""

        from cuvio.services import multicam_edit

        timeline = self.project.timeline
        if not multicam_edit.is_multicam(timeline) or not cuts:
            return 0
        before = self._snapshot()
        done = 0
        problems: list[str] = []
        frame = max(1, int(1_000_000 * self.project.settings.fps_denominator
                           / max(1, self.project.settings.fps_numerator)))
        angle_list = multicam_edit.angles(timeline)
        for position, angle in sorted(cuts):
            position = self._snap_project_frame(position)
            # V0.19.1 : l'angle commence après ce temps (touche 1 au tout début alors
            # que la caméra 1 démarre à 0,7 s) : le changement se fait là où la
            # caméra commence à filmer, au lieu d'un refus.
            if 0 <= angle < len(angle_list):
                angle_start = multicam_edit.angle_span(angle_list[angle])[0]
                if position < angle_start:
                    snapped = self._snap_project_frame(angle_start)
                    position = snapped + (frame if snapped < angle_start else 0)
            clip = multicam_edit.clip_at(timeline, position)
            if clip is None:
                continue
            if clip.multicam_angle == angle:
                continue
            target = clip
            if position - clip.timeline_start_us >= max(2 * frame, TimelineEngine.MIN_CLIP_DURATION_US)                     and clip.timeline_end_us - position >= TimelineEngine.MIN_CLIP_DURATION_US:
                try:
                    _left, target = self.timeline_engine.split_clip(clip.id, position)
                except TimelineError as exc:
                    problems.append(str(exc))
                    continue
            elif clip.timeline_end_us - position < TimelineEngine.MIN_CLIP_DURATION_US:
                continue
            angle_list = multicam_edit.angles(timeline)
            # l'angle s'arrête avant la fin du plan : la fin reste sur l'angle actuel
            if 0 <= angle < len(angle_list):
                _lo, angle_end = multicam_edit.angle_span(angle_list[angle])
                angle_end = self._snap_project_frame(angle_end) - (
                    frame if self._snap_project_frame(angle_end) > angle_end else 0)
                if position + TimelineEngine.MIN_CLIP_DURATION_US <= angle_end \
                        < target.timeline_end_us - TimelineEngine.MIN_CLIP_DURATION_US:
                    try:
                        target, _rest = self.timeline_engine.split_clip(target.id, angle_end)
                    except TimelineError as exc:
                        problems.append(str(exc))
                        continue
            try:
                multicam_edit.switch_clip(timeline, target, angle)
                done += 1
            except multicam_edit.MulticamError as exc:
                problems.append(str(exc))
        # deux plans voisins du même angle, continus : on les ressoude
        self._merge_same_angle_neighbours()
        if not done:
            if not self._same_project_state(before, self._snapshot()):
                self._restore_snapshot(before)
            if problems:
                self.errorOccurred.emit(problems[0])
            return 0
        self._timeline_mutated(
            f"{done} changement(s) d'angle." + (f" {problems[0]}" if problems else ""),
            history_label="Changer d'angle", before=before)
        diagnostic_log("multicam_cuts", count=done, problems=problems[:3])
        return done

    def _multicam_window_us(self, window) -> tuple[int, int] | None:
        """V0.19.4 : (début, fin) µs à garder si la séquence ne contient que des plans
        multicam et leur son (sinon on ne décale rien)."""

        from cuvio.core.models.timeline import AUDIO_TRACK_FIRST

        if not window:
            return None
        lo = self._snap_project_frame(int(round(float(window[0]) * 1e6)))
        hi = self._snap_project_frame(int(round(float(window[1]) * 1e6)))
        if hi - lo < 2 * TimelineEngine.MIN_CLIP_DURATION_US:
            return None
        for clip in self.project.timeline.clips:
            owned = (clip.track == 0 and clip.multicam_angle >= 0) or clip.track == AUDIO_TRACK_FIRST
            if not owned or float(getattr(clip, "speed", 1.0) or 1.0) != 1.0:
                return None
        return lo, hi

    def multicam_apply_plan(self, segments: list[tuple[int, int, int]], *,
                            label: str = "Montage multicam automatique",
                            message: str = "", window=None) -> int:
        """V0.19.1 : remplace les plans de V1 de la séquence multicam par
        ``segments`` [(début µs, fin µs, angle)] (montage automatique). Une seule
        étape d'annulation. Renvoie le nombre de plans posés.

        V0.19.4 : ``window`` (début, fin en secondes) = la partie où il y a du son :
        la séquence est raccourcie à cette partie (intro vide et silence de fin
        retirés, caméras et son décalés ensemble)."""
        from uuid import uuid4

        from cuvio.core.models.clip import TimelineClip
        from cuvio.services import multicam_edit

        timeline = self.project.timeline
        angle_list = multicam_edit.angles(timeline)
        if not multicam_edit.is_multicam(timeline) or not segments:
            self.errorOccurred.emit("Ouvre une séquence multicam (Séquence › Créer une "
                                    "séquence multicam…).")
            return 0
        before = self._snapshot()
        self.playback.pause()
        keep = self._multicam_window_us(window)
        shift = 0
        if keep is not None:
            shift, top = keep
            segments = [(max(a, shift), min(b, top), i) for a, b, i in segments
                        if min(b, top) - max(a, shift) >= TimelineEngine.MIN_CLIP_DURATION_US]
            if not segments:
                self._restore_snapshot(before)
                return 0
        removed = {c.id for c in timeline.clips if c.track == 0 and c.multicam_angle >= 0}
        timeline.clips = [c for c in timeline.clips if c.id not in removed]
        timeline.transitions = [t for t in timeline.transitions
                                if t.incoming_clip_id not in removed
                                and t.outgoing_clip_id not in removed]
        placed = 0
        for start, stop, index in sorted(segments):
            start, stop = self._snap_project_frame(int(start)), self._snap_project_frame(int(stop))
            if not 0 <= index < len(angle_list) or stop - start < TimelineEngine.MIN_CLIP_DURATION_US:
                continue
            angle = angle_list[index]
            lo, hi = multicam_edit.angle_span(angle)
            start, stop = max(start, lo), min(stop, hi)
            if stop - start < TimelineEngine.MIN_CLIP_DURATION_US:
                continue
            source_in = start - int(angle["start_us"])
            timeline.clips.append(TimelineClip(
                id=str(uuid4()), media_id=angle["media_id"], timeline_start_us=start - shift,
                source_in_us=source_in, source_out_us=source_in + (stop - start), track=0,
                muted=True, scale_percent=float(angle.get("scale_percent", 100.0)),
                position_x=float(angle.get("position_x", 0.0)),
                position_y=float(angle.get("position_y", 0.0)),
                multicam_angle=index))
            placed += 1
        if not placed:
            self._restore_snapshot(before)
            self.errorOccurred.emit("Montage automatique : aucun plan à poser.")
            return 0
        if keep is not None:
            self._multicam_shift_to(keep)
        self.timeline_engine.set_timeline(
            timeline, transition_tolerance_us=self._transition_tolerance_us(self.project))
        self._timeline_mutated(message or f"Montage multicam automatique : {placed} plans.",
                               history_label=label, before=before)
        diagnostic_log("multicam_auto_applied", plans=placed)
        return placed

    def _multicam_shift_to(self, keep: tuple[int, int]) -> None:
        """Garde [début, fin] : le son est coupé à ces limites, les caméras et le son
        sont décalés de ``début`` (les plans de V1 sont déjà posés décalés)."""

        from cuvio.core.models.timeline import AUDIO_TRACK_FIRST

        lo, hi = keep
        timeline = self.project.timeline
        kept = []
        for clip in timeline.clips:
            if clip.track != AUDIO_TRACK_FIRST:
                kept.append(clip)
                continue
            start, end = max(clip.timeline_start_us, lo), min(clip.timeline_end_us, hi)
            if end - start < TimelineEngine.MIN_CLIP_DURATION_US:
                continue
            clip.source_in_us += start - clip.timeline_start_us
            clip.source_out_us = clip.source_in_us + (end - start)
            clip.timeline_start_us = start - lo
            kept.append(clip)
        timeline.clips = kept
        info = timeline.multicam or {}
        for angle in info.get("angles", []):
            angle["start_us"] = int(angle.get("start_us", 0)) - lo
        for sound in info.get("sounds", []):
            sound["start_us"] = int(sound.get("start_us", 0)) - lo

    def multicam_set_main_audio(self, media_id: str) -> bool:
        """V0.19.3 : change le son principal (A1) de la séquence multicam, calé
        comme les caméras. Une étape d'annulation."""

        from cuvio.services import multicam_edit

        timeline = self.project.timeline
        if not multicam_edit.is_multicam(timeline):
            self.errorOccurred.emit("Ouvre une séquence multicam d'abord.")
            return False
        source = next((s for s in multicam_edit.sound_sources(timeline)
                       if s.get("media_id") == media_id), None)
        if source is None or media_id not in self.project.media:
            self.errorOccurred.emit("Ce son ne fait pas partie de la séquence multicam.")
            return False
        before = self._snapshot()
        end_us = max(multicam_edit.angle_span(a)[1] for a in multicam_edit.angles(timeline))
        if multicam_edit.place_main_audio(timeline, source, end_us) is None:
            self._restore_snapshot(before)
            self.errorOccurred.emit("Ce son est trop court pour la séquence.")
            return False
        self.timeline_engine.set_timeline(
            timeline, transition_tolerance_us=self._transition_tolerance_us(self.project))
        self._timeline_mutated(f"Son principal : {source.get('name', '')}.",
                               history_label="Son principal", before=before)
        diagnostic_log("multicam_main_audio", media=source.get("name"))
        return True

    def _merge_same_angle_neighbours(self) -> None:
        timeline = self.project.timeline
        main = sorted((c for c in timeline.clips if c.track == 0 and c.multicam_angle >= 0),
                      key=lambda c: c.timeline_start_us)
        removed: set[str] = set()
        previous = None
        for clip in main:
            if (previous is not None and previous.multicam_angle == clip.multicam_angle
                    and previous.media_id == clip.media_id
                    and previous.timeline_end_us == clip.timeline_start_us
                    and previous.source_out_us == clip.source_in_us
                    and previous.speed_percent == clip.speed_percent == 100
                    and not previous.property_keyframes and not clip.property_keyframes
                    and not previous.effects and not clip.effects
                    and abs(previous.scale_percent - clip.scale_percent) < 0.01):
                previous.source_out_us = clip.source_out_us
                removed.add(clip.id)
                continue
            previous = clip
        if removed:
            timeline.clips[:] = [c for c in timeline.clips if c.id not in removed]
            self.timeline_engine.set_timeline(
                timeline, transition_tolerance_us=self._transition_tolerance_us(self.project))

    def duplicate_sequence(self, sequence_id: str | None = None) -> str | None:
        from cuvio.core.models.sequence import SequenceSlot, unique_sequence_name

        source = self.project.sequence(sequence_id or self.project.active_sequence_id)
        if source is None:
            return None
        before = self._snapshot()
        payload = self.project.capture_sequence() if source.is_open else source.data
        names = [slot.name for slot in self.project.sequences]
        slot = SequenceSlot(
            name=unique_sequence_name(names, f"{source.name} copie"),
            data=_copy_json(payload or {}),
        )
        index = self.project.sequences.index(source)
        self.project.sequences.insert(index + 1, slot)
        self.playback.pause()
        self.project.activate_sequence(slot.id, playhead_us=int(self.playback.timeline_position_us))
        self._show_active_sequence(0)
        self.project.touch()
        self._record_history("Dupliquer la séquence", before)
        self._mark_dirty()
        return slot.id

    def rename_sequence(self, sequence_id: str, name: str) -> bool:
        slot = self.project.sequence(sequence_id)
        name = " ".join(str(name or "").split())
        if slot is None or not name or name == slot.name:
            return False
        before = self._snapshot()
        slot.name = name[:80]
        self.project.touch()
        self._record_history("Renommer la séquence", before)
        self._mark_dirty()
        self.projectChanged.emit(self.project)
        return True

    def delete_sequence(self, sequence_id: str) -> bool:
        slot = self.project.sequence(sequence_id)
        if slot is None or len(self.project.sequences) <= 1:
            return False
        before = self._snapshot()
        index = self.project.sequences.index(slot)
        if slot.is_open:
            neighbour = self.project.sequences[index + 1 if index + 1 < len(self.project.sequences) else index - 1]
            self.playback.pause()
            self.project.activate_sequence(neighbour.id)
            self.project.sequences.remove(slot)
            self._show_active_sequence(neighbour.playhead_us)
        else:
            self.project.sequences.remove(slot)
            self.projectChanged.emit(self.project)
        self.project.touch()
        self._record_history("Supprimer la séquence", before)
        self._mark_dirty()
        self.statusMessage.emit(f"Séquence « {slot.name} » supprimée. Ctrl+Z pour revenir.")
        return True

    def move_sequence(self, sequence_id: str, index: int) -> bool:
        slot = self.project.sequence(sequence_id)
        if slot is None:
            return False
        current = self.project.sequences.index(slot)
        index = max(0, min(len(self.project.sequences) - 1, int(index)))
        if index == current:
            return False
        before = self._snapshot()
        self.project.sequences.pop(current)
        self.project.sequences.insert(index, slot)
        self._record_history("Ordre des séquences", before)
        self._mark_dirty()
        self.projectChanged.emit(self.project)
        return True

    def import_project_sequences(self, source: str | Path) -> list[str]:
        """Fichier › Importer un projet : ses médias et ses séquences rejoignent
        le projet ouvert (une étape d'annulation). Ouvre la première importée."""

        from cuvio.core.models.sequence import SequenceSlot, remap_ids, unique_sequence_name

        try:
            other = self.project_manager.load(source)
        except CuvioError as exc:
            self.errorOccurred.emit(str(exc))
            return []
        before = self._snapshot()
        # Médias : un fichier déjà présent garde le média existant.
        mapping: dict[str, str] = {}
        by_path = {m.source_path.casefold(): m.id for m in self.project.media.values()}
        added_media = 0
        for media in other.media.values():
            existing = by_path.get(str(media.source_path).casefold())
            if existing is not None:
                mapping[media.id] = existing
                continue
            if media.id in self.project.media:
                from uuid import uuid4

                new_id = str(uuid4())
                mapping[media.id] = new_id
                media.id = new_id
            self.project.media[media.id] = media
            by_path[media.source_path.casefold()] = media.id
            added_media += 1
        mapping = {old: new for old, new in mapping.items() if old != new}
        # Projet neuf et vide : sa séquence vide laisse la place aux importées.
        drop_empty = None
        if len(self.project.sequences) == 1:
            timeline = self.project.timeline
            if not (timeline.clips or timeline.title_clips or self.project.subtitles
                    or self.project.markers):
                drop_empty = self.project.active_sequence
        names = [] if drop_empty is not None else [slot.name for slot in self.project.sequences]
        base = other.name.strip()
        if not base or base == "Projet sans titre":
            base = Path(source).name
            for suffix in (".cuvio.json", ".cutdeck.json", ".json"):
                if base.lower().endswith(suffix):
                    base = base[: -len(suffix)]
                    break
        created: list[str] = []
        for slot in other.sequences:
            payload = other.capture_sequence() if slot.is_open else (slot.data or {})
            label = base if len(other.sequences) == 1 else f"{base} – {slot.name}"
            name = unique_sequence_name(names, label)
            names.append(name)
            new_slot = SequenceSlot(name=name, data=remap_ids(_copy_json(payload), mapping))
            self.project.sequences.append(new_slot)
            created.append(new_slot.id)
        if not created:
            return []
        self.playback.pause()
        self.project.activate_sequence(created[0], playhead_us=int(self.playback.timeline_position_us))
        if drop_empty is not None:
            self.project.sequences.remove(drop_empty)
        self.ensure_media_fingerprints()
        self._show_active_sequence(0)
        self.project.touch()
        self._record_history("Importer un projet", before)
        self._mark_dirty()
        self.statusMessage.emit(
            f"Projet « {base} » importé : {len(created)} séquence(s), "
            f"{added_media} média(s) ajouté(s).")
        diagnostic_log("project_imported_as_sequences", sequences=len(created), media=added_media)
        return created

    # -- V0.15.0 : montage calé sur la musique ---------------------------------------

    MAX_FILL_ZOOM = 1.6

    def create_music_edit(self, music_media_id: str, plan, *, mute_rushes: bool = True,
                          name: str = "Montage musique", fill_frame: bool = True,
                          ken_burns: bool = True, transitions: str = "",
                          slow_motion: bool = False, opening_title: str = "",
                          closing_title: str = "", section_markers: bool = False) -> str | None:
        """Crée une séquence à partir d'un plan de ``services.music_edit`` : la
        musique sur A1, un clip vidéo par plan sur V1, coupes sur les temps.
        Une seule étape d'annulation. Renvoie l'identifiant de la séquence."""

        from cuvio.core.keyframes import PropertyKeyframe
        from cuvio.core.models.clip import TimelineClip
        from cuvio.core.models.project import Project as _Project
        from cuvio.core.models.sequence import SequenceSlot, unique_sequence_name
        from cuvio.core.timecode import frame_index_at, frame_start_us
        from cuvio.services.media_library import adopt_media_format
        from uuid import uuid4

        music = self.project.media.get(music_media_id)
        shots = [s for s in plan.shots if s.media_id in self.project.media]
        if music is None or not music.has_audio or not shots:
            self.errorOccurred.emit("Choisis une musique et au moins un rush utilisable.")
            return None
        before = self._snapshot()
        blank = _Project()
        blank.settings.format_auto = True
        names = [slot.name for slot in self.project.sequences]
        slot = SequenceSlot(name=unique_sequence_name(names, name), data=blank.capture_sequence())
        self.project.sequences.append(slot)
        self.playback.pause()
        self.project.activate_sequence(slot.id, playhead_us=int(self.playback.timeline_position_us))
        # V0.16.2 : le format de la séquence est celui de la MAJORITÉ des plans
        # (en durée), plus celui du premier rush : chez Clément, un premier rush
        # paysage donnait une séquence 16:9 et 101 plans verticaux zoomés à 316 %.
        orientation_time: dict[bool, float] = {}
        best_by_orientation: dict[bool, tuple[float, object]] = {}
        for s in shots:
            item = self.project.media[s.media_id]
            if not item.has_video or item.is_image or not item.width or not item.height:
                continue
            portrait = item.height > item.width
            orientation_time[portrait] = orientation_time.get(portrait, 0.0) + s.duration_s
            used = best_by_orientation.get(portrait, (0.0, None))
            weight = used[0] + s.duration_s if used[1] is item else s.duration_s
            if used[1] is None or weight > used[0]:
                best_by_orientation[portrait] = (weight, item)
        first_video = None
        if orientation_time:
            majority = max(orientation_time, key=orientation_time.get)
            first_video = best_by_orientation[majority][1]
        if first_video is not None:
            adopt_media_format(self.project, first_video)
        self.project.settings.format_auto = False
        num = self.project.settings.fps_numerator
        den = self.project.settings.fps_denominator

        def frame_at(seconds: float) -> int:
            # V0.15.1 : la coupe tombe sur l'image du temps ou juste avant
            # (jamais après : une coupe en retard se voit, pas une en avance).
            us = round(max(0.0, seconds) * 1_000_000)
            index = frame_index_at(us + 8_000, num, den)
            return frame_start_us(index, num, den)

        width, height = self.project.settings.width, self.project.settings.height

        def framing(media, focus_x: float | None) -> tuple[float, float]:
            """Échelle et position X pour remplir le cadre (rush dans l'autre
            sens), centrées sur le visage s'il y en a un."""

            if not fill_frame or not media.width or not media.height:
                return 100.0, 0.0
            fit = min(width / media.width, height / media.height)
            shown_w, shown_h = media.width * fit, media.height * fit
            cover = max(width / shown_w, height / shown_h)
            if cover < 1.02:
                return 100.0, 0.0
            if cover > self.MAX_FILL_ZOOM:
                # V0.16.2 : rush dans l'autre sens (vertical dans du 16:9, ou
                # l'inverse) : agrandir de 3x garde un morceau de visage flou.
                # On le montre entier, sur un fond flou de lui-même.
                return -1.0, 0.0
            cover = min(4.0, cover)
            display_w = shown_w * cover
            position = 0.0
            if focus_x is not None:
                room = max(0.0, (display_w - width) / 2.0)
                position = max(-room, min(room, (0.5 - focus_x) * display_w))
            return round(cover * 100.0, 3), round(position, 1)

        origin = plan.music_start_s
        timeline = self.project.timeline
        placed = 0
        punches = 0
        end_us = 0
        placed_pairs: list[tuple[object, TimelineClip]] = []
        photo_index = 0
        slowed = 0
        blurred = 0
        for shot in shots:
            media = self.project.media[shot.media_id]
            start_us = frame_at(shot.start_s - origin)
            stop_us = frame_at(shot.end_s - origin)
            length = stop_us - start_us
            if length < TimelineEngine.MIN_CLIP_DURATION_US:
                continue
            if media.is_image:
                source_in = 0
            else:
                source_in = round(shot.source_in_s * 1_000_000)
                source_in = max(0, min(source_in, int(media.duration_us) - length))
                if source_in + length > media.duration_us:
                    continue
            scale, position_x = framing(media, getattr(shot, "focus_x", None))
            blur_background = scale < 0
            if blur_background:
                scale = 100.0
            # V0.16.0 : ralenti 50 % sur un passage calme, seulement pour un
            # rush filmé à 48 i/s ou plus (sinon le ralenti saccade).
            slow = bool(
                slow_motion and not media.is_image and not getattr(shot, "punch", False)
                and float(getattr(shot, "energy", 1.0)) <= 0.4
                and float(media.fps or 0.0) >= 48.0 and length >= 800_000)
            source_length = length // 2 if slow else length
            clip = TimelineClip(
                id=str(uuid4()), media_id=media.id, timeline_start_us=start_us,
                source_in_us=source_in, source_out_us=source_in + source_length, track=0,
                muted=bool(mute_rushes and media.has_audio),
                scale_percent=scale, position_x=position_x,
                speed_percent=50.0 if slow else 100.0,
            )
            slowed += int(slow)
            if blur_background:
                from cuvio.core.clip_effects import ClipEffect

                clip.effects.append(ClipEffect.create("fond_flou"))
                blurred += 1
            if getattr(shot, "punch", False):
                # Zoom punch : l'image arrive 12 % plus serrée et se pose.
                settle = min(350_000, int(length * 0.6))
                clip.property_keyframes["scale_percent"] = [
                    PropertyKeyframe(0, min(400.0, scale * 1.12), "ease_out:70"),
                    PropertyKeyframe(max(1, settle), scale, "linear"),
                ]
                punches += 1
            elif ken_burns and media.is_image:
                # V0.15.2 : photo animée, un plan avance, le suivant recule.
                low, high = scale, min(400.0, scale * 1.12)
                first, last = (low, high) if photo_index % 2 == 0 else (high, low)
                clip.property_keyframes["scale_percent"] = [
                    PropertyKeyframe(0, round(first, 3), "linear"),
                    PropertyKeyframe(max(1, length - 1), round(last, 3), "linear"),
                ]
                clip.scale_percent = first
                photo_index += 1
            timeline.clips.append(clip)
            placed_pairs.append((shot, clip))
            placed += 1
            end_us = max(end_us, stop_us)
        if not placed:
            self._restore_snapshot(before)
            self.errorOccurred.emit("Aucun plan n’a pu être placé (rushs trop courts).")
            return None
        music_in = round(origin * 1_000_000)
        music_length = min(end_us, int(music.duration_us) - music_in)
        partial = bool(plan.partial)
        music_clip = TimelineClip(
            id=str(uuid4()), media_id=music.id, timeline_start_us=0,
            source_in_us=music_in, source_out_us=music_in + music_length,
            track=AUDIO_TRACK_FIRST,
            audio_fade_in_us=300_000 if music_in > 0 else 0,
            audio_fade_out_us=1_500_000 if partial or music_in + music_length < music.duration_us - 500_000
            else 0,
        )
        timeline.clips.append(music_clip)
        # V0.15.2 : temps visibles dans la timeline (et aimant).
        def _grid(values):
            out = []
            for value in values:
                t = round((value - origin) * 1_000_000)
                if 0 <= t <= end_us:
                    out.append(frame_at(value - origin))
            return sorted(set(out))
        timeline.beat_grid_us = _grid(getattr(plan, "beats", []))
        timeline.beat_strong_us = _grid(getattr(plan, "strong_beats", []))
        last = max((c for c in timeline.clips if c.track == 0), key=lambda c: c.timeline_end_us)
        if music_clip.audio_fade_out_us:
            last.video_fade_out_us = min(1_000_000, last.duration_us // 2)
        self.timeline_engine.set_timeline(
            timeline, transition_tolerance_us=self._transition_tolerance_us(self.project))
        transitions_added = self._add_beat_transitions(placed_pairs, transitions)
        titles_added = self._add_music_titles(opening_title, closing_title, end_us)
        markers_added = 0
        if section_markers:
            from cuvio.core.models.marker import MARKER_COLORS, Marker

            self.project.markers = []
            for start_s, label in getattr(plan, "sections", []) or []:
                t = round((start_s - origin) * 1_000_000)
                if -1 <= t < end_us:
                    self.project.markers.append(Marker(
                        time_us=frame_at(max(0.0, start_s - origin)), name=label,
                        color=MARKER_COLORS[markers_added % len(MARKER_COLORS)]))
                    markers_added += 1
        self._show_active_sequence(0)
        self.project.touch()
        self._record_history("Montage sur la musique", before)
        self._mark_dirty()
        self.statusMessage.emit(
            f"« {slot.name} » créée : {placed} plans sur « {music.filename} ». Ctrl+Z pour revenir.")
        diagnostic_log("music_edit_created", shots=placed, pace=plan.pace,
                       partial=partial, music=music.filename,
                       duration_s=round(end_us / 1_000_000, 2), reused=plan.reused,
                       punches=punches, variant=getattr(plan, "variant", 0),
                       transitions=transitions_added, transition_mode=transitions,
                       photos_animated=photo_index, slowed=slowed, blurred_backgrounds=blurred,
                       sequence_size=[width, height], titles=titles_added,
                       markers=markers_added,
                       fill_frame=bool(fill_frame), fps=[num, den])
        return slot.id

    def _add_music_titles(self, opening: str, closing: str, end_us: int) -> int:
        """V0.16.0 : titre d'ouverture (jusqu'au 3e premier temps) et texte de
        fin (dernière mesure), qui arrivent en grossissant et s'effacent."""

        from cuvio.core.keyframes import PropertyKeyframe

        strong = [t for t in self.project.timeline.beat_strong_us if 0 <= t <= end_us]
        height = self.project.settings.height
        added = 0

        def place(text: str, start: int, stop: int) -> None:
            nonlocal added
            duration = stop - start
            if not text.strip() or duration < 800_000:
                return
            try:
                title = self.timeline_engine.insert_title(
                    text=text.strip(), timeline_start_us=start, duration_us=duration)
            except Exception as exc:  # noqa: BLE001
                diagnostic_log("music_title_skipped", error=str(exc)[:160])
                return
            title.style.font_size_px = round(max(36.0, height * 0.075), 1)
            title.style.shadow_rgba = (0.0, 0.0, 0.0, 0.75)
            title.style.shadow_offset_y_px = round(height * 0.004, 1)
            title.style.shadow_blur_px = round(height * 0.012, 1)
            fade = min(300_000, duration // 4)
            title.property_keyframes["opacity_percent"] = [
                PropertyKeyframe(0, 0.0, "linear"), PropertyKeyframe(fade, 100.0, "linear"),
                PropertyKeyframe(duration - fade, 100.0, "linear"),
                PropertyKeyframe(duration - 1, 0.0, "linear")]
            title.property_keyframes["scale_percent"] = [
                PropertyKeyframe(0, 114.0, "ease_out:70"),
                PropertyKeyframe(min(450_000, duration // 2), 100.0, "linear")]
            title.clamp()
            added += 1

        if opening.strip():
            stop = next((t for t in strong if t >= 1_800_000), min(end_us, 2_500_000))
            place(opening, 0, min(stop, end_us))
        if closing.strip():
            start = next((t for t in reversed(strong) if end_us - t >= 1_800_000),
                         max(0, end_us - 2_500_000))
            place(closing, start, end_us)
        if added:
            self.timeline_engine.validate()
        return added

    # V0.15.3 : vrai flash = l'image entrante part très claire et revient en
    # ~0,2 s (réglages couleur animés du clip, pas une transition).
    FLASH_PEAK = {"exposure_ev": 3.0, "shadows_percent": 100.0, "blacks_percent": 100.0,
                  "whites_percent": 100.0, "highlights_percent": 100.0,
                  "saturation_percent": 40.0}

    @classmethod
    def apply_beat_flash(cls, clip, decay_us: int = 220_000) -> None:
        from cuvio.core.keyframes import PropertyKeyframe

        decay = max(80_000, min(int(decay_us), int(clip.duration_us * 0.4)))
        for name, peak in cls.FLASH_PEAK.items():
            rest = float(getattr(clip, name))
            clip.property_keyframes[name] = [
                PropertyKeyframe(0, peak, "ease_out:70"),
                PropertyKeyframe(decay, rest, "linear"),
            ]

    def _add_beat_transitions(self, pairs, mode: str) -> int:
        """V0.15.2 : flash ou fondu enchaîné sur les premiers temps des mesures.

        ``mode`` : "auto" (flash si la musique est forte, sinon fondu), "fondu",
        "flash" ou "" (aucune)."""

        if not mode or len(pairs) < 2:
            return 0
        strong = list(self.project.timeline.beat_strong_us)
        if not strong:
            return 0
        tolerance = 45_000
        added = 0
        for (_, left), (shot, right) in zip(pairs, pairs[1:]):
            if abs(left.timeline_end_us - right.timeline_start_us) > tolerance:
                continue
            cut = right.timeline_start_us
            if not any(abs(cut - t) <= tolerance for t in strong):
                continue
            if mode == "fondu":
                flash = False
            elif mode == "flash":
                flash = True
            else:
                flash = float(getattr(shot, "energy", 0.0)) >= 0.6
            if flash:
                if right.duration_us >= 300_000:
                    self.apply_beat_flash(right)
                    added += 1
                continue
            duration = min(250_000, int(min(left.duration_us, right.duration_us) * 0.3))
            if duration < 80_000 or min(left.duration_us, right.duration_us) < 600_000:
                continue
            try:
                self.timeline_engine.add_transition(
                    self.project, "crossfade", left.id, right.id, duration)
                added += 1
            except Exception as exc:  # noqa: BLE001 - une coupe sans marge reste une coupe
                diagnostic_log("beat_transition_skipped", kind="crossfade", error=str(exc)[:160])
        return added

    def _shot_energy(self, clip) -> float:
        """V0.15.3 : énergie d'un plan estimée par sa longueur en temps de la
        musique (1 à 2 temps = passage fort, 8 temps ou plus = passage calme)."""

        grid = self.project.timeline.beat_grid_us
        if len(grid) < 3:
            return 0.5
        steps = sorted(b - a for a, b in zip(grid, grid[1:]) if b > a)
        period = steps[len(steps) // 2] if steps else 500_000
        beats = clip.duration_us / max(1, period)
        return round(max(0.1, min(0.95, 1.0 - (beats - 1.5) / 7.0)), 3)

    def _analyse_rush_now(self, media):
        from cuvio.services import music_edit as me

        ffmpeg = getattr(getattr(self, "tools", None), "ffmpeg", None)
        if not ffmpeg:
            try:
                from cuvio.infrastructure.ffmpeg_tools import FFmpegTools

                ffmpeg = FFmpegTools.locate().ffmpeg
            except Exception:  # noqa: BLE001
                ffmpeg = None
        if not ffmpeg:
            return None
        try:
            from PySide6.QtCore import Qt
            from PySide6.QtWidgets import QApplication

            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        except Exception:  # noqa: BLE001
            QApplication = None
        self.statusMessage.emit(f"Analyse de « {media.filename} »…")
        try:
            rush = me.analyze_rush(media, ffmpeg=ffmpeg)
            if rush is not None:
                me.save_cached_rush(media, rush)
            return rush
        except Exception as exc:  # noqa: BLE001
            diagnostic_log("clip_moment_analysis_failed", level="WARNING", error=str(exc)[:300])
            return None
        finally:
            if QApplication is not None:
                QApplication.restoreOverrideCursor()

    def swap_clip_moment(self, clip_id: str, *, other_rush: bool = False) -> bool:
        """V0.15.2 : change le moment montré par un plan (clic droit sur la
        timeline), avec les analyses du montage sur la musique déjà gardées.
        Même durée, même place ; un autre moment du rush ou d'un autre rush."""

        from cuvio.services import music_edit as me

        clip = next((c for c in self.project.timeline.clips if c.id == clip_id), None)
        media = self.project.media.get(clip.media_id) if clip is not None else None
        if clip is None or media is None or not media.has_video:
            self.errorOccurred.emit("Sélectionne un plan vidéo.")
            return False
        rushes = []
        for candidate in self.project.media.values():
            if candidate.has_video:
                cached = me.load_cached_rush(candidate)
                if cached is not None:
                    rushes.append(cached)
        if not any(r.media_id == media.id for r in rushes) and not media.is_image:
            # V0.15.3 : rush pas encore analysé : on l'analyse maintenant
            # (quelques secondes, gardé ensuite sur le disque).
            analysed = self._analyse_rush_now(media)
            if analysed is not None:
                rushes.append(analysed)
        if not rushes:
            self.errorOccurred.emit("Impossible d’analyser ce rush.")
            return False
        used: dict[str, list[tuple[float, float]]] = {}
        for other in self.project.timeline.clips:
            if other.id != clip.id and self.project.timeline.is_video_track(other.track):
                used.setdefault(other.media_id, []).append(
                    (other.source_in_us / 1e6, other.source_out_us / 1e6))
        length = clip.duration_us / 1e6
        choice = me.other_moment(
            rushes, length_s=length, energy=self._shot_energy(clip), media_id=media.id,
            source_in_s=clip.source_in_us / 1e6, used=used, other_rush=other_rush)
        if choice is None:
            self.errorOccurred.emit("Aucun autre moment libre dans les rushs analysés.")
            return False
        new_media = self.project.media[choice[0]]
        before = self._snapshot()
        source_in = max(0, round(choice[1] * 1_000_000))
        source_in = min(source_in, max(0, int(new_media.duration_us) - clip.duration_us))
        length_us = clip.duration_us
        old_scale = clip.scale_percent or 100.0
        if new_media.id != clip.media_id:
            width, height = self.project.settings.width, self.project.settings.height
            scale = 100.0
            if new_media.width and new_media.height:
                fit = min(width / new_media.width, height / new_media.height)
                cover = max(width / (new_media.width * fit), height / (new_media.height * fit))
                scale = round(min(4.0, cover) * 100.0, 3) if cover >= 1.02 else 100.0
                if cover > self.MAX_FILL_ZOOM:
                    scale = 100.0                       # V0.16.2 : fond flou, pas de gros zoom
            from cuvio.core.clip_effects import ClipEffect

            has_blur = any(e.kind == "fond_flou" for e in clip.effects)
            if scale == 100.0 and new_media.width and new_media.height and not has_blur and (
                    abs((new_media.width / new_media.height)
                        / (width / max(1, height)) - 1.0) > 0.03):
                clip.effects.insert(0, ClipEffect.create("fond_flou"))
            elif scale != 100.0 and has_blur:
                clip.effects = [e for e in clip.effects if e.kind != "fond_flou"]
            ratio = scale / old_scale
            for key in clip.property_keyframes.get("scale_percent", []):
                key.value = min(400.0, key.value * ratio)
            clip.scale_percent = scale
            clip.position_x = 0.0
            clip.media_id = new_media.id
        clip.source_in_us = source_in
        clip.source_out_us = source_in + length_us
        self._timeline_mutated(
            "Autre moment pris dans « %s »." % new_media.filename,
            history_label="Autre moment du plan", before=before)
        diagnostic_log("clip_moment_swapped", other_rush=bool(other_rush),
                       media=new_media.filename, source_in_s=round(source_in / 1e6, 3))
        return True

    # ---- V0.16.0 : sous-titres sur les temps, couleurs, meilleurs moments --------

    def snap_subtitles_to_beats(self, tolerance_us: int = 160_000) -> int:
        """Le début de chaque sous-titre proche d'un temps de la musique est posé
        sur ce temps (il apparaît en rythme). Un seul Ctrl+Z."""

        import bisect

        grid = self.project.timeline.beat_grid_us
        if not grid:
            self.errorOccurred.emit(
                "Cette séquence n’a pas de temps de musique (fais un montage sur la musique).")
            return 0
        if self.project.subtitle_track.locked:
            self.errorOccurred.emit("La piste de sous-titres est verrouillée.")
            return 0
        cues = [SubtitleCue.from_dict(c.to_dict()) for c in self.project.subtitles]
        cues.sort(key=lambda c: c.start_us)
        moved = 0
        previous_end = 0
        for index, cue in enumerate(cues):
            at = bisect.bisect_left(grid, cue.start_us)
            near = [grid[i] for i in (at - 1, at) if 0 <= i < len(grid)]
            beat = min(near, key=lambda v: abs(v - cue.start_us), default=None)
            if (beat is not None and beat != cue.start_us
                    and abs(beat - cue.start_us) <= tolerance_us
                    and beat >= previous_end and cue.end_us - beat >= 300_000):
                cues[index] = cue.edited(text=cue.text, start_us=int(beat), end_us=cue.end_us)
                moved += 1
            previous_end = cues[index].end_us
        if not moved:
            self.statusMessage.emit("Les sous-titres sont déjà sur les temps (ou trop loin).")
            return 0
        self.set_subtitles(cues, history_label="Sous-titres sur les temps")
        diagnostic_log("subtitles_snapped_to_beats", moved=moved, total=len(cues))
        self.statusMessage.emit(f"{moved} sous-titre(s) posé(s) sur les temps de la musique.")
        return moved

    def harmonize_measure(self, clip_ids, reference_id: str | None = None, *,
                          progress=None, cancel=None):
        """Mesure seulement (peut tourner hors du fil de l'interface, V0.18.10) :
        rend ``(réglages par plan, message d'erreur)``. Avant, Claude figeait
        Cuvio 194 s pendant ces mesures FFmpeg."""

        from copy import deepcopy

        from cuvio.core.color import COLOR_PROPERTY_DEFAULTS as COLOR_DEFAULTS
        from cuvio.engines.visual_effects import color_filters
        from cuvio.infrastructure.ffmpeg_tools import FFmpegTools
        from cuvio.services import color_match as cm

        wanted = [str(i) for i in clip_ids or []]
        clips = [c for c in self.project.timeline.sorted_clips()
                 if c.id in wanted and self.project.media[c.media_id].has_video]
        if len(clips) < 2:
            return {}, "Sélectionne au moins deux plans vidéo (Ctrl+clic)."
        reference = next((c for c in clips if c.id == reference_id), clips[0])
        ffmpeg = FFmpegTools.locate().ffmpeg
        if not ffmpeg:
            return {}, "FFmpeg est introuvable."
        names = list(COLOR_DEFAULTS)

        def stats(clip, values=None):
            media = self.project.media[clip.media_id]
            span = clip.source_duration_us / 1e6
            times = [clip.source_in_us / 1e6 + span * f for f in (0.25, 0.75)]
            filters = ""
            if values is not None:
                probe = deepcopy(clip)
                probe.property_keyframes = {}
                for name in names:
                    setattr(probe, name, COLOR_DEFAULTS[name])
                probe.exposure_ev = values.exposure_ev
                probe.saturation_percent = values.saturation_percent
                probe.temperature_percent = values.temperature_percent
                probe.color_correction_enabled = True
                filters = ",".join(color_filters(probe))
            return cm.measure(ffmpeg, media.source_path, times, filters, is_image=media.is_image)

        target = stats(reference)
        if target is None:
            return {}, "Impossible de lire le plan de référence."
        others = [c for c in clips if c.id != reference.id]
        matches = {}
        for index, clip in enumerate(others):
            if cancel is not None and cancel.is_set():
                break
            if progress is not None:
                progress(index, len(others))
            current = stats(clip)
            if current is None:
                continue
            match = cm.solve(target, current, lambda values, c=clip: stats(c, values))
            if not match.is_neutral:
                matches[clip.id] = match
        return {"matches": matches, "total": len(others)}, ""

    def harmonize_apply(self, measured: dict) -> int:
        """Pose les réglages mesurés par ``harmonize_measure`` (fil de l'interface)."""

        before = self._snapshot()
        changed = 0
        by_id = {c.id: c for c in self.project.timeline.sorted_clips()}
        for clip_id, match in (measured.get("matches") or {}).items():
            clip = by_id.get(clip_id)
            if clip is None:
                continue
            for name in ("exposure_ev", "saturation_percent", "temperature_percent"):
                clip.property_keyframes.pop(name, None)
            clip.exposure_ev = match.exposure_ev
            clip.saturation_percent = match.saturation_percent
            clip.temperature_percent = match.temperature_percent
            clip.color_correction_enabled = True
            changed += 1
        diagnostic_log("colors_harmonized", clips=measured.get("total", 0), changed=changed)
        if not changed:
            self.statusMessage.emit("Ces plans ont déjà des couleurs proches.")
            return 0
        self._timeline_mutated(
            f"Couleurs harmonisées sur {changed} plan(s). Ctrl+Z pour revenir.",
            history_label="Harmoniser les couleurs", before=before,
            seek_position=self.playback.timeline_position_us)
        return changed

    def harmonize_colors(self, clip_ids, reference_id: str | None = None, *,
                         progress=None) -> int:
        """Rapproche la lumière, la saturation et la température des plans
        choisis de celles du plan de référence. Un seul Ctrl+Z."""

        measured, error = self.harmonize_measure(clip_ids, reference_id, progress=progress)
        if error:
            self.errorOccurred.emit(error)
            return 0
        return self.harmonize_apply(measured)

    def create_sequence_from_text(self, query: str, *, before_us: int = 250_000,
                                  after_us: int = 350_000) -> str | None:
        """Meilleurs moments d'après la parole : une nouvelle séquence avec tous
        les passages dont le sous-titre contient les mots cherchés (plusieurs
        recherches séparées par des virgules)."""

        from uuid import uuid4

        from cuvio.core.commands import fold
        from cuvio.core.models.sequence import SequenceSlot, unique_sequence_name
        from cuvio.engines.segment_export import segment_project

        terms = [[w for w in fold(part).split() if w] for part in str(query).split(",")]
        terms = [t for t in terms if t]
        if not terms:
            self.errorOccurred.emit("Écris un ou plusieurs mots à chercher.")
            return None
        if not self.project.subtitles:
            self.errorOccurred.emit(
                "Cette séquence n’a pas de sous-titres : lance d’abord la transcription.")
            return None
        total = int(self.project.timeline.duration_us)
        ranges: list[list[int]] = []
        for cue in sorted(self.project.subtitles, key=lambda c: c.start_us):
            text = fold(cue.text)
            if not any(all(word in text for word in term) for term in terms):
                continue
            start = max(0, int(cue.start_us) - before_us)
            end = min(total, int(cue.end_us) + after_us)
            if ranges and start - ranges[-1][1] <= 500_000:
                ranges[-1][1] = max(ranges[-1][1], end)
            else:
                ranges.append([start, end])
        if not ranges:
            self.errorOccurred.emit(f"Aucun passage ne contient « {query.strip()} ».")
            return None
        snap = self._snap_project_frame
        source = self.project
        clips, cues = [], []
        cursor = 0
        for start, end in ranges:
            start, end = snap(start), snap(end)
            if end - start < TimelineEngine.MIN_CLIP_DURATION_US:
                continue
            part = segment_project(source, start, end)
            ids = {clip.id: str(uuid4()) for clip in part.timeline.clips}
            for clip in part.timeline.clips:
                clip.id = ids[clip.id]
                if getattr(clip, "linked_video_id", ""):
                    clip.linked_video_id = ids.get(clip.linked_video_id, "")
                clip.timeline_start_us += cursor
                clips.append(clip)
            for cue in part.subtitles:
                item = SubtitleCue.from_dict({**cue.to_dict(), "id": str(uuid4())})
                item.start_us = max(0, int(item.start_us)) + cursor
                item.end_us = min(end - start, int(item.end_us)) + cursor
                for word in item.words:
                    word.start_us = int(word.start_us) + cursor
                    word.end_us = int(word.end_us) + cursor
                cues.append(item)
            cursor += end - start
        if not clips:
            self.errorOccurred.emit("Les passages trouvés sont trop courts.")
            return None
        before = self._snapshot()
        payload = _copy_json(self.project.capture_sequence())
        names = [slot.name for slot in self.project.sequences]
        label = " ".join(query.split())[:40]
        slot = SequenceSlot(name=unique_sequence_name(names, f"Moments : {label}"), data=payload)
        self.project.sequences.append(slot)
        self.playback.pause()
        self.project.activate_sequence(slot.id, playhead_us=int(self.playback.timeline_position_us))
        timeline = self.project.timeline
        timeline.clips = clips
        timeline.transitions = []
        timeline.title_clips = []
        timeline.beat_grid_us, timeline.beat_strong_us = [], []
        timeline.work_start_us = timeline.work_end_us = None
        self.project.subtitles = [c for c in cues if c.end_us > c.start_us]
        self.project.markers = []
        self.timeline_engine.set_timeline(
            timeline, transition_tolerance_us=self._transition_tolerance_us(self.project))
        self._show_active_sequence(0)
        self.project.touch()
        self._record_history("Meilleurs moments d’après la parole", before)
        self._mark_dirty()
        diagnostic_log("text_moments_created", ranges=len(ranges), clips=len(clips),
                       duration_s=round(cursor / 1e6, 1))
        self.statusMessage.emit(
            f"« {slot.name} » créée : {len(ranges)} passage(s), "
            f"{cursor / 1_000_000:.0f} s. Ctrl+Z pour revenir.")
        return slot.id

    def set_sequence_frame_rate(self, numerator: int, denominator: int = 1) -> None:
        numerator = max(1, int(numerator))
        denominator = max(1, int(denominator))
        settings = self.project.settings
        if (
            settings.fps_numerator == numerator
            and settings.fps_denominator == denominator
        ):
            return
        before = self._snapshot()
        previous = [settings.fps_numerator, settings.fps_denominator]
        settings.format_auto = False
        settings.fps_numerator = numerator
        settings.fps_denominator = denominator
        value = numerator / denominator
        self._timeline_mutated(
            f"Fréquence de séquence réglée sur {value:.3f} i/s.",
            history_label="Réglage de la fréquence",
            before=before,
        )
        diagnostic_log(
            "sequence_frame_rate_changed",
            previous=previous,
            current=[numerator, denominator],
            current_decimal=value,
        )

    SEQUENCE_FORMATS = {
        "16:9": (1920, 1080),
        "9:16": (1080, 1920),
        "1:1": (1080, 1080),
        "4:5": (1080, 1350),
    }

    def _sequence_size_for(self, format_key: str) -> tuple[int, int] | None:
        if format_key not in self.SEQUENCE_FORMATS:
            return None
        settings = self.project.settings
        width, height = self.SEQUENCE_FORMATS[format_key]
        if max(settings.width, settings.height) >= 3000:
            width *= 2
            height *= 2
        return width, height

    def frame_sequence(self, format_key: str, *, fill: bool = True) -> int:
        """V0.14.2 (Assistant « Cadrer en 9:16 ») : passe la séquence au format
        demandé et remplit l'image avec chaque clip vidéo, en une seule étape
        d'annulation. Renvoie le nombre de clips recadrés."""

        size = self._sequence_size_for(format_key)
        if size is None:
            self.errorOccurred.emit("Ce format de lecteur n’est pas reconnu.")
            return 0
        before = self._snapshot()
        settings = self.project.settings
        settings.format_auto = False
        settings.width, settings.height = size
        framed = 0
        for clip in list(self.project.timeline.clips):
            media = self.project.media.get(clip.media_id)
            if (
                media is None or not media.has_video or media.width <= 0 or media.height <= 0
                or not self.project.timeline.is_video_track(clip.track)
            ):
                continue
            cropped_width, cropped_height = cropped_media_size(
                media.width, media.height, clip.crop_left_percent, clip.crop_right_percent,
                clip.crop_top_percent, clip.crop_bottom_percent,
            )
            scale = fit_fill_scale_percent(
                cropped_width, cropped_height, settings.width, settings.height, fill=fill,
            )
            try:
                self.timeline_engine.set_clip_transform(
                    clip.id, position_x=0.0, position_y=0.0, scale_percent=scale)
            except (TimelineError, TypeError) as exc:
                self.errorOccurred.emit(str(exc))
                continue
            framed += 1
        self._timeline_mutated(
            f"Séquence en {format_key} : {framed} clip(s) recadré(s).",
            history_label=f"Cadrage en {format_key}",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )
        return framed

    def set_sequence_format(self, format_key: str) -> None:
        size = self._sequence_size_for(format_key)
        if size is None:
            self.errorOccurred.emit("Ce format de lecteur n’est pas reconnu.")
            return
        settings = self.project.settings
        width, height = size
        if (settings.width, settings.height) == (width, height):
            return
        before = self._snapshot()
        previous = [settings.width, settings.height]
        settings.format_auto = False
        settings.width = width
        settings.height = height
        self._timeline_mutated(
            f"Format de séquence réglé sur {format_key} ({width} × {height}).",
            history_label="Format de la séquence",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )
        diagnostic_log(
            "sequence_format_changed",
            previous=previous,
            current=[width, height],
            format=format_key,
        )

    def _format_label(self) -> str:
        settings = self.project.settings
        fps = settings.fps_numerator / max(1, settings.fps_denominator)
        fps_text = f"{fps:.3f}".rstrip("0").rstrip(".")
        return f"{settings.width} × {settings.height}, {fps_text} i/s"

    def _adopt_first_clip_format(self, media) -> bool:
        """V0.14.6 : sur une séquence neuve, le premier clip vidéo posé fixe le
        format et la fréquence (dans la même étape d'annulation que l'ajout)."""

        from cuvio.services.media_library import adopt_media_format

        if not adopt_media_format(self.project, media):
            return False
        self.timeline_engine.set_timeline(
            self.project.timeline,
            transition_tolerance_us=self._transition_tolerance_us(self.project),
        )
        diagnostic_log(
            "sequence_format_adopted",
            media=media.filename,
            width=self.project.settings.width,
            height=self.project.settings.height,
            fps=[self.project.settings.fps_numerator, self.project.settings.fps_denominator],
        )
        return True

    # V0.16.4 : un rush dans l'autre sens (paysage dans un montage vertical,
    # ou l'inverse) posé sur la piste vidéo du bas arrive entier, au milieu, sur
    # un fond flou de lui-même (comme dans le montage musique). Réglable
    # (Montage › Fond flou automatique).
    auto_background_blur = True

    def _auto_chroma_for(self, clip, path: str) -> bool:
        """V0.17.4 : clip de la bibliothèque sur fond vert (ou bleu) : le fond
        est retiré dès la pose. Indice : le nom (« fond vert », « green
        screen »…) ou des bords presque entièrement verts / bleus."""

        import numpy as np

        from cuvio.services.chroma_sample import auto_key_color
        from cuvio.services.sound_library import normalized

        if clip is None:
            return False
        name = normalized(Path(str(path)).stem)
        hint = any(word in name for word in ("fond vert", "fond bleu", "green screen",
                                             "greenscreen", "chroma", "fond_vert"))
        try:
            frame = self._clip_source_frame(clip)
        except Exception:  # noqa: BLE001 - décodage impossible : pas de détourage
            frame = None
        if frame is None:
            return False
        if not hint:
            rgb = frame.astype(np.int32)
            h, w = rgb.shape[:2]
            bw, bh = max(1, w // 10), max(1, h // 10)
            border = np.concatenate([rgb[:bh].reshape(-1, 3), rgb[-bh:].reshape(-1, 3),
                                     rgb[:, :bw].reshape(-1, 3), rgb[:, -bw:].reshape(-1, 3)])
            r, g, b = border[:, 0], border[:, 1], border[:, 2]
            keyish = ((g > r + 40) & (g > b + 40)) | ((b > r + 40) & (b > g + 30))
            if float(keyish.mean()) < 0.6:
                return False
        colour = auto_key_color(frame)
        if not colour:
            return False
        clip.chroma_enabled = True
        clip.chroma_color = colour
        clip.clamp_layer()
        return True

    def _auto_blur_for(self, clip) -> bool:
        if clip is None or not self.auto_background_blur:
            return False
        media = self.project.media.get(clip.media_id)
        timeline = self.project.timeline
        if media is None or not media.has_video or not media.width or not media.height:
            return False
        video_tracks = list(timeline.video_track_ids)
        if not video_tracks or clip.track != video_tracks[0]:
            return False                     # au-dessus : incrustation, pas de fond
        width, height = self.project.settings.width, self.project.settings.height
        fit = min(width / media.width, height / media.height)
        cover = max(width / (media.width * fit), height / (media.height * fit))
        if cover <= self.MAX_FILL_ZOOM or any(e.kind == "fond_flou" for e in clip.effects):
            return False
        from cuvio.core.clip_effects import ClipEffect

        clip.effects.insert(0, ClipEffect.create("fond_flou"))
        diagnostic_log("auto_background_blur", media=media.filename,
                       size=[media.width, media.height], sequence=[width, height])
        return True

    def add_media_to_timeline(self, media_id: str) -> None:
        self.add_media_at(media_id, None)

    def set_default_image_duration(self, seconds: float) -> None:
        self._default_image_duration_us = max(
            TimelineEngine.MIN_CLIP_DURATION_US,
            min(MAX_IMAGE_DURATION_US, round(float(seconds) * 1_000_000)),
        )

    def add_media_at(self, media_id: str, timeline_position_us: int | None, track: int = 0) -> None:
        media = self.project.media.get(media_id)
        if media is None:
            self.errorOccurred.emit("Le média sélectionné n’existe plus.")
            return
        if not media.is_online:
            self.errorOccurred.emit(
                f"Le fichier source est introuvable : {media.filename}"
            )
            return
        if not media.has_video and int(track) < AUDIO_TRACK_FIRST:
            track = AUDIO_TRACK_FIRST
        elif media.has_video and not self.project.timeline.is_video_track(int(track)):
            self.errorOccurred.emit("Une vidéo doit être ajoutée sur une piste vidéo.")
            return
        position = None
        if timeline_position_us is not None:
            position = max(0, int(timeline_position_us))
        before = self._snapshot()
        adopted = self._adopt_first_clip_format(media)
        try:
            placed = self.timeline_engine.insert_media(
                media,
                timeline_start_us=position,
                ripple_on_collision=position is not None,
                track=track,
                clip_duration_us=(
                    self._default_image_duration_us if media.is_image else None
                ),
            )
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return
        blurred = self._auto_blur_for(placed)
        self._timeline_mutated(
            f"{media.filename} ajouté à la timeline."
            + (" Autre format : au milieu, sur fond flou." if blurred else "")
            + (f" Séquence réglée sur ce média ({self._format_label()})." if adopted else ""),
            history_label="Ajout à la timeline",
            before=before,
        )

    def add_library_files(
        self,
        paths: list[str],
        timeline_position_us: int | None = None,
        track: int | None = None,
    ) -> int:
        """V0.17.0 : sons (ou petits clips) de la bibliothèque, posés sans rien
        décaler. Un son va sur la piste audio visée si elle est libre à cet
        endroit, sinon sur une autre piste audio (ajoutée au besoin) ; un clip
        vidéo ou une image sur la première piste vidéo libre, en partant de
        celle visée. Plusieurs fichiers : à la suite. Un seul Ctrl+Z."""

        files = [str(path) for path in paths if str(path)]
        if not files:
            return 0
        before = self._snapshot()
        timeline = self.project.timeline
        cursor = (int(self.playback.timeline_position_us) if timeline_position_us is None
                  else max(0, int(timeline_position_us)))
        placed: list[str] = []
        problems: list[str] = []
        keyed: list[str] = []
        imported = False
        for path in files:
            try:
                media, created = self.media_library.import_file(self.project, path)
            except CuvioError as exc:
                problems.append(str(exc))
                continue
            imported = imported or created
            visual = bool(media.has_video)
            if visual:
                self._adopt_first_clip_format(media)
                ids = list(timeline.video_track_ids)
                if track is not None and int(track) in ids:
                    ids = ids[ids.index(int(track)):] + list(reversed(ids[:ids.index(int(track))]))
            else:
                ids = list(timeline.audio_track_ids)
                if track is not None and int(track) in ids:
                    ids.remove(int(track))
                    ids.insert(0, int(track))
            clip = None
            for attempt in range(2):
                for target in ids:
                    if timeline.track_state(target).locked:
                        continue
                    try:
                        clip = self.timeline_engine.insert_media(
                            media,
                            timeline_start_us=cursor,
                            ripple_on_collision=False,
                            track=target,
                            clip_duration_us=(
                                self._default_image_duration_us if media.is_image else None
                            ),
                        )
                        break
                    except TimelineError:
                        continue
                if clip is not None or attempt:
                    break
                try:
                    ids = [self.timeline_engine.add_video_track() if visual
                           else self.timeline_engine.add_audio_track()]
                except TimelineError:
                    break
            if clip is None:
                problems.append(f"{media.filename} : aucune piste libre à cet endroit.")
                continue
            if visual:
                # V0.17.4 : mème sur fond vert → détouré tout seul.
                if not self._auto_chroma_for(clip, path):
                    self._auto_blur_for(clip)
                else:
                    keyed.append(media.filename)
            placed.append(media.filename)
            cursor = clip.timeline_end_us
        if imported:
            self.mediaChanged.emit(self.project.media)
        if placed:
            label = placed[0] if len(placed) == 1 else f"{len(placed)} sons"
            note = " Fond vert détouré automatiquement." if keyed else ""
            self._timeline_mutated(
                f"{label} ajouté à la timeline (rien n’a été décalé).{note}",
                history_label="Ajout d’un son" if len(placed) == 1 else "Ajout de sons",
                before=before,
            )
        elif imported:
            self._record_history("Import de médias", before)
            self._mark_dirty()
            self.projectChanged.emit(self.project)
        if problems:
            self.errorOccurred.emit("\n".join(problems))
        return len(placed)

    def add_media_list_at(
        self,
        media_ids: list[str],
        timeline_position_us: int | None = None,
        track: int = 0,
    ) -> int:
        """V0.13.2 : plusieurs médias de l'explorateur d'un coup, à la suite,
        dans l'ordre de la liste ; un seul Ctrl+Z. Renvoie le nombre ajouté."""

        ids = [str(media_id) for media_id in media_ids if str(media_id)]
        if len(ids) == 1:
            count_before = len(self.project.timeline.clips)
            self.add_media_at(ids[0], timeline_position_us, track)
            return len(self.project.timeline.clips) - count_before
        if not ids:
            return 0
        before = self._snapshot()
        position = None if timeline_position_us is None else max(0, int(timeline_position_us))
        added, skipped = 0, []
        for media_id in ids:
            media = self.project.media.get(media_id)
            if media is None or not media.is_online:
                skipped.append(media.filename if media else media_id)
                continue
            if media.has_video and self.project.timeline.is_video_track(int(track)):
                self._adopt_first_clip_format(media)
            target = int(track)
            if not media.has_video and target < AUDIO_TRACK_FIRST:
                target = AUDIO_TRACK_FIRST
            elif media.has_video and not self.project.timeline.is_video_track(target):
                skipped.append(media.filename)
                continue
            try:
                clip = self.timeline_engine.insert_media(
                    media,
                    timeline_start_us=position,
                    ripple_on_collision=position is not None,
                    track=target,
                    clip_duration_us=(
                        self._default_image_duration_us if media.is_image else None
                    ),
                )
            except TimelineError:
                skipped.append(media.filename)
                continue
            added += 1
            self._auto_blur_for(clip)
            if position is not None:
                position = clip.timeline_end_us
        if not added:
            self.errorOccurred.emit("Aucun des médias sélectionnés n’a pu être ajouté.")
            return 0
        message = f"{added} médias ajoutés à la timeline."
        if skipped:
            message += f" Non ajoutés : {', '.join(skipped[:3])}" + (
                "…" if len(skipped) > 3 else ".")
        self._timeline_mutated(message, history_label="Ajout à la timeline", before=before)
        return added

    def add_title_at(
        self,
        text: str,
        timeline_position_us: int,
        *,
        position_x: float = 0.0,
        position_y: float = 0.0,
        duration_us: int = 5_000_000,
        style_values: dict[str, object] | None = None,
    ) -> str | None:
        before = self._snapshot()
        try:
            title = self.timeline_engine.insert_title(
                text=str(text or "Titre"),
                timeline_start_us=self._snap_project_frame(timeline_position_us),
                duration_us=max(TimelineEngine.MIN_CLIP_DURATION_US, int(duration_us)),
                style=TitleStyle.from_dict(dict(style_values or {})),
            )
            title.position_x = float(position_x)
            title.position_y = float(position_y)
            title.clamp()
            self.timeline_engine.validate()
        except (TimelineError, TypeError, ValueError) as exc:
            self.errorOccurred.emit(str(exc))
            return None
        self._timeline_mutated(
            "Titre ajouté à la timeline.",
            history_label="Ajout d’un titre",
            before=before,
            seek_position=title.timeline_start_us,
        )
        return title.id

    def update_title(self, title_id: str, values: dict[str, object]) -> None:
        before = self._snapshot()
        try:
            title = self._title(title_id)
            if title is None:
                return
            relative_time = self._title_relative_frame_time(title)
            static_values = dict(values)
            for property_name in tuple(TITLE_ANIMATABLE_PROPERTIES):
                if property_name not in static_values or not title.has_property_animation(
                    property_name
                ):
                    continue
                value = float(static_values.pop(property_name))
                current_value = title.property_value_at(
                    property_name,
                    title.timeline_start_us + relative_time,
                )
                if abs(value - current_value) <= 0.000001:
                    continue
                existing = next(
                    (
                        item
                        for item in title.keyframes_for(property_name)
                        if item.time_us == relative_time
                    ),
                    None,
                )
                self.timeline_engine.set_title_property_keyframe(
                    title_id,
                    property_name,
                    relative_time,
                    value,
                    existing.interpolation if existing is not None else "smooth",
                )
            title = self.timeline_engine.set_title_properties(title_id, static_values)
            entry = title.animation.slot("entry")
            if "text" in static_values and entry is not None and entry.effect_id == "letter_fade":
                frames = self._letter_fade_frames(title.text, entry.parameters)
                if frames != entry.duration_frames:
                    title = self.timeline_engine.set_title_animation(
                        title_id, "entry", "letter_fade", frames, dict(entry.parameters))
        except (TimelineError, TypeError, ValueError) as exc:
            self.errorOccurred.emit(str(exc))
            return
        self._timeline_mutated(
            "Titre modifié.", history_label="Modification du titre", before=before,
            seek_position=min(max(self.playback.timeline_position_us, title.timeline_start_us),
                              max(title.timeline_start_us, title.timeline_end_us - 1)),
        )

    def move_title(self, title_id: str, timeline_start_us: int, track: int) -> None:
        before = self._snapshot()
        try:
            title = self.timeline_engine.move_title(
                title_id, self._snap_project_frame(timeline_start_us), track
            )
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return
        self._timeline_mutated(
            "Titre déplacé.", history_label="Déplacement du titre", before=before,
            seek_position=title.timeline_start_us,
        )

    def set_title_duration(self, title_id: str, duration_us: int) -> None:
        before = self._snapshot()
        try:
            title = self.timeline_engine.set_title_duration(title_id, duration_us)
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return
        self._timeline_mutated(
            "Durée du titre modifiée.", history_label="Durée du titre", before=before,
            seek_position=min(self.playback.timeline_position_us, title.timeline_end_us - 1),
        )

    def delete_title(self, title_id: str) -> None:
        before = self._snapshot()
        try:
            self.timeline_engine.remove_title(title_id)
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return
        self._timeline_mutated(
            "Titre supprimé.", history_label="Suppression du titre", before=before
        )

    def _clips_to_cut(
        self,
        position: int,
        preferred_clip_ids: list[str] | None,
    ) -> list[TimelineClip] | None:
        """Clips que l'on coupe à ``position`` : les clips choisis, sinon celui sous
        la tête. ``None`` (avec le message d'erreur déjà émis) si la coupe est
        impossible."""

        clips: list[TimelineClip] = []
        if preferred_clip_ids:
            for clip_id in preferred_clip_ids:
                candidate = self._clip(clip_id)
                if candidate is None:
                    return None
                if candidate.timeline_start_us < position < candidate.timeline_end_us:
                    clips.append(candidate)
            if not clips:
                self.errorOccurred.emit(
                    "Placez la tête de lecture à l’intérieur du clip sélectionné."
                )
                return None
        else:
            clip = self.project.timeline.clip_at(position)
            if clip is None:
                self.errorOccurred.emit(
                    "Placez la tête de lecture à l’intérieur d’un clip."
                )
                return None
            clips = [clip]
        for clip in clips:
            offset = position - clip.timeline_start_us
            if offset < self.timeline_engine.MIN_CLIP_DURATION_US:
                self.errorOccurred.emit("La coupe est trop proche du début du clip.")
                return None
            if clip.duration_us - offset < self.timeline_engine.MIN_CLIP_DURATION_US:
                self.errorOccurred.emit("La coupe est trop proche de la fin du clip.")
                return None
            if self.project.timeline.track_state(clip.track).locked:
                label = self._track_label(clip.track)
                self.errorOccurred.emit(f"Piste verrouillée : {label}.")
                return None
        return clips

    def split_at(
        self,
        timeline_position_us: int,
        preferred_clip_ids: list[str] | None = None,
    ) -> None:
        position = self._snap_project_frame(timeline_position_us)
        clips = self._clips_to_cut(position, preferred_clip_ids)
        if clips is None:
            return
        before = self._snapshot()
        try:
            for clip in clips:
                self.timeline_engine.split_clip(clip.id, position)
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return
        self._timeline_mutated(
            "Clip coupé." if len(clips) == 1 else f"{len(clips)} clips coupés.",
            history_label="Coupe",
            before=before,
            seek_position=position,
        )

    def ripple_trim_to(
        self,
        timeline_position_us: int,
        side: str,
        preferred_clip_ids: list[str] | None = None,
    ) -> None:
        """Q / W (comme Premiere) : coupe à la tête de lecture, supprime ce qui est
        avant (``side="before"``) ou après (``"after"``) et referme l'espace, en une
        seule étape d'annulation."""

        if side not in ("before", "after"):
            raise ValueError(side)
        position = self._snap_project_frame(timeline_position_us)
        clips = self._clips_to_cut(position, preferred_clip_ids)
        if clips is None:
            return
        first_start = min(clip.timeline_start_us for clip in clips)
        before = self._snapshot()
        try:
            removed_ids = []
            for clip in clips:
                left, right = self.timeline_engine.split_clip(clip.id, position)
                removed_ids.append(left.id if side == "before" else right.id)
            self.timeline_engine.delete_clips(removed_ids, ripple=True)
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return
        label = "Début supprimé jusqu’à la tête" if side == "before" else "Fin supprimée depuis la tête"
        self._timeline_mutated(
            f"{label}, espace refermé.",
            history_label=label,
            before=before,
            seek_position=first_start if side == "before" else position,
        )

    def toggle_clip_muted(self, clip_id: str) -> None:
        clip = self._clip(clip_id)
        if clip is not None:
            self.set_clip_muted(clip_id, not clip.muted)

    def set_clip_scale(self, clip_id: str, scale_percent: float) -> None:
        self.set_clip_transform(
            clip_id,
            {"scale_percent": float(scale_percent)},
        )

    def fit_clip_to_frame(self, clip_id: str, fill: bool = False) -> None:
        clip = self._clip(clip_id)
        if clip is None:
            return
        media = self.project.media.get(clip.media_id)
        if (
            media is None
            or not media.has_video
            or media.width <= 0
            or media.height <= 0
        ):
            return
        cropped_width, cropped_height = cropped_media_size(
            media.width,
            media.height,
            clip.crop_left_percent,
            clip.crop_right_percent,
            clip.crop_top_percent,
            clip.crop_bottom_percent,
        )
        scale = fit_fill_scale_percent(
            cropped_width,
            cropped_height,
            self.project.settings.width,
            self.project.settings.height,
            fill=fill,
        )
        self.set_clip_transform(
            clip_id,
            {
                "position_x": 0.0,
                "position_y": 0.0,
                "scale_percent": scale,
            },
        )

    def close_gap(self, track: int, gap_start_us: int, gap_end_us: int) -> None:
        """V0.9.0.1 : referme un espace vide (Suppr) : tous les clips de la piste
        situés après l'espace reculent de sa longueur, en un seul Ctrl+Z."""

        following = [
            clip for clip in self.project.timeline.clips
            if clip.track == int(track) and clip.timeline_start_us >= int(gap_end_us)
        ]
        length = int(gap_end_us) - int(gap_start_us)
        if not following or length <= 0:
            self.statusMessage.emit("Aucun clip à ramener après cet espace.")
            return
        anchor = min(following, key=lambda clip: clip.timeline_start_us)
        before = self._snapshot()
        try:
            self.timeline_engine.move_clips(
                [clip.id for clip in following], anchor.id,
                anchor.timeline_start_us - length,
            )
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return
        self._timeline_mutated(
            "Espace refermé.",
            history_label="Fermeture de l’espace",
            before=before,
            seek_position=min(
                self.playback.timeline_position_us,
                self.project.timeline.duration_us,
            ),
        )

    def close_gap_before(self, clip_id: str) -> None:
        clip = self._clip(clip_id)
        if clip is None:
            return
        previous_end = max(
            (
                other.timeline_end_us
                for other in self.project.timeline.clips
                if other.track == clip.track
                and other.id != clip.id
                and other.timeline_end_us <= clip.timeline_start_us
            ),
            default=0,
        )
        if clip.timeline_start_us <= previous_end:
            self.statusMessage.emit("Il n’y a aucun espace avant ce clip.")
            return
        before = self._snapshot()
        try:
            self.timeline_engine.move_clip(clip.id, previous_end)
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return
        self._timeline_mutated(
            "Espace refermé.",
            history_label="Fermeture de l’espace",
            before=before,
            seek_position=min(
                self.playback.timeline_position_us,
                self.project.timeline.duration_us,
            ),
        )

    def delete_clips(self, clip_ids: list[str], ripple: bool = False) -> None:
        before = self._snapshot()
        try:
            self.timeline_engine.delete_clips(clip_ids, ripple=ripple)
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return
        position = min(
            self.playback.timeline_position_us, self.project.timeline.duration_us
        )
        action = "Suppression avec raccordement" if ripple else "Suppression"
        message = (
            "Segment(s) supprimé(s) et espace refermé."
            if ripple
            else "Segment(s) supprimé(s). L’espace est conservé."
        )
        self._timeline_mutated(
            message,
            history_label=action,
            before=before,
            seek_position=position,
        )

    def delete_clip(self, clip_id: str, ripple: bool = False) -> None:
        self.delete_clips([clip_id], ripple=ripple)

    def apply_silence_proposals(
        self,
        result: SilenceAnalysisResult,
        proposals: list[SilenceProposal],
        *,
        close_gaps: bool = True,
    ) -> list[str]:
        clip = self._clip(result.clip_id)
        if clip is None:
            return []
        if (
            clip.media_id != result.media_id
            or clip.source_in_us != result.source_in_us
            or clip.duration_us != result.clip_duration_us
            or clip.timeline_start_us != result.timeline_start_us
        ):
            self.errorOccurred.emit(
                "Le clip a changé depuis l’analyse. Relancez l’analyse des silences."
            )
            return []
        if not proposals:
            self.errorOccurred.emit("Cochez au moins un silence à supprimer.")
            return []

        frame_us = frame_duration_us(
            self.project.settings.fps_numerator,
            self.project.settings.fps_denominator,
        )
        snapped_ranges = []
        for proposal in proposals:
            start = round(round(proposal.start_us / frame_us) * frame_us)
            end = round(round(proposal.end_us / frame_us) * frame_us)
            start = max(0, min(start, clip.duration_us))
            end = max(0, min(end, clip.duration_us))
            if end > start:
                snapped_ranges.append((start, end))
        if not snapped_ranges:
            self.errorOccurred.emit(
                "Les silences sélectionnés sont plus courts qu’une image."
            )
            return []

        before = self._snapshot()
        original_start = clip.timeline_start_us
        try:
            segments, removed_duration = self.timeline_engine.apply_silence_cuts(
                clip.id,
                snapped_ranges,
                close_gaps=close_gaps,
            )
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return []

        segment_ids = [item.id for item in segments]
        message = (
            f"{len(proposals)} silence(s) supprimé(s) • "
            f"{removed_duration / 1_000_000:.2f} s retirée(s)."
        )
        self._timeline_mutated(
            message,
            history_label="Auto-cut des silences",
            before=before,
            seek_position=min(original_start, self.project.timeline.duration_us),
        )
        diagnostic_log(
            "silence_cuts_applied",
            clip_id=result.clip_id,
            proposals=len(proposals),
            segments=len(segments),
            removed_duration_us=removed_duration,
            close_gaps=bool(close_gaps),
            selected_proposals=[item.to_dict() for item in proposals],
            snapped_ranges_us=[list(item) for item in snapped_ranges],
            resulting_segments=[item.to_dict() for item in segments],
        )
        return segment_ids

    def remove_spoken_ranges(self, ranges_us: list[tuple[int, int]], *,
                             words: int = 0, pauses: int = 0) -> bool:
        """V0.13.1 : montage par le texte — coupe ces passages dans toute la
        timeline (pistes verrouillées exclues), une seule étape d'annulation.
        Les sous-titres suivent (mots coupés retirés)."""

        frame_us = frame_duration_us(
            self.project.settings.fps_numerator, self.project.settings.fps_denominator)
        snapped = []
        for start, end in ranges_us:
            a = round(round(int(start) / frame_us) * frame_us)
            b = round(round(int(end) / frame_us) * frame_us)
            if b > a:
                snapped.append((max(0, a), b))
        if not snapped:
            self.errorOccurred.emit("Les passages choisis sont plus courts qu’une image.")
            return False
        before = self._snapshot()
        try:
            removed = self.timeline_engine.remove_time_ranges(snapped)
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return False
        parts = []
        if words:
            parts.append(f"{words} mot(s)")
        if pauses:
            parts.append(f"{pauses} pause(s)")
        self._timeline_mutated(
            f"Montage par le texte : {' et '.join(parts) or 'passages'} coupés • "
            f"{removed / 1_000_000:.2f} s retirée(s).",
            history_label="Montage par le texte",
            before=before,
            seek_position=min(snapped[0][0], self.project.timeline.duration_us),
        )
        diagnostic_log("text_edit_applied", ranges=len(snapped), words=words, pauses=pauses,
                       removed_us=removed, ranges_us=[list(r) for r in snapped[:200]])
        return True

    def apply_silence_speedup_proposals(
        self,
        result: SilenceAnalysisResult,
        proposals: list[SilenceProposal],
        *,
        speed_factor: float = 4.0,
    ) -> list[str]:
        clip = self._clip(result.clip_id)
        if clip is None:
            return []
        if (
            clip.media_id != result.media_id
            or clip.source_in_us != result.source_in_us
            or clip.duration_us != result.clip_duration_us
            or clip.timeline_start_us != result.timeline_start_us
        ):
            self.errorOccurred.emit(
                "Le clip a changé depuis l’analyse. Relancez l’analyse des silences."
            )
            return []
        if not proposals:
            self.errorOccurred.emit("Cochez au moins un silence à accélérer.")
            return []

        factor = max(1.5, min(8.0, float(speed_factor)))
        frame_us = frame_duration_us(
            self.project.settings.fps_numerator,
            self.project.settings.fps_denominator,
        )
        snapped_ranges: list[tuple[int, int]] = []
        for proposal in proposals:
            start = round(round(proposal.start_us / frame_us) * frame_us)
            end = round(round(proposal.end_us / frame_us) * frame_us)
            start = max(0, min(start, clip.duration_us))
            end = max(0, min(end, clip.duration_us))
            if end > start:
                snapped_ranges.append((start, end))
        if not snapped_ranges:
            self.errorOccurred.emit(
                "Les silences sélectionnés sont plus courts qu’une image."
            )
            return []

        before = self._snapshot()
        original_start = clip.timeline_start_us
        try:
            segments, saved_duration, accelerated_count = (
                self.timeline_engine.apply_silence_speedup(
                    clip.id,
                    snapped_ranges,
                    speed_factor=factor,
                )
            )
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return []

        segment_ids = [item.id for item in segments]
        message = (
            f"{accelerated_count} silence(s) accéléré(s) à ×{factor:g} • "
            f"{saved_duration / 1_000_000:.2f} s gagnée(s)."
        )
        self._timeline_mutated(
            message,
            history_label="Accélération des silences",
            before=before,
            seek_position=min(original_start, self.project.timeline.duration_us),
        )
        diagnostic_log(
            "silence_speedup_applied",
            clip_id=result.clip_id,
            proposals=len(proposals),
            accelerated_segments=accelerated_count,
            resulting_segments=len(segments),
            speed_factor=factor,
            saved_duration_us=saved_duration,
            selected_proposals=[item.to_dict() for item in proposals],
            snapped_ranges_us=[list(item) for item in snapped_ranges],
            resulting_clip_ids=segment_ids,
        )
        return segment_ids

    def apply_scene_cuts(
        self,
        result: SceneDetectionResult,
        cuts: list[SceneCut],
    ) -> list[str]:
        clip = self._clip(result.clip_id)
        if clip is None:
            return []
        if (
            clip.media_id != result.media_id
            or clip.source_in_us != result.source_in_us
            or clip.duration_us != result.clip_duration_us
            or clip.timeline_start_us != result.timeline_start_us
        ):
            self.errorOccurred.emit(
                "Le clip a changé depuis l’analyse. Relancez la détection de scènes."
            )
            return []
        if not cuts:
            self.errorOccurred.emit("Cochez au moins un changement de scène.")
            return []

        frame_us = frame_duration_us(
            self.project.settings.fps_numerator,
            self.project.settings.fps_denominator,
        )
        points = sorted(
            {
                max(0, min(round(round(item.time_us / frame_us) * frame_us), clip.duration_us))
                for item in cuts
            }
        )
        points = [
            value
            for value in points
            if value >= self.timeline_engine.MIN_CLIP_DURATION_US
            and clip.duration_us - value >= self.timeline_engine.MIN_CLIP_DURATION_US
        ]
        if not points:
            self.errorOccurred.emit(
                "Les points sélectionnés sont trop proches du bord du clip."
            )
            return []

        before = self._snapshot()
        original_start = clip.timeline_start_us
        try:
            segments = self.timeline_engine.split_clip_at_offsets(clip.id, points)
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return []

        segment_ids = [item.id for item in segments]
        self._timeline_mutated(
            f"{len(points)} changement(s) de scène découpé(s).",
            history_label="Détection de scènes",
            before=before,
            seek_position=min(original_start, self.project.timeline.duration_us),
        )
        diagnostic_log(
            "scene_cuts_applied",
            clip_id=result.clip_id,
            cuts=len(points),
            segments=len(segments),
            selected_cut_times_us=[item.time_us for item in cuts],
            snapped_cut_times_us=points,
            resulting_segments=[item.to_dict() for item in segments],
        )
        return segment_ids

    def move_clips(
        self,
        clip_ids: list[str],
        anchor_clip_id: str,
        new_start_us: int,
        new_track: int | None = None,
    ) -> None:
        anchor = self._clip(anchor_clip_id)
        if anchor is None:
            return
        if new_track is not None:
            target = int(new_track)
            if self.project.timeline.is_video_track(anchor.track) != self.project.timeline.is_video_track(target):
                self.errorOccurred.emit(
                    "Impossible de déplacer un clip entre une piste vidéo et une piste audio."
                )
                self.timelineChanged.emit(self.project.timeline)
                return
        before = self._snapshot()
        try:
            self.timeline_engine.move_clips(
                clip_ids,
                anchor_clip_id,
                int(new_start_us),
                new_anchor_track=new_track,
            )
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            self.timelineChanged.emit(self.project.timeline)
            return
        self._timeline_mutated(
            "Clip(s) déplacé(s).", history_label="Déplacement", before=before
        )

    def move_clip(self, clip_id: str, new_start_us: int) -> None:
        self.move_clips([clip_id], clip_id, new_start_us)

    def set_track_state(self, track: int, field: str, value: bool) -> None:
        before = self._snapshot()
        try:
            self.timeline_engine.set_track_state(track, field, value)
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return
        labels = {
            "locked": "Verrouillage de piste",
            "muted": "Piste muette",
            "solo": "Solo de piste",
            "visible": "Visibilité de piste",
            "graphic": "Piste graphique",
        }
        self._timeline_mutated(
            "Réglage de piste modifié.",
            history_label=labels.get(field, "Réglage de piste"),
            before=before,
            seek_position=self.playback.timeline_position_us,
        )

    def add_video_track(self) -> None:
        before = self._snapshot()
        try:
            track = self.timeline_engine.add_video_track()
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return
        number = self.project.timeline.video_track_number(track) or self.project.timeline.video_track_count
        self._timeline_mutated(
            f"Piste V{number} ajoutée.",
            history_label="Ajout d’une piste vidéo",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )

    def remove_last_video_track(self) -> None:
        before = self._snapshot()
        try:
            track = self.timeline_engine.remove_last_video_track()
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return
        number = video_track_number(track) or (self.project.timeline.video_track_count + 1)
        self._timeline_mutated(
            f"Piste V{number} supprimée.",
            history_label="Suppression d’une piste vidéo",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )

    def add_audio_track(self) -> None:
        before = self._snapshot()
        try:
            track = self.timeline_engine.add_audio_track()
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return
        self._timeline_mutated(
            f"Piste A{track - 1} ajoutée.",
            history_label="Ajout d’une piste audio",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )

    def remove_last_audio_track(self) -> None:
        before = self._snapshot()
        try:
            track = self.timeline_engine.remove_last_audio_track()
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return
        self._timeline_mutated(
            f"Piste A{track - 1} supprimée.",
            history_label="Suppression d’une piste audio",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )

    def nudge_clips(self, clip_ids: list[str], frame_count: int) -> None:
        duration = frame_duration_us(
            self.project.settings.fps_numerator,
            self.project.settings.fps_denominator,
        )
        before = self._snapshot()
        try:
            self.timeline_engine.nudge_clips(
                clip_ids, round(duration * int(frame_count))
            )
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            self.timelineChanged.emit(self.project.timeline)
            return
        self._timeline_mutated(
            "Clip(s) décalé(s).", history_label="Décalage précis", before=before
        )

    def trim_start(self, clip_id: str, new_source_in_us: int) -> None:
        clip = self._clip(clip_id)
        if clip is None:
            return
        media = self.project.media[clip.media_id]
        snapped = snap_to_frame(
            int(new_source_in_us), media.fps_numerator, media.fps_denominator
        )
        before = self._snapshot()
        try:
            self.timeline_engine.trim_start(clip_id, snapped, media.duration_us)
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            self.timelineChanged.emit(self.project.timeline)
            return
        self._timeline_mutated(
            "Début du clip raccourci.", history_label="Rognage du début", before=before
        )

    def trim_end(self, clip_id: str, new_source_out_us: int) -> None:
        clip = self._clip(clip_id)
        if clip is None:
            return
        media = self.project.media[clip.media_id]
        snapped = snap_to_frame(
            int(new_source_out_us), media.fps_numerator, media.fps_denominator
        )
        before = self._snapshot()
        try:
            self.timeline_engine.trim_end(clip_id, snapped, media.duration_us)
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            self.timelineChanged.emit(self.project.timeline)
            return
        self._timeline_mutated(
            "Fin du clip raccourcie.", history_label="Rognage de la fin", before=before
        )

    def preview_clip_volume(self, clip_id: str, volume_db: float) -> None:
        clip = self._clip(clip_id)
        if clip is None:
            return
        self.playback.preview_clip_audio(clip.id, volume_db, clip.muted)

    def set_clip_speed(
        self, clip_id: str, speed_percent: float, preserve_pitch: bool = True, *, ripple_following: bool = False
    ) -> None:
        clip = self._clip(clip_id)
        if clip is None:
            return
        before = self._snapshot()
        try:
            self.timeline_engine.set_clip_speed(
                clip_id, speed_percent, preserve_pitch=preserve_pitch, ripple_following=ripple_following
            )
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            self.timelineChanged.emit(self.project.timeline)
            return
        self._timeline_mutated(
            f"Vitesse du clip : {speed_percent:.0f} %.",
            history_label="Vitesse du clip", before=before, seek_position=self.playback.timeline_position_us
        )

    def create_freeze_frame(
        self,
        timeline_position_us: int,
        duration_us: int,
        *,
        replace_following: bool = False,
    ) -> str | None:
        position = self._snap_project_frame(timeline_position_us)
        clip = self.project.timeline.clip_at(position)
        if clip is None:
            self.errorOccurred.emit(
                "Placez la tête de lecture à l’intérieur d’un clip vidéo."
            )
            return None
        media = self.project.media.get(clip.media_id)
        if media is None or not media.has_video:
            self.errorOccurred.emit("L’arrêt sur image nécessite un clip vidéo.")
            return None
        frame_us = frame_duration_us(
            self.project.settings.fps_numerator,
            self.project.settings.fps_denominator,
        )
        snapped_duration = max(
            round(frame_us),
            snap_to_frame(
                duration_us,
                self.project.settings.fps_numerator,
                self.project.settings.fps_denominator,
            ),
        )
        before = self._snapshot()
        try:
            freeze = self.timeline_engine.create_freeze_frame(
                clip.id,
                position,
                snapped_duration,
                replace_following=replace_following,
                media_duration_us=media.duration_us,
                frame_duration_us=round(frame_us),
            )
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            self.timelineChanged.emit(self.project.timeline)
            return None
        mode = "remplacement" if replace_following else "insertion"
        self._timeline_mutated(
            f"Arrêt sur image créé ({mode}, {freeze.duration_us / 1_000_000:.2f} s).",
            history_label="Arrêt sur image",
            before=before,
            seek_position=position,
        )
        diagnostic_log(
            "freeze_frame_created",
            clip_id=freeze.id,
            source_clip_id=clip.id,
            position_us=position,
            duration_us=freeze.duration_us,
            source_us=freeze.freeze_source_us,
            mode=mode,
        )
        return freeze.id

    def add_transition(
        self,
        kind: str,
        duration_us: int,
        timeline_position_us: int,
        preferred_clip_ids: list[str] | None = None,
        preferred_track: int | None = None,
        alignment: str | None = None,
        easing: str = "smooth",
        recipe_parameters: dict | None = None,
        random_seed: int = 0,
    ) -> str | None:
        """Attach or replace a transition on the nearest video cut."""
        position = snap_to_frame(
            max(0, int(timeline_position_us)),
            self.project.settings.fps_numerator,
            self.project.settings.fps_denominator,
        )
        frame_us = frame_duration_us(
            self.project.settings.fps_numerator,
            self.project.settings.fps_denominator,
        )
        cut_tolerance_us = self._transition_tolerance_us(self.project)
        candidates = self.project.timeline.adjacent_video_cuts(
            preferred_track, tolerance_us=cut_tolerance_us
        )
        # A selected-cut track can become stale after a timeline rebuild, a
        # transition removal or a track-layout change. Retry across visible
        # video tracks before claiming that the edit point disappeared.
        if not candidates and preferred_track is not None:
            candidates = self.project.timeline.adjacent_video_cuts(
                None, tolerance_us=cut_tolerance_us
            )
        preferred = set(preferred_clip_ids or [])
        narrowed_to_selection = False
        if preferred:
            narrowed = [
                item for item in candidates
                if item[1].id in preferred or item[2].id in preferred
            ]
            if narrowed:
                candidates = narrowed
                narrowed_to_selection = True
        if not candidates:
            self.errorOccurred.emit(
                "Aucune coupe vidéo adjacente n’est disponible pour cette transition."
            )
            return None
        cut_us, outgoing, incoming = min(
            candidates, key=lambda item: abs(item[0] - position)
        )
        tolerance_us = max(150_000, round(frame_us * 3))
        # Un clip sélectionné ou une seule coupe dans la séquence : pas de
        # doute possible sur la coupe visée, même loin de la tête de lecture.
        obvious = narrowed_to_selection or len(candidates) == 1
        if abs(cut_us - position) > tolerance_us and not obvious:
            self.errorOccurred.emit(
                "Placez la tête de lecture sur une coupe entre deux clips, "
                "ou glissez la transition directement sur la coupe."
            )
            return None
        before = self._snapshot()
        try:
            transition = self.timeline_engine.add_transition(
                self.project,
                kind,
                outgoing.id,
                incoming.id,
                int(duration_us),
                alignment=alignment,
                easing=easing,
                recipe_parameters=recipe_parameters,
                random_seed=random_seed,
            )
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return None
        label = transition_label(kind)
        sound = self._place_transition_sound(kind, cut_us) if self.auto_transition_sound else ""
        self._timeline_mutated(
            f"{label} appliqué ({transition.duration_us / 1_000_000:.2f} s)."
            + (f" Son ajouté : {sound}." if sound else ""),
            history_label=f"Transition — {label}",
            before=before,
            seek_position=cut_us,
        )
        diagnostic_log(
            "transition_added",
            transition_id=transition.id,
            kind=kind,
            duration_us=transition.duration_us,
            outgoing_clip_id=outgoing.id,
            incoming_clip_id=incoming.id,
            cut_us=cut_us,
            alignment=transition.alignment,
            easing=transition.easing,
            recipe_parameters=transition.recipe_parameters,
            random_seed=transition.random_seed,
        )
        warning = self.transition_warning(transition.id)
        if warning:
            self.statusMessage.emit(warning)
        return transition.id

    def _place_transition_sound(self, kind: str, cut_us: int) -> str:
        """V0.22 : pose le son de la transition (même Ctrl+Z que la transition),
        son moment fort sur la coupe, sur une piste audio libre."""

        from cuvio.services.transition_sounds import peak_offset_us, sound_for, sound_path

        choice = sound_for(kind)
        if choice is None:
            return ""
        name, volume_db = choice
        path = sound_path(name)
        if not path.is_file():
            return ""
        try:
            media, created = self.media_library.import_file(self.project, str(path))
        except CuvioError:
            return ""
        start = max(0, int(cut_us) - peak_offset_us(str(path)))
        timeline = self.project.timeline
        # pas deux fois le même son au même endroit (transition remplacée)
        for clip in list(timeline.clips):
            if clip.media_id == media.id and abs(clip.timeline_start_us - start) < 50_000:
                return ""
        clip = None
        ids = list(timeline.audio_track_ids)
        for attempt in range(2):
            for target in ids:
                if timeline.track_state(target).locked:
                    continue
                try:
                    clip = self.timeline_engine.insert_media(
                        media, timeline_start_us=start, ripple_on_collision=False, track=target)
                    break
                except TimelineError:
                    continue
            if clip is not None or attempt:
                break
            try:
                ids = [self.timeline_engine.add_audio_track()]
            except TimelineError:
                break
        if clip is None:
            return ""
        clip.volume_db = clamp_volume_db(volume_db)
        if created:
            self.mediaChanged.emit(self.project.media)
        return media.filename.rsplit(".", 1)[0]

    def _transition_sound_clip_ids(self, cuts: list[int]) -> list[str]:
        """Sons posés automatiquement sur ces coupes (fichier du pack + moment
        fort sur la coupe, à 0,1 s près)."""

        from pathlib import Path as _Path

        from cuvio.services.transition_sounds import SOUND_FILES, peak_offset_us, sound_path

        if not cuts:
            return []
        pack = sound_path("x").parent.resolve()
        ids = []
        for clip in self.project.timeline.clips:
            media = self.project.media.get(clip.media_id)
            if media is None or media.has_video:
                continue
            source = _Path(media.source_path)
            if source.name not in SOUND_FILES:
                continue
            try:
                if source.resolve().parent != pack:
                    continue
            except OSError:
                continue
            peak = clip.timeline_start_us + peak_offset_us(str(source)) - int(clip.source_in_us)
            if any(abs(peak - int(cut)) <= 100_000 for cut in cuts):
                ids.append(clip.id)
        return ids

    def remove_transition_sounds(self) -> int:
        """V0.22.1 : retire les sons posés par les transitions (un Ctrl+Z)."""

        timeline = self.project.timeline
        cuts = []
        for transition in timeline.transitions:
            index = timeline.clip_index(transition.outgoing_clip_id)
            if index >= 0:
                cuts.append(timeline.clips[index].timeline_end_us)
        ids = self._transition_sound_clip_ids(cuts)
        if not ids:
            self.statusMessage.emit("Aucun son de transition à retirer.")
            return 0
        before = self._snapshot()
        try:
            self.timeline_engine.delete_clips(ids)
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return 0
        self._timeline_mutated(
            f"{len(ids)} son(s) de transition retiré(s).",
            history_label="Sons des transitions retirés",
            before=before,
        )
        return len(ids)

    def transition_warning(self, transition_id: str) -> str:
        """Avertit quand une transition est posée dans un même plan coupé
        en deux : les deux côtés se ressemblent trop pour la voir."""

        from cuvio.core.transitions import blends_identical_sides

        index = self.project.timeline.transition_index(str(transition_id))
        if index < 0:
            return ""
        if not blends_identical_sides(self.project, self.project.timeline.transitions[index]):
            return ""
        return ("Coupe à l’intérieur d’un même plan : les deux côtés montrent presque la même "
                "image, ce fondu / volet sera discret. Pour un effet visible, placez-le entre "
                "deux plans différents ou choisissez une transition Lumière / Mouvement rapide.")

    def set_transition_duration(self, transition_id: str, duration_us: int) -> bool:
        index = self.project.timeline.transition_index(str(transition_id))
        if index < 0:
            return False
        transition = self.project.timeline.transitions[index]
        before = self._snapshot()
        try:
            changed = self.timeline_engine.set_transition_duration(
                self.project, str(transition_id), int(duration_us)
            )
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return False
        self._timeline_mutated(
            f"Durée de la transition : {changed.duration_us / 1_000_000:.2f} s.",
            history_label="Durée de transition",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )
        return True

    def set_transition_properties(
        self,
        transition_id: str,
        *,
        kind: str,
        duration_us: int,
        alignment: str,
        easing: str,
        recipe_parameters: dict | None = None,
        random_seed: int = 0,
    ) -> bool:
        index = self.project.timeline.transition_index(str(transition_id))
        if index < 0:
            return False
        before = self._snapshot()
        try:
            changed = self.timeline_engine.set_transition_properties(
                self.project,
                str(transition_id),
                kind=str(kind),
                duration_us=int(duration_us),
                alignment=str(alignment),
                easing=str(easing),
                recipe_parameters=recipe_parameters,
                random_seed=random_seed,
            )
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return False
        label = transition_label(changed.kind)
        self._timeline_mutated(
            f"{label} mis à jour ({changed.duration_us / 1_000_000:.2f} s).",
            history_label="Propriétés de transition",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )
        diagnostic_log(
            "transition_properties_changed",
            transition_id=changed.id,
            kind=changed.kind,
            duration_us=changed.duration_us,
            alignment=changed.alignment,
            easing=changed.easing,
            recipe_parameters=changed.recipe_parameters,
            random_seed=changed.random_seed,
        )
        return True

    def remove_transition(self, transition_id: str) -> bool:
        index = self.project.timeline.transition_index(str(transition_id))
        if index < 0:
            return False
        transition = self.project.timeline.transitions[index]
        cut = self.project.timeline.clips[
            self.project.timeline.clip_index(transition.outgoing_clip_id)
        ].timeline_end_us
        before = self._snapshot()
        try:
            removed = self.timeline_engine.remove_transition(str(transition_id))
            # V0.22.1 : son posé avec la transition → parti avec elle
            sounds = self._transition_sound_clip_ids([cut])
            if sounds:
                self.timeline_engine.delete_clips(sounds)
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return False
        label = transition_label(removed.kind)
        self._timeline_mutated(
            f"{label} supprimé.",
            history_label="Suppression de transition",
            before=before,
            seek_position=cut,
        )
        diagnostic_log("transition_removed", transition_id=removed.id, kind=removed.kind)
        return True

    def set_clip_volume(self, clip_id: str, volume_db: float) -> None:
        clip = self._clip(clip_id)
        if clip is None:
            return
        value = clamp_volume_db(volume_db)
        if (
            not clip.has_property_animation("volume_db")
            and clip.volume_db == value
        ):
            self.playback.refresh_audio_settings()
            return
        before = self._snapshot()
        if clip.has_property_animation("volume_db"):
            relative_time = self._clip_relative_frame_time(clip)
            existing = next(
                (
                    item
                    for item in clip.keyframes_for("volume_db")
                    if item.time_us == relative_time
                ),
                None,
            )
            self.timeline_engine.set_property_keyframe(
                clip_id,
                "volume_db",
                relative_time,
                value,
                existing.interpolation if existing is not None else "smooth",
            )
        else:
            self.timeline_engine.set_clip_audio(clip_id, volume_db=value)
        self._audio_mutated(
            "Volume du clip modifié.", history_label="Volume du clip", before=before
        )

    def set_clip_muted(self, clip_id: str, muted: bool) -> None:
        clip = self._clip(clip_id)
        if clip is None or clip.muted == bool(muted):
            return
        before = self._snapshot()
        self.timeline_engine.set_clip_audio(clip_id, muted=muted)
        message = "Son du clip coupé." if muted else "Son du clip réactivé."
        self._audio_mutated(message, history_label="Mute du clip", before=before)

    def reset_clip_audio(self, clip_id: str) -> None:
        clip = self._clip(clip_id)
        if clip is None:
            return
        if (
            clip.volume_db == 0.0
            and not clip.muted
            and not clip.has_property_animation("volume_db")
        ):
            self.playback.refresh_audio_settings()
            return
        before = self._snapshot()
        self.timeline_engine.clear_property_keyframes(clip_id, "volume_db")
        self.timeline_engine.set_clip_audio(clip_id, volume_db=0.0, muted=False)
        self._audio_mutated(
            "Réglages audio réinitialisés.",
            history_label="Réinitialisation audio",
            before=before,
        )

    # ------------------------------------------------ son de la voix (V0.13.5)
    def audio_target_clips(self, clip_ids=None, *, voices: bool | None = None) -> list:
        """Clips concernés : la sélection, sinon tous les clips avec du son.
        ``voices`` : seulement les voix (True) ou seulement les fonds (False)."""

        from cuvio.services.voice_audio import is_background_clip, is_voice_clip

        wanted = set(clip_ids or [])
        clips = [clip for clip in self.project.timeline.clips
                 if (not wanted or clip.id in wanted)
                 and (media := self.project.media.get(clip.media_id)) is not None
                 and media.has_audio]
        if voices is True:
            clips = [clip for clip in clips if is_voice_clip(self.project, clip)]
        elif voices is False:
            clips = [clip for clip in clips if is_background_clip(self.project, clip)]
        return clips

    def apply_clean_voice(self, clip_ids, settings: dict | None = None) -> int:
        """« Voix propre » sur les clips de voix choisis. Un seul Ctrl+Z."""

        from cuvio.core.audio_enhancement import normalized_voice_settings

        clips = self.audio_target_clips(clip_ids, voices=None if clip_ids else True)
        if not clips:
            self.errorOccurred.emit("Aucun clip avec une voix à traiter.")
            return 0
        values = normalized_voice_settings(settings)
        before = self._snapshot()
        for clip in clips:
            clip.voice_enhancement_enabled = True
            clip.voice_settings = dict(values)
        diagnostic_log("clean_voice_applied", clips=len(clips), settings=values)
        self._timeline_mutated(
            f"Voix propre sur {len(clips)} clip(s).", history_label="Voix propre",
            before=before, seek_position=self.playback.timeline_position_us)
        return len(clips)

    def remove_clean_voice(self, clip_ids) -> int:
        clips = [clip for clip in self.audio_target_clips(clip_ids)
                 if clip.voice_enhancement_enabled]
        if not clips:
            return 0
        before = self._snapshot()
        for clip in clips:
            clip.voice_enhancement_enabled = False
            clip.voice_settings = {}
        self._timeline_mutated(
            f"Voix propre retirée de {len(clips)} clip(s).",
            history_label="Voix propre retirée", before=before,
            seek_position=self.playback.timeline_position_us)
        return len(clips)

    def apply_music_ducking(self, speech_ranges, *, depth_db: float = -15.0,
                            fade_us: int = 800_000, clip_ids=None) -> int:
        """Musique sous la voix : images-clés de volume visibles et modifiables
        sur chaque son de fond (musique, ambiance, bruitages). Un seul Ctrl+Z."""

        from cuvio.services.voice_audio import ducking_points

        backgrounds = self.audio_target_clips(clip_ids, voices=False)
        if not backgrounds:
            self.errorOccurred.emit(
                "Aucune musique ni son de fond à baisser (un son sans image, hors voix).")
            return 0
        before = self._snapshot()
        changed = 0
        try:
            for clip in backgrounds:
                if clip.ducked_under_voice and clip.keyframes_for("volume_db"):
                    first_points = [float(k.value) for k in clip.keyframes_for("volume_db")]
                    base = max(first_points)
                else:
                    base = float(clip.volume_db)
                self.timeline_engine.clear_property_keyframes(clip.id, "volume_db")
                clip.volume_db = base
                clip.ducked_under_voice = False
                points = ducking_points(clip, list(speech_ranges), base_db=base,
                                        depth_db=float(depth_db), fade_us=int(fade_us))
                if not points:
                    continue
                for time_us, value in points:
                    self.timeline_engine.set_property_keyframe(
                        clip.id, "volume_db", int(time_us), float(value), "linear")
                clip.ducked_under_voice = True
                changed += 1
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return 0
        diagnostic_log("music_ducking_applied", clips=changed, ranges=len(list(speech_ranges)),
                       depth_db=float(depth_db), fade_ms=round(int(fade_us) / 1000))
        if not changed:
            self.statusMessage.emit("Aucun passage parlé pendant la musique.")
            return 0
        self._timeline_mutated(
            f"Musique sous la voix : {changed} clip(s), {depth_db:+.0f} dB.",
            history_label="Musique sous la voix", before=before,
            seek_position=self.playback.timeline_position_us)
        return changed

    def remove_music_ducking(self, clip_ids=None) -> int:
        clips = [clip for clip in self.audio_target_clips(clip_ids) if clip.ducked_under_voice]
        if not clips:
            return 0
        before = self._snapshot()
        for clip in clips:
            keys = clip.keyframes_for("volume_db")
            base = max((float(k.value) for k in keys), default=float(clip.volume_db))
            self.timeline_engine.clear_property_keyframes(clip.id, "volume_db")
            clip.volume_db = base
            clip.ducked_under_voice = False
        self._timeline_mutated(
            "Musique sous la voix retirée.", history_label="Musique sous la voix retirée",
            before=before, seek_position=self.playback.timeline_position_us)
        return len(clips)

    def apply_loudness(self, measurements: dict) -> int:
        """Volume perçu égalisé : gain de chaque clip vers sa cible (−16 LUFS
        pour une voix, −24 LUFS pour une musique). Un seul Ctrl+Z."""

        from cuvio.core.audio import clamp_volume_db
        from cuvio.services.voice_audio import loudness_target

        before = self._snapshot()
        changed, short = 0, []
        for clip_id, lufs in measurements.items():
            clip = self._clip(clip_id)
            if clip is None or lufs is None:
                continue
            if isinstance(lufs, dict):
                # V0.13.6 : voix propre : gain réglé dans la chaîne de la voix.
                clip.loudness_lufs = float(lufs.get("after_lufs") or lufs["lufs"])
                clip.voice_settings = dict(clip.voice_settings,
                                           gain_db=float(lufs["voice_gain_db"]))
                changed += 1
                continue
            clip.loudness_lufs = float(lufs)
            wanted = loudness_target(self.project, clip) - float(lufs)
            gain = clamp_volume_db(round(wanted, 1))
            if wanted - gain > 1.0:
                short.append(round(wanted - gain, 1))
            if clip.keyframes_for("volume_db"):
                # Garde la forme (musique baissée sous la voix) : tout décale.
                delta = gain - float(clip.volume_db)
                for key in clip.keyframes_for("volume_db"):
                    key.value = clamp_volume_db(float(key.value) + delta)
            clip.volume_db = gain
            changed += 1
        if not changed:
            return 0
        diagnostic_log("loudness_applied", clips=changed, measurements=measurements,
                       missing_db=short)
        message = f"Volume égalisé sur {changed} clip(s)."
        if short:
            message += (f" Certains restent trop faibles (+6 dB au plus, il manque "
                        f"{max(short):g} dB) : applique-leur « Voix propre » puis égalise "
                        "de nouveau.")
        self._timeline_mutated(message, history_label="Volume égalisé", before=before,
                               seek_position=self.playback.timeline_position_us)
        return changed

    def set_voice_enhancement(self, clip_id: str, enabled: bool) -> None:
        clip = self._clip(clip_id)
        if clip is None or clip.voice_enhancement_enabled == bool(enabled):
            return
        media = self.project.media.get(clip.media_id)
        if media is None or not media.has_audio:
            self.errorOccurred.emit("Ce clip ne contient aucune piste audio.")
            return
        before = self._snapshot()
        try:
            self.timeline_engine.set_voice_enhancement(clip_id, bool(enabled))
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return
        if enabled:
            message = "Amélioration audio activée : voix nettoyée et ducking automatique."
            label = "Amélioration audio"
        else:
            message = "Amélioration audio désactivée."
            label = "Désactivation de l’amélioration audio"
        diagnostic_log(
            "voice_enhancement_changed",
            clip_id=clip.id,
            media_id=clip.media_id,
            enabled=bool(enabled),
            track=clip.track,
            timeline_start_us=clip.timeline_start_us,
            timeline_end_us=clip.timeline_start_us + clip.duration_us,
            voice_filters=list(VOICE_ENHANCEMENT_FILTERS),
            ducking_filter=DUCKING_FILTER,
            overlapping_background_clip_ids=[
                item.id
                for item in self.project.timeline.clips
                if item.id != clip.id
                and item.timeline_start_us < clip.timeline_start_us + clip.duration_us
                and item.timeline_start_us + item.duration_us > clip.timeline_start_us
                and (
                    (other_media := self.project.media.get(item.media_id)) is not None
                    and other_media.has_audio
                )
            ],
        )
        self._audio_mutated(message, history_label=label, before=before)

    def set_clip_transform(self, clip_id: str, values: dict[str, float]) -> None:
        clip = self._clip(clip_id)
        if clip is None:
            return
        before = self._snapshot()
        try:
            relative_time = self._clip_relative_frame_time(clip)
            static_values: dict[str, float] = {}
            for property_name, value in values.items():
                if property_name not in {
                    "position_x",
                    "position_y",
                    "scale_percent",
                    "rotation_degrees",
                    "opacity_percent",
                }:
                    continue
                if clip.has_property_animation(property_name):
                    existing = next(
                        (
                            item
                            for item in clip.keyframes_for(property_name)
                            if item.time_us == relative_time
                        ),
                        None,
                    )
                    self.timeline_engine.set_property_keyframe(
                        clip_id,
                        property_name,
                        relative_time,
                        float(value),
                        (
                            existing.interpolation
                            if existing is not None
                            else "smooth"
                        ),
                    )
                else:
                    static_values[property_name] = value
            if static_values:
                self.timeline_engine.set_clip_transform(clip_id, **static_values)
        except (TimelineError, TypeError) as exc:
            self.errorOccurred.emit(str(exc))
            return
        self._timeline_mutated(
            "Transformation vidéo modifiée.",
            history_label="Transformation vidéo",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )

    def preview_clip_color(self, clip_id: str, values: dict[str, float]) -> None:
        if self._direct_edit_clip_id != str(clip_id):
            self.begin_direct_visual_edit(clip_id)
        try:
            self._apply_direct_color(clip_id, values)
        except (TimelineError, TypeError, ValueError) as exc:
            self.errorOccurred.emit(str(exc))
            return
        self.playback.refresh_current_frame()

    def commit_clip_color(self, clip_id: str, values: dict[str, float]) -> None:
        if self._direct_edit_clip_id != str(clip_id):
            self.begin_direct_visual_edit(clip_id)
        before = self._direct_edit_before
        try:
            self._apply_direct_color(clip_id, values)
        except (TimelineError, TypeError, ValueError) as exc:
            self.errorOccurred.emit(str(exc))
            self._clear_direct_edit()
            return
        self._clear_direct_edit()
        if before is None or before == self._snapshot():
            self.playback.refresh_current_frame()
            return
        clip = self._clip(clip_id)
        self._timeline_mutated(
            "Correction couleur modifiée.",
            history_label="Correction couleur",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )
        if clip is not None:
            diagnostic_log(
                "color_correction_applied",
                clip_id=clip.id,
                enabled=clip.color_correction_enabled,
                values={name: getattr(clip, name) for name in COLOR_PROPERTY_NAMES},
                animated={
                    name: [item.to_dict() for item in clip.keyframes_for(name)]
                    for name in COLOR_PROPERTY_NAMES
                    if clip.keyframes_for(name)
                },
            )

    def set_clip_color_enabled(self, clip_id: str, enabled: bool) -> None:
        clip = self._clip(clip_id)
        if clip is None or clip.color_correction_enabled == bool(enabled):
            return
        before = self._snapshot()
        try:
            self.timeline_engine.set_clip_color(clip_id, enabled=enabled)
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return
        self._timeline_mutated(
            "Correction couleur activée." if enabled else "Correction couleur masquée.",
            history_label="Activation de la couleur",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )

    def reset_clip_color(self, clip_id: str, property_name: str = "") -> None:
        clip = self._clip(clip_id)
        if clip is None:
            return
        names = (
            (property_name,)
            if property_name in COLOR_PROPERTY_DEFAULTS
            else COLOR_PROPERTY_NAMES
        )
        before = self._snapshot()
        try:
            for name in names:
                self.timeline_engine.clear_property_keyframes(clip_id, name)
                self.timeline_engine.set_clip_color(
                    clip_id,
                    **{name: COLOR_PROPERTY_DEFAULTS[name]},
                )
            if not property_name:
                self.timeline_engine.set_clip_color(clip_id, enabled=True)
        except (TimelineError, TypeError, ValueError) as exc:
            self.errorOccurred.emit(str(exc))
            return
        self._timeline_mutated(
            "Réglage couleur réinitialisé." if property_name else "Correction couleur réinitialisée.",
            history_label="Réinitialisation couleur",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )

    def available_luts(self) -> list[dict[str, str]]:
        return [
            {"name": item.name, "path": str(item.path)}
            for item in self.lut_library.list_luts()
        ]

    def import_clip_lut(self, clip_id: str, source: str | Path) -> None:
        clip = self._clip(clip_id)
        if clip is None:
            return
        media = self.project.media.get(clip.media_id)
        if media is None or not media.has_video:
            return
        try:
            imported = self.lut_library.import_lut(source)
        except CuvioError as exc:
            self.errorOccurred.emit(str(exc))
            return
        before = self._snapshot()
        try:
            self.timeline_engine.set_clip_lut(
                clip_id,
                path=str(imported.path),
                name=imported.name,
                enabled=True,
                intensity_percent=100.0,
            )
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return
        self.lutLibraryChanged.emit(self.available_luts())
        self._timeline_mutated(
            f"LUT « {imported.name} » appliquée.",
            history_label="Import d’une LUT",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )
        diagnostic_log(
            "lut_imported",
            clip_id=clip_id,
            lut_name=imported.name,
            lut_path=str(imported.path),
            cube_size=imported.cube_size,
        )

    def relink_clip_lut(self, clip_id: str, source: str | Path) -> None:
        clip = self._clip(clip_id)
        if clip is None:
            return
        try:
            imported = self.lut_library.import_lut(source)
        except CuvioError as exc:
            self.errorOccurred.emit(str(exc))
            return
        before = self._snapshot()
        try:
            # Relinking repairs the file reference without changing the
            # creative choice already stored in the project.
            self.timeline_engine.set_clip_lut(
                clip_id,
                path=str(imported.path),
                name=imported.name,
            )
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return
        self.lutLibraryChanged.emit(self.available_luts())
        self._timeline_mutated(
            f"LUT « {imported.name} » retrouvée.",
            history_label="Relocalisation d’une LUT",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )
        diagnostic_log(
            "lut_relinked",
            clip_id=clip_id,
            lut_name=imported.name,
            lut_path=str(imported.path),
            cube_size=imported.cube_size,
        )

    def select_clip_lut(self, clip_id: str, path: str) -> None:
        clip = self._clip(clip_id)
        if clip is None:
            return
        if not path:
            self.clear_clip_lut(clip_id)
            return
        try:
            selected = self.lut_library.inspect(path)
        except CuvioError as exc:
            self.errorOccurred.emit(str(exc))
            return
        if (
            clip.lut_path == str(selected.path)
            and clip.lut_name == selected.name
        ):
            return
        before = self._snapshot()
        try:
            self.timeline_engine.set_clip_lut(
                clip_id,
                path=str(selected.path),
                name=selected.name,
                enabled=True,
            )
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return
        self._timeline_mutated(
            f"LUT « {selected.name} » sélectionnée.",
            history_label="Changement de LUT",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )

    def clear_clip_lut(self, clip_id: str) -> None:
        clip = self._clip(clip_id)
        if clip is None or not clip.lut_path:
            return
        before = self._snapshot()
        try:
            self.timeline_engine.set_clip_lut(
                clip_id,
                path="",
                name="",
                enabled=True,
                intensity_percent=100.0,
            )
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return
        self._timeline_mutated(
            "LUT retirée du clip.",
            history_label="Suppression de la LUT",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )

    def set_clip_lut_enabled(self, clip_id: str, enabled: bool) -> None:
        clip = self._clip(clip_id)
        if clip is None or clip.lut_enabled == bool(enabled):
            return
        before = self._snapshot()
        try:
            self.timeline_engine.set_clip_lut(clip_id, enabled=enabled)
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return
        self._timeline_mutated(
            "LUT activée." if enabled else "LUT masquée.",
            history_label="Activation de la LUT",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )

    def preview_clip_lut_intensity(self, clip_id: str, value: float) -> None:
        if self._direct_edit_clip_id != str(clip_id):
            self.begin_direct_visual_edit(clip_id)
        try:
            self.timeline_engine.set_clip_lut(
                clip_id,
                intensity_percent=float(value),
            )
        except (TimelineError, TypeError, ValueError) as exc:
            self.errorOccurred.emit(str(exc))
            return
        self.playback.refresh_current_frame()

    def commit_clip_lut_intensity(self, clip_id: str, value: float) -> None:
        if self._direct_edit_clip_id != str(clip_id):
            self.begin_direct_visual_edit(clip_id)
        before = self._direct_edit_before
        try:
            self.timeline_engine.set_clip_lut(
                clip_id,
                intensity_percent=float(value),
            )
        except (TimelineError, TypeError, ValueError) as exc:
            self.errorOccurred.emit(str(exc))
            self._clear_direct_edit()
            return
        self._clear_direct_edit()
        if before is None or before == self._snapshot():
            self.playback.refresh_current_frame()
            return
        self._timeline_mutated(
            "Intensité de la LUT modifiée.",
            history_label="Intensité de la LUT",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )

    def copy_clip_color(self, clip_id: str) -> None:
        clip = self._clip(clip_id)
        if clip is None:
            return
        self._color_clipboard = {
            "enabled": clip.color_correction_enabled,
            "lut_path": clip.lut_path,
            "lut_name": clip.lut_name,
            "lut_enabled": clip.lut_enabled,
            "lut_intensity_percent": clip.lut_intensity_percent,
            **{name: float(getattr(clip, name)) for name in COLOR_PROPERTY_NAMES},
            "keyframes": {
                name: [item.to_dict() for item in clip.keyframes_for(name)]
                for name in COLOR_PROPERTY_NAMES
                if clip.keyframes_for(name)
            },
        }
        self.statusMessage.emit("Correction couleur copiée.")

    def paste_clip_color(self, clip_id: str) -> None:
        self.paste_clip_color_to_clips([clip_id])

    def paste_clip_color_to_clips(self, clip_ids: list[str]) -> None:
        if self._color_clipboard is None:
            self.statusMessage.emit("Aucune correction couleur n’a encore été copiée.")
            return
        clips = [
            self.project.timeline.clips[index]
            for clip_id in dict.fromkeys(str(item) for item in clip_ids)
            if (index := self.project.timeline.clip_index(clip_id)) >= 0
            and self.project.media.get(self.project.timeline.clips[index].media_id) is not None
            and self.project.media[self.project.timeline.clips[index].media_id].has_video
        ]
        if not clips:
            self.statusMessage.emit("Sélectionnez au moins un clip vidéo.")
            return
        before = self._snapshot()
        values = deepcopy(self._color_clipboard)
        try:
            for clip in clips:
                self.timeline_engine.set_clip_color(
                    clip.id,
                    enabled=bool(values.get("enabled", True)),
                    **{name: float(values[name]) for name in COLOR_PROPERTY_NAMES},
                )
                self.timeline_engine.set_clip_lut(
                    clip.id,
                    path=str(values.get("lut_path", "")),
                    name=str(values.get("lut_name", "")),
                    enabled=bool(values.get("lut_enabled", True)),
                    intensity_percent=float(
                        values.get("lut_intensity_percent", 100.0)
                    ),
                )
                for name in COLOR_PROPERTY_NAMES:
                    self.timeline_engine.clear_property_keyframes(clip.id, name)
                raw_keyframes = values.get("keyframes", {})
                if isinstance(raw_keyframes, dict):
                    for name, items in raw_keyframes.items():
                        if name not in COLOR_PROPERTY_DEFAULTS or not isinstance(items, list):
                            continue
                        clip.property_keyframes[name] = [
                            PropertyKeyframe.from_dict(item, name)
                            for item in items
                            if isinstance(item, dict)
                        ]
                clip.clamp_keyframes()
        except (TimelineError, TypeError, ValueError, KeyError) as exc:
            self.errorOccurred.emit(f"Impossible de coller la couleur : {exc}")
            return
        self._timeline_mutated(
            f"Correction couleur appliquée à {len(clips)} clip(s).",
            history_label="Collage de la couleur",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )

    # Propriétés animées affichées dans « Effets du clip » (V0.13.3).
    from cuvio.core.clip_effects import MOTION_GROUPS

    def remove_clip_animation(self, clip_id: str, group: str) -> bool:
        """Retire une animation (zoom, déplacement…) posée par un effet
        combiné ou à la main : la valeur revient à celle d'avant l'animation.
        Un seul Ctrl+Z."""

        clip = self._clip(clip_id)
        spec = next((item for item in self.MOTION_GROUPS if item[0] == group), None)
        if clip is None or spec is None:
            return False
        before = self._snapshot()
        try:
            for name in spec[2]:
                keys = clip.keyframes_for(name)
                if not keys:
                    continue
                first_value = float(keys[0].value)
                self.timeline_engine.clear_property_keyframes(clip.id, name)
                if hasattr(clip, name):
                    try:
                        setattr(clip, name, first_value)
                    except (AttributeError, TypeError, ValueError):
                        pass
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return False
        if not any(clip.property_changes_over_time(n)
                   for _g, _l, names in self.MOTION_GROUPS for n in names) \
                and not clip.effects:
            clip.applied_recipes = []
        self._timeline_mutated(
            f"{spec[1]} retiré.", history_label=f"{spec[1]} retiré", before=before,
            seek_position=self.playback.timeline_position_us)
        return True

    def apply_automatic_color(
        self,
        clip_id: str,
        values: dict[str, float],
        *,
        intensity_percent: float = 50.0,
    ) -> None:
        clip = self._clip(clip_id)
        if clip is None:
            return
        applied_values = blend_automatic_color(values, intensity_percent)
        before = self._snapshot()
        try:
            for name in COLOR_PROPERTY_NAMES:
                self.timeline_engine.clear_property_keyframes(clip_id, name)
            self.timeline_engine.set_clip_color(
                clip_id,
                enabled=True,
                **applied_values,
            )
        except (TimelineError, TypeError, ValueError) as exc:
            self.errorOccurred.emit(str(exc))
            return
        self._timeline_mutated(
            "Correction automatique appliquée ; tous les réglages restent modifiables.",
            history_label="Couleur automatique",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )
        diagnostic_log(
            "automatic_color_applied",
            clip_id=clip.id,
            media_id=clip.media_id,
            intensity_percent=max(0.0, min(100.0, float(intensity_percent))),
            suggested_values={
                name: float(values.get(name, default))
                for name, default in COLOR_PROPERTY_DEFAULTS.items()
            },
            values={name: float(getattr(clip, name)) for name in COLOR_PROPERTY_NAMES},
        )

    def set_clip_crop(self, clip_id: str, values: dict[str, object]) -> None:
        clip = self._clip(clip_id)
        if clip is None:
            return
        media = self.project.media.get(clip.media_id)
        if media is None or not media.has_video:
            return
        before = self._snapshot()
        ratio = str(values.get("crop_ratio", clip.crop_ratio))
        if ratio != "free" and ratio != clip.crop_ratio:
            left, right, top, bottom = crop_for_ratio(
                media.width,
                media.height,
                ratio,
            )
        else:
            left = float(values.get("crop_left_percent", clip.crop_left_percent))
            right = float(values.get("crop_right_percent", clip.crop_right_percent))
            top = float(values.get("crop_top_percent", clip.crop_top_percent))
            bottom = float(values.get("crop_bottom_percent", clip.crop_bottom_percent))
        try:
            self.timeline_engine.set_clip_crop(
                clip_id,
                left_percent=left,
                right_percent=right,
                top_percent=top,
                bottom_percent=bottom,
                ratio=ratio,
            )
        except (TimelineError, TypeError, ValueError) as exc:
            self.errorOccurred.emit(str(exc))
            return
        self._timeline_mutated(
            "Recadrage modifié.",
            history_label="Recadrage",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )

    def set_clip_flips(self, clip_id: str, values: dict[str, bool]) -> None:
        clip = self._clip(clip_id)
        if clip is None:
            return
        before = self._snapshot()
        try:
            self.timeline_engine.set_clip_flips(
                clip_id,
                horizontal=values.get("flip_horizontal"),
                vertical=values.get("flip_vertical"),
            )
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return
        self._timeline_mutated(
            "Retournement du média modifié.",
            history_label="Retournement",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )

    # -- V0.10.0 : pile d'effets ------------------------------------------

    def add_clip_effect(self, clip_ids: list[str], kind: str) -> None:
        ids = [cid for cid in clip_ids if self._clip(cid) is not None]
        if not ids:
            return
        before = self._snapshot()
        try:
            for clip_id in ids:
                self.timeline_engine.add_clip_effect(clip_id, kind)
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return
        self._timeline_mutated(
            "Effet ajouté.",
            history_label="Ajout d’un effet",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )

    def update_clip_effect(
        self,
        clip_id: str,
        effect_id: str,
        *,
        amount: float | None = None,
        enabled: bool | None = None,
    ) -> None:
        clip = self._clip(clip_id)
        if clip is None:
            return
        before = self._snapshot()
        try:
            effect = clip.effect(effect_id)
            if (
                amount is not None
                and effect is not None
                and clip.has_property_animation(effect.property_name)
            ):
                # Intensité animée : on règle l'image-clé sous la tête de lecture.
                relative = self._clip_relative_frame_time(
                    clip, self.playback.timeline_position_us
                )
                self.timeline_engine.set_property_keyframe(
                    clip_id, effect.property_name, relative, float(amount),
                    next(
                        (k.interpolation for k in clip.keyframes_for(effect.property_name)
                         if k.time_us == relative),
                        "smooth",
                    ),
                )
            else:
                self.timeline_engine.update_clip_effect(
                    clip_id, effect_id, amount=amount, enabled=enabled
                )
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return
        self._timeline_mutated(
            "Effet modifié.",
            history_label="Réglage d’effet",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )

    def recipe_target_clip(self, clip_ids: list[str] | None = None):
        """Clip visé par un effet combiné : la sélection, sinon le clip vidéo
        le plus haut sous la tête de lecture."""

        position = self.playback.timeline_position_us
        timeline = self.project.timeline
        for clip_id in clip_ids or []:
            clip = self._clip(clip_id)
            # V0.10.5 : seulement un clip VIDÉO (la musique sélectionnée avec
            # Ctrl+clic recevait le zoom de « Zoom sur les temps »).
            media = self.project.media.get(clip.media_id) if clip is not None else None
            if (
                clip is not None
                and timeline.is_video_track(clip.track)
                and media is not None and media.has_video
                and clip.timeline_start_us <= position < clip.timeline_end_us
            ):
                return clip
        candidates = [
            clip for clip in timeline.clips
            if timeline.is_video_track(clip.track)
            and clip.timeline_start_us <= position < clip.timeline_end_us
            and self.project.media.get(clip.media_id) is not None
            and self.project.media[clip.media_id].has_video
        ]
        if not candidates:
            return None
        order = list(timeline.video_track_ids)
        return max(candidates, key=lambda clip: order.index(clip.track) if clip.track in order else -1)

    def add_library_sound_with_effect(
        self, path: str, recipe_key: str, position_us: int | None = None,
    ) -> bool:
        """V0.17.3 : un son de l'onglet Sons posé AVEC un effet (Secousse,
        Flash, Zoom dramatique…) sur la vidéo à cet endroit. Le son choisi
        remplace le bruitage de l'effet. Un seul Ctrl+Z. Sans vidéo à cet
        endroit, le son est posé seul."""

        if position_us is not None:
            self.playback.seek_timeline(max(0, int(position_us)))
        position = int(self.playback.timeline_position_us if position_us is None
                       else max(0, int(position_us)))
        if self.recipe_target_clip(None) is None:
            placed = self.add_library_files([str(path)], position)
            if placed:
                self.statusMessage.emit("Pas de vidéo à cet endroit : son posé sans effet.")
            return False
        return self.apply_effect_recipe(recipe_key, None, scope="tete", sound_path=str(path))

    def apply_effect_recipe(
        self,
        recipe_key: str,
        clip_ids: list[str] | None = None,
        *,
        intensity: str = "normal",
        duration_us: int | None = None,
        with_sound: bool = True,
        scope: str = "auto",
        motion_blur: bool = False,
        zoom_percent: float | None = None,
        sound_path: str | None = None,
    ) -> bool:
        """Voir ``_apply_effect_recipe`` ; ``sound_path`` (V0.17.3) remplace
        le bruitage de l'effet par ce son, posé entier au début de l'effet."""

        self._recipe_sound_path = str(sound_path) if sound_path else None
        try:
            return self._apply_effect_recipe(
                recipe_key, clip_ids, intensity=intensity, duration_us=duration_us,
                with_sound=with_sound, scope=scope, motion_blur=motion_blur,
                zoom_percent=zoom_percent,
            )
        finally:
            self._recipe_sound_path = None

    def _apply_effect_recipe(
        self,
        recipe_key: str,
        clip_ids: list[str] | None = None,
        *,
        intensity: str = "normal",
        duration_us: int | None = None,
        with_sound: bool = True,
        scope: str = "auto",
        motion_blur: bool = False,
        zoom_percent: float | None = None,
    ) -> bool:
        """Pose un effet combiné (un seul Ctrl+Z).

        V0.10.5 — choix AUTOMATIQUE selon la sélection (``scope="auto"``) :
        - effet d'ambiance (``recipe.durable`` : VHS, Cinéma, Sous l'eau,
          Flashback, Ken Burns, effets sur la musique) : chaque clip vidéo
          sélectionné, en entier ; sans sélection, le clip sous la tête ;
        - effet ponctuel (Punch, Zooms, Glitch…) : à la tête de lecture si
          elle est dans un clip sélectionné (sans déborder de ce clip), sinon
          au début de chaque clip sélectionné ; sans sélection, à la tête de
          lecture, en continuant sur les clips suivants si besoin (V0.10.2).

        ``scope`` « tete » ou « clips » force l'un des deux modes (tests,
        actions groupées).
        """

        from cuvio.core.effect_recipes import INTENSITY_FACTORS, RECIPES

        recipe = RECIPES.get(recipe_key)
        if recipe is None:
            self.errorOccurred.emit("Cet effet combiné n’existe pas.")
            return False
        factor = INTENSITY_FACTORS.get(intensity, 1.0)
        # V0.10.6 : zoom choisi (Zoom alterné…) pour « Alterné sur les temps ».
        self._alternate_tight = None
        if zoom_percent and recipe.beat_pattern == "alterne":
            self._alternate_tight = max(1.01, float(zoom_percent) / 100.0)
            factor = 1.0
        frame = frame_duration_us(
            self.project.settings.fps_numerator, self.project.settings.fps_denominator
        )
        music_ids = [
            cid for cid in clip_ids or []
            if (c := self._clip(cid)) is not None
            and not self.project.timeline.is_video_track(c.track)
        ]
        selected = [
            c for c in self._selected_video_clips(clip_ids, fallback=False)
        ]
        playhead = self.playback.timeline_position_us
        if scope == "auto":
            if recipe.durable or recipe.whole_clip:
                scope = "clips"
            elif selected and not recipe.freeze:
                inside = next(
                    (c for c in selected
                     if c.timeline_start_us <= playhead < c.timeline_end_us),
                    None,
                )
                if inside is not None:
                    scope = "tete_clip"
                    selected = [inside]
                else:
                    scope = "debut_clips"
            else:
                scope = "tete"
        if recipe.whole_clip and not recipe.freeze:
            scope = "clips"
        if scope in ("clips", "debut_clips") and not recipe.freeze:
            clips = selected or self._selected_video_clips(clip_ids)
            if not clips:
                self.errorOccurred.emit("Sélectionnez un ou plusieurs clips vidéo.")
                return False
            if scope == "clips":
                runs = [
                    (clip, clip.timeline_start_us,
                     min(clip.duration_us, int(duration_us)) if duration_us
                     else clip.duration_us,
                     False)
                    for clip in clips
                ]
            else:
                runs = [
                    (clip, clip.timeline_start_us,
                     int(duration_us or recipe.default_duration_us), False)
                    for clip in clips
                ]
        elif scope == "tete_clip":
            runs = [(selected[0], playhead,
                     int(duration_us or recipe.default_duration_us), False)]
        else:
            clip = self.recipe_target_clip(clip_ids)
            if clip is None:
                self.errorOccurred.emit(
                    "Placez la tête de lecture sur un clip vidéo pour appliquer l’effet."
                )
                return False
            runs = [(clip, self.playback.timeline_position_us,
                     int(duration_us or recipe.default_duration_us), True)]
        before = self._snapshot()
        touched: list = []
        notes: list[str] = []
        try:
            for index, (clip, position, length, span) in enumerate(runs):
                targets, note = self._apply_recipe_once(
                    recipe, clip, position, max(frame * 4, length), factor, frame,
                    with_sound=with_sound, span=span, music_ids=music_ids,
                    variant=self._clip_order_index(clip) if recipe.alternate_direction
                    else index,
                    motion_blur=motion_blur,
                )
                touched.extend(targets)
                if note and note not in notes:
                    notes.append(note)
        except (TimelineError, RuntimeError, ValueError) as exc:
            self._restore_snapshot(before)
            self._emit_full_project()
            self.errorOccurred.emit(str(exc))
            return False
        position = runs[0][1]
        diagnostic_log(
            "effect_recipe_applied",
            recipe=recipe_key, clip_id=runs[0][0].id, intensity=intensity, scope=scope,
            position_us=position, clips=len(touched), sound=bool(with_sound and recipe.sound),
        )
        self.mediaChanged.emit(self.project.media)
        count = len({item.id for item in touched})
        self._timeline_mutated(
            f"Effet « {recipe.label} » appliqué"
            + (f" sur {count} clips" if count > 1 else "")
            + "." + "".join(notes),
            history_label=f"Effet : {recipe.label}",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )
        return True

    def _clip_order_index(self, clip) -> int:
        """Rang du clip sur sa piste (variante stable d'un clip à l'autre)."""

        same = sorted(
            (c for c in self.project.timeline.clips if c.track == clip.track),
            key=lambda c: c.timeline_start_us,
        )
        return next((i for i, c in enumerate(same) if c.id == clip.id), 0)

    def _face_at(self, clip, timeline_us: int):
        """Plus grand visage de l'image du clip à cet instant (ou None)."""

        from cuvio.services.face_point import largest_face

        media = self.project.media.get(clip.media_id)
        if media is None or not media.has_video:
            return None
        if clip.is_freeze_frame:
            source = int(clip.freeze_source_us)
        else:
            offset = max(0, min(clip.duration_us - 1, int(timeline_us) - clip.timeline_start_us))
            source = clip.source_in_us + clip.timeline_to_source_offset_us(offset)
        try:
            return largest_face(media, source)
        except Exception as exc:  # noqa: BLE001 - détecteur absent : pas de visage
            diagnostic_log("face_point_failed", level="WARNING", error=repr(exc))
            return None

    def _selected_video_clips(self, clip_ids: list[str] | None, *, fallback: bool = True) -> list:
        timeline = self.project.timeline
        clips = []
        for cid in clip_ids or []:
            clip = self._clip(cid)
            media = self.project.media.get(clip.media_id) if clip is not None else None
            if clip is not None and timeline.is_video_track(clip.track) and media is not None \
                    and media.has_video:
                clips.append(clip)
        if not clips and fallback:
            under = self.recipe_target_clip(None)
            clips = [under] if under is not None else []
        return sorted(clips, key=lambda c: c.timeline_start_us)

    def _apply_recipe_once(
        self, recipe, clip, position: int, length: int, factor: float, frame: float,
        *, with_sound: bool, span: bool, music_ids: list[str],
        variant: int = 0, motion_blur: bool = False,
    ) -> tuple[list, str]:
        from cuvio.core.effect_recipes import resolve_moment
        from cuvio.core.keyframes import PropertyKeyframe, property_value_at

        if recipe.freeze:
            # Photo souvenir : l'effet vit sur un arrêt sur image inséré à la
            # tête de lecture (la suite du montage recule).
            if clip.is_freeze_frame:
                raise TimelineError("La tête de lecture est déjà sur un arrêt sur image.")
            media = self.project.media.get(clip.media_id)
            clip = self.timeline_engine.create_freeze_frame(
                clip.id,
                self._snap_project_frame(position),
                max(int(round(frame)), snap_to_frame(
                    length,
                    self.project.settings.fps_numerator,
                    self.project.settings.fps_denominator,
                )),
                replace_following=False,
                media_duration_us=media.duration_us if media is not None else None,
                frame_duration_us=int(round(frame)),
            )
            start = clip.timeline_start_us
            end = clip.timeline_end_us
        else:
            start = clip.timeline_start_us + self._clip_relative_frame_time(clip, position)
            end = start + length
        position = start

        def moment(at: str) -> int:
            value = resolve_moment(
                at, start=start, end=end, frame=round(frame),
                release_us=recipe.release_us,
            )
            if at not in ("avant", "debut", "fin"):
                value = self._snap_project_frame(value)
            return value

        # Courbes en temps ABSOLU de la timeline.
        def curve(points) -> list:
            return sorted(
                (PropertyKeyframe(moment(p.at), float(p.value), p.interpolation)
                 for p in points),
                key=lambda k: k.time_us,
            )

        all_points = [*recipe.zoom, *recipe.rotation,
                      *(p for c in recipe.effects for p in c.points)]
        last_time = max([end, *(moment(p.at) for p in all_points)])
        zoom_keys = curve(recipe.zoom)
        beat_count = 0
        if recipe.beats:
            zoom_keys = self._beat_zoom_keys(recipe, clip, start, end, frame, music_ids)
            beat_count = sum(1 for key in zoom_keys if key.value > 1.0)
            if not beat_count:
                raise TimelineError(
                    "Aucun temps fort trouvé dans le son à cet endroit. "
                    "Placez une musique sur une piste audio sous la tête de lecture."
                )
            last_time = max(last_time, zoom_keys[-1].time_us)
        if recipe.face_anchor or recipe.censor:
            span = False  # le visage trouvé n'appartient qu'à ce clip
        targets = (
            [clip] if recipe.freeze or not span
            else self._recipe_targets(clip, start, last_time)
        )
        touched_end = max(item.timeline_end_us for item in targets)
        project_w = float(self.project.settings.width)
        project_h = float(self.project.settings.height)
        pan_x_keys = curve(recipe.pan_x)
        pan_y_keys = curve(recipe.pan_y)
        if recipe.alternate_direction:
            # Ken Burns : un clip sur deux part dans l'autre sens, et un
            # clip sur quatre dézoome au lieu de zoomer.
            sign_x = 1.0 if variant % 2 == 0 else -1.0
            sign_y = 1.0 if (variant // 2) % 2 == 0 else -1.0
            if variant % 4 == 3:
                zoom_keys = _reversed_values(zoom_keys)
                pan_x_keys = _reversed_values(pan_x_keys)
                pan_y_keys = _reversed_values(pan_y_keys)
            pan_x_keys = [PropertyKeyframe(k.time_us, k.value * sign_x, k.interpolation)
                          for k in pan_x_keys]
            pan_y_keys = [PropertyKeyframe(k.time_us, k.value * sign_y, k.interpolation)
                          for k in pan_y_keys]
        face_offset: tuple[float, float] | None = None  # centre du visage
        if recipe.face_anchor or recipe.censor:
            face = self._face_at(clip, start)
            if face is None and recipe.face_anchor:
                raise TimelineError(
                    "Aucun visage trouvé sous la tête de lecture. Placez-la sur une "
                    "image où le visage est bien visible."
                )
            if face is not None and recipe.face_anchor:
                face_offset = face.centre  # centre du visage (fraction de l'image)
            if face is not None and recipe.censor:
                zone = face.grown(1.5, 1.45)
                effect = self.timeline_engine.add_clip_effect(clip.id, "censure_zone")
                effect.amount = 0.0
                effect.params = {"x": zone.x, "y": zone.y, "w": zone.w, "h": zone.h}
                apply_curve_later = [
                    PropertyKeyframe(start - int(round(frame)), 0.0, "hold"),
                    PropertyKeyframe(start, 100.0, "hold"),
                    PropertyKeyframe(end, 0.0, "hold"),
                ]
                self._pending_censor = (effect.property_name, apply_curve_later)
            else:
                self._pending_censor = None

        def apply_curve(target, prop: str, keys: list, transform) -> None:
            """Pose la portion de ``keys`` qui tombe dans ``target``."""

            if not keys:
                return
            lo, hi = target.timeline_start_us, target.timeline_end_us
            if keys[-1].time_us < lo - frame or keys[0].time_us > hi:
                return

            def segment_mode(time_us: int) -> str:
                mode = keys[0].interpolation
                for key in keys:
                    if key.time_us <= time_us:
                        mode = key.interpolation
                return mode

            placed: list[tuple[int, float, str]] = []
            if keys[0].time_us < lo <= keys[-1].time_us:
                placed.append((lo, property_value_at(keys, lo, fallback=0.0),
                               segment_mode(lo)))
            for key in keys:
                if lo <= key.time_us <= hi:
                    placed.append((key.time_us, key.value, key.interpolation))
            if keys[0].time_us <= hi < keys[-1].time_us:
                placed.append((hi, property_value_at(keys, hi, fallback=0.0),
                               segment_mode(hi)))
            for time_us, value, mode in placed:
                self.timeline_engine.set_property_keyframe(
                    target.id, prop, time_us - lo, transform(target, value), mode
                )

        rotation_keys = curve(recipe.rotation)
        if recipe.censor and getattr(self, "_pending_censor", None):
            name, keys = self._pending_censor
            apply_curve(clip, name, keys, lambda _t, v: v)
            self._pending_censor = None
        if recipe.censor:
            # Son du clip coupé sous le bip (retour au volume d'origine après).
            base_volume = clip.property_value_at("volume_db", start)
            mute_keys = [
                PropertyKeyframe(start - int(round(frame)), 1.0, "hold"),
                PropertyKeyframe(start, 0.0, "hold"),
                PropertyKeyframe(end, 1.0, "hold"),
            ]
            apply_curve(clip, "volume_db", mute_keys,
                        lambda _t, v, b=base_volume: b if v > 0.5 else -60.0)
        motion_source = zoom_keys
        if not motion_source:
            point = next((c for c in recipe.effects if c.kind == "zoom_point" and c.points), None)
            if point is not None:
                motion_source = [
                    PropertyKeyframe(k.time_us, 1.0 + 0.005 * k.value * factor, k.interpolation)
                    for k in curve(point.points)
                ]
        if motion_blur and motion_source:
            blur_keys = _motion_blur_keys(motion_source, int(round(frame)))
            for target in targets:
                if not blur_keys or blur_keys[-1].time_us < target.timeline_start_us \
                        or blur_keys[0].time_us > target.timeline_end_us:
                    continue
                effect = self.timeline_engine.add_clip_effect(target.id, "flou_mouvement")
                effect.amount = 0.0
                apply_curve(target, effect.property_name, blur_keys, lambda _t, v: v)
        for target in targets:
            entry = max(target.timeline_start_us, start)
            if pan_x_keys or pan_y_keys:
                for keys, prop, size in ((pan_x_keys, "position_x", project_w),
                                         (pan_y_keys, "position_y", project_h)):
                    if keys:
                        base_pos = target.property_value_at(prop, entry)
                        apply_curve(target, prop, keys,
                                    lambda _t, v, b=base_pos, n=size: b + v * factor * n)

            if zoom_keys and zoom_keys[-1].time_us >= target.timeline_start_us:
                base_scale = target.property_value_at("scale_percent", entry)
                apply_curve(
                    target, "scale_percent", zoom_keys,
                    lambda _t, v, b=base_scale: b * (1.0 + (v - 1.0) * factor),
                )
                target.auto_reframe = False
            if rotation_keys and rotation_keys[-1].time_us >= target.timeline_start_us:
                base_rotation = target.property_value_at("rotation_degrees", entry)
                apply_curve(
                    target, "rotation_degrees", rotation_keys,
                    lambda _t, v, b=base_rotation: max(-180.0, min(180.0, b + v * factor)),
                )
            for effect_curve in recipe.effects:
                if not effect_curve.points:
                    effect = self.timeline_engine.add_clip_effect(target.id, effect_curve.kind)
                    effect.amount = min(
                        100.0,
                        effect_curve.amount * (factor if effect_curve.amount < 100 else 1.0),
                    )
                    continue
                keys = curve(effect_curve.points)
                if keys[-1].time_us < target.timeline_start_us or keys[0].time_us > target.timeline_end_us:
                    continue
                effect = self.timeline_engine.add_clip_effect(target.id, effect_curve.kind)
                effect.amount = 0.0
                if effect_curve.kind == "zoom_point" and face_offset is not None:
                    effect.params = {"cx": face_offset[0], "cy": face_offset[1]}
                if effect_curve.kind == "zoom_point" and recipe.alternate_direction:
                    # Ken Burns : le centre glisse, dans un sens différent
                    # d'un clip à l'autre ; un clip sur quatre dézoome.
                    sign_x = 1.0 if variant % 2 == 0 else -1.0
                    sign_y = 1.0 if (variant // 2) % 2 == 0 else -1.0
                    peak = max(v.value for v in keys) * factor / 100.0
                    effect.params = {
                        "from_cx": 0.5, "from_cy": 0.5,
                        "cx": 0.5 + 0.1 * sign_x, "cy": 0.5 + 0.06 * sign_y,
                        "peak": round(max(0.01, min(1.0, peak)), 4),
                    }
                    if variant % 4 == 3:
                        keys = _reversed_values(keys)
                apply_curve(
                    target, effect.property_name, keys,
                    lambda _t, v: max(0.0, min(100.0, v * factor)),
                )
        sound_note = ""
        if not span:
            # Portée « clip entier » : les points au-delà du clip sont coupés.
            touched_end = clip.timeline_end_us
        override = getattr(self, "_recipe_sound_path", None)
        if with_sound and override:
            self._recipe_sound_path = None          # une seule fois
            sound_note = self._place_recipe_sound("", max(0, moment("debut")), path=override)
        elif with_sound and recipe.sound:
            sound_note = self._place_recipe_sound(
                recipe.sound,
                max(0, moment(recipe.sound_at)),
                end_limit_us=min(touched_end, end) if recipe.censor else touched_end,
            )
        if recipe.censor and face_offset is None and not any(
            e.kind == "censure_zone" for e in clip.effects
        ):
            sound_note += " (aucun visage trouvé : seul le son est censuré)"
        if touched_end < end:
            sound_note += " (fin du montage atteinte : effet raccourci)"
        if beat_count:
            sound_note += f" {beat_count} temps forts."
        # V0.13.3 : le nom de l'effet combiné reste visible dans « Effets du clip ».
        for target in targets:
            if recipe.label not in target.applied_recipes:
                target.applied_recipes.append(recipe.label)
        return targets, sound_note

    # -- V0.10.2 : gain de temps ------------------------------------------

    def _working_clips(self, clip_ids: list[str] | None) -> list:
        """Clips visés : la sélection (2 clips vidéo ou plus), sinon toute la
        piste du clip sous la tête de lecture."""

        timeline = self.project.timeline

        def is_video(item) -> bool:
            media = self.project.media.get(item.media_id)
            return (
                timeline.is_video_track(item.track)
                and media is not None and media.has_video
            )

        selected = [c for c in (self._clip(cid) for cid in clip_ids or []) if c is not None]
        selected = [c for c in selected if is_video(c)]
        if len(selected) >= 2:
            return sorted(selected, key=lambda c: c.timeline_start_us)
        anchor = selected[0] if selected else self.recipe_target_clip(clip_ids)
        if anchor is None:
            return []
        return sorted(
            (c for c in timeline.clips if c.track == anchor.track and is_video(c)),
            key=lambda c: c.timeline_start_us,
        )

    def apply_alternating_zoom(
        self, clip_ids: list[str] | None = None, *, intensity: str = "normal",
        percent: float | None = None,
    ) -> bool:
        """Un plan sur deux légèrement plus serré : dynamise les coupes."""

        from cuvio.core.effect_recipes import INTENSITY_FACTORS

        clips = self._working_clips(clip_ids)
        if len(clips) < 2:
            self.errorOccurred.emit(
                "Le zoom alterné agit sur les COUPES : il resserre un plan sur deux. "
                "Cette piste ne contient qu'un clip. Coupez-le d'abord (Couper, ou "
                "détection des silences), ou utilisez « Alterné sur les temps » "
                "(famille Rythme), qui alterne sur la musique sans couper."
            )
            return False
        zoomed = round(100.0 * (1.0 + 0.15 * INTENSITY_FACTORS.get(intensity, 1.0)), 2)
        if percent:
            # V0.10.6 : pourcentage choisi dans le panneau.
            zoomed = round(max(101.0, min(200.0, float(percent))), 2)
        before = self._snapshot()
        changed = skipped = 0
        try:
            for index, item in enumerate(clips):
                if index % 2 == 0:
                    continue
                if item.has_property_animation("scale_percent") or item.auto_reframe:
                    skipped += 1
                    continue
                self.timeline_engine.set_clip_transform(item.id, scale_percent=zoomed)
                changed += 1
        except TimelineError as exc:
            self._restore_snapshot(before)
            self.errorOccurred.emit(str(exc))
            return False
        note = f" ({skipped} clip(s) déjà animé(s) laissé(s) tel(s) quel(s))" if skipped else ""
        self._timeline_mutated(
            f"Zoom alterné : {changed} plan(s) resserré(s) à {zoomed:.0f} %.{note}",
            history_label="Zoom alterné sur les coupes",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )
        return True

    # ------------------------------------------------------------------
    # V0.10.7 : calques (mode de fusion, bordure, coins, incrustation)
    # ------------------------------------------------------------------

    def set_clip_layer(self, clip_ids: list[str], values: dict) -> bool:
        """Mode de fusion, bordure et coins arrondis des clips (un Ctrl+Z)."""

        clips = self._selected_video_clips(clip_ids, fallback=False)
        if not clips:
            return False
        allowed = {
            "blend_mode", "border_percent", "border_color", "corner_radius_percent",
            "keep_lower_audio", "muted",
            "chroma_enabled", "chroma_color", "chroma_tolerance", "chroma_softness",
            "chroma_spill",
        }
        before = self._snapshot()
        for clip in clips:
            for name, value in values.items():
                if name in allowed:
                    setattr(clip, name, value)
            clip.clamp_layer()
        self._timeline_mutated(
            "Calque modifié.",
            history_label="Calque",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )
        return True

    # V0.10.10 : vitesse, rembobinage, coupes J / L ----------------------

    # Rampes : (nombre d'images à l'écran, vitesse %) de chaque morceau. Des
    # durées en images entières gardent chaque morceau calé sur la grille
    # d'images (sinon lecteur et export arrondissaient différemment).
    SPEED_RAMPS = {
        "ralenti_dramatique": (
            [(2, 80), (3, 60), (4, 45), (5, 32)],
            (60, 25),
            [(5, 32), (4, 45), (3, 60), (2, 80)],
        ),
    }

    def apply_speed_ramp(self, clip_id: str, kind: str, position_us: int | None = None) -> bool:
        """Rampe de vitesse : le clip est coupé en petits morceaux de vitesses
        croissantes ou décroissantes (un seul Ctrl+Z). Les clips suivants de la
        piste suivent (durée changée)."""

        clip = self._clip(clip_id)
        if clip is None:
            return False
        if clip.is_freeze_frame:
            self.errorOccurred.emit("Une image figée n’a pas de vitesse.")
            return False
        settings = self.project.settings
        frame_us = 1_000_000 * settings.fps_denominator / max(1, settings.fps_numerator)
        position = int(self.playback.timeline_position_us if position_us is None else position_us)
        if not clip.timeline_start_us <= position < clip.timeline_end_us:
            position = clip.timeline_start_us
        # Tête de lecture calée sur une image.
        position = int(round(round(position / frame_us) * frame_us))
        position = max(clip.timeline_start_us, min(clip.timeline_end_us - 1, position))
        source_at = clip.source_in_us + clip.timeline_to_source_offset_us(
            position - clip.timeline_start_us
        )
        steps: list[tuple[int, float]] = []  # (images à l'écran, vitesse)
        start_source = source_at
        if kind == "ralenti_dramatique":
            down, hold, up = self.SPEED_RAMPS[kind]
            steps = [*down, hold, *up]
            lead_source = sum(f * frame_us * sp / 100.0 for f, sp in down)
            # Début de la rampe sur une image entière du clip d'origine.
            lead_frames = round(lead_source * 100.0 / clip.speed_percent / frame_us)
            begin = max(clip.timeline_start_us, int(round(position - lead_frames * frame_us)))
            start_source = clip.source_in_us + clip.timeline_to_source_offset_us(
                begin - clip.timeline_start_us
            )
        elif kind in ("acceleration", "deceleration"):
            remaining = clip.source_out_us - source_at
            base = clip.speed_percent
            target = 400.0 if kind == "acceleration" else 25.0
            count = 6
            for index in range(count):
                speed = base * (target / base) ** ((index + 1) / count)
                frames = max(1, round(remaining / count * 100.0 / speed / frame_us))
                steps.append((frames, speed))
        else:
            return False
        plan: list[tuple[int, int]] = []  # (début source, vitesse)
        cursor = start_source
        for frames, speed in steps:
            plan.append((int(round(cursor)), int(round(speed))))
            cursor += frames * frame_us * speed / 100.0
        if kind == "ralenti_dramatique":
            plan.append((int(round(cursor)), int(round(clip.speed_percent))))
        cuts = sorted({start for start, _ in plan
                       if clip.source_in_us + 40_000 < start < clip.source_out_us - 40_000})
        if not plan:
            return False
        before = self._snapshot()
        try:
            offsets = [clip.source_to_timeline_offset_us(c - clip.source_in_us) for c in cuts]
            pieces = (
                self.timeline_engine.split_clip_at_offsets(clip.id, offsets)
                if offsets else [clip]
            )
            pieces = sorted(pieces, key=lambda c: c.timeline_start_us)
            for piece in pieces:
                speed = next(
                    (sp for start, sp in reversed(plan) if start <= piece.source_in_us + 1),
                    int(round(clip.speed_percent)),
                )
                current = self._clip(piece.id) or piece
                self.timeline_engine.set_clip_speed(
                    current.id, float(speed), preserve_pitch=current.preserve_pitch,
                    ripple_following=True,
                )
        except TimelineError as exc:
            self._restore_snapshot(before)
            self.errorOccurred.emit(str(exc))
            return False
        labels = {"ralenti_dramatique": "Ralenti dramatique",
                  "acceleration": "Accélération progressive",
                  "deceleration": "Ralentissement progressif"}
        self._timeline_mutated(
            f"{labels[kind]} appliqué.", history_label=labels[kind], before=before,
            seek_position=position,
        )
        return True

    def _reverse_job(self, media, start_us: int, end_us: int, on_done) -> None:
        from cuvio.controllers.reverse_jobs import ReverseJob
        from cuvio.services.reverse_service import reversed_path

        destination = reversed_path(media, start_us, end_us)
        if destination.is_file() and destination.stat().st_size > 1024:
            on_done(str(destination), "")
            return
        job = ReverseJob(media, start_us, end_us, destination)
        jobs = getattr(self, "_reverse_jobs", None)
        if jobs is None:
            jobs = self._reverse_jobs = []
        jobs.append(job)

        def finished(path: str, error: str, job=job) -> None:
            if job in jobs:
                jobs.remove(job)
            on_done(path, error)

        import time as _time

        started = _time.monotonic()
        length_s = max(0.0, (end_us - start_us) / 1_000_000)

        def progress(value: float) -> None:
            # V0.11.4 : temps restant estimé d'après l'avancement réel.
            elapsed = _time.monotonic() - started
            text = f"Préparation de la lecture à l’envers… {value:.0f} %"
            if value >= 3:
                remaining = elapsed * (100.0 - value) / value
                text += (
                    f" — encore ~{remaining / 60:.0f} min" if remaining >= 90
                    else f" — encore ~{max(1, round(remaining))} s"
                )
            self.statusMessage.emit(text)

        def finished_logged(path: str, error: str, job=job) -> None:
            diagnostic_log(
                "reverse_done" if not error else "reverse_failed",
                level="INFO" if not error else "WARNING",
                elapsed_s=round(_time.monotonic() - started, 1),
                passage_s=round(length_s, 1),
                size=[media.width, media.height],
                error=(error or "")[-400:],
            )
            finished(path, error, job)

        job.progress.connect(progress)
        job.finished.connect(finished_logged)
        busy = getattr(self.playback, "set_background_busy", None)
        if callable(busy):
            busy(True)
            job.finished.connect(lambda *_: busy(bool(self._reverse_jobs)))
        diagnostic_log(
            "reverse_started", passage_s=round(length_s, 1), size=[media.width, media.height],
            codec=media.video_codec,
        )
        self.statusMessage.emit("Préparation de la lecture à l’envers… 0 %")
        job.start()

    def reverse_in_progress(self) -> bool:
        return bool(getattr(self, "_reverse_jobs", None))

    def cancel_reverse_jobs(self) -> None:
        for job in list(getattr(self, "_reverse_jobs", None) or []):
            job.stop.set()
        self.statusMessage.emit("Inversion annulée.")

    def reverse_length_us(self, clip_ids: list[str]) -> int:
        """Durée de source à inverser pour ces clips (pour prévenir si c'est long)."""

        total = 0
        for clip in self._selected_video_clips(clip_ids, fallback=True):
            media = self.project.media.get(clip.media_id)
            if media is None or media.is_image or clip.is_freeze_frame or media.reverse_of:
                continue
            total += clip.source_out_us - clip.source_in_us + 1_000_000
        return total

    def _import_reversed(self, path: str, original, start_us: int, end_us: int):
        media, _created = self.media_library.import_file(self.project, path)
        media.reverse_of = {"media_id": original.id, "start_us": int(start_us),
                            "end_us": int(end_us)}
        self.mediaChanged.emit(self.project.media)
        return media

    def reverse_clips(self, clip_ids: list[str]) -> bool:
        """Lit le clip à l'envers (un 2e appel le remet à l'endroit)."""

        clips = [
            c for c in self._selected_video_clips(clip_ids, fallback=True)
            if not c.is_freeze_frame
            and not getattr(self.project.media.get(c.media_id), "is_image", True)
        ]
        if not clips:
            self.errorOccurred.emit("Inverser : sélectionne un clip vidéo (pas une image).")
            return False
        for clip in clips:
            media = self.project.media[clip.media_id]
            origin = media.reverse_of
            if origin and origin.get("media_id") in self.project.media:
                before = self._snapshot()
                end = int(origin["end_us"])
                old_in, old_out = clip.source_in_us, clip.source_out_us
                clip.media_id = origin["media_id"]
                clip.source_in_us = max(0, end - old_out)
                clip.source_out_us = max(clip.source_in_us + 1, end - old_in)
                self._timeline_mutated(
                    "Clip remis à l’endroit.", history_label="Remis à l’endroit",
                    before=before, seek_position=self.playback.timeline_position_us,
                )
                continue
            # Juste le passage utilisé (+0,5 s pour pouvoir rallonger un peu).
            start = max(0, clip.source_in_us - 500_000)
            end = min(media.duration_us, clip.source_out_us + 500_000)
            clip_id = clip.id

            def done(path: str, error: str, clip_id=clip_id, media=media,
                     start=start, end=end) -> None:
                target = next((c for c in self.project.timeline.clips if c.id == clip_id), None)
                if error or target is None:
                    if error and "annulée" not in error:
                        self.errorOccurred.emit(error)
                    return
                before = self._snapshot()
                reversed_media = self._import_reversed(path, media, start, end)
                old_in, old_out = target.source_in_us, target.source_out_us
                target.media_id = reversed_media.id
                target.source_in_us = max(0, end - old_out)
                target.source_out_us = min(reversed_media.duration_us,
                                           max(target.source_in_us + 1, end - old_in))
                # V0.11.5 : le son à l'envers (un bruit pour une voix) est coupé ;
                # « Muet » dans l'onglet Audio le remet.
                target.muted = True
                self._timeline_mutated(
                    "Clip inversé (lu à l’envers). Son à l’envers coupé : décochez "
                    "« Muet » (Audio) pour l’entendre.",
                    history_label="Inverser le clip",
                    before=before, seek_position=self.playback.timeline_position_us,
                )

            self._reverse_job(media, start, end, done)
        return True

    def apply_rewind_effect(self, clip_id: str, seconds: float = 2.0) -> bool:
        """« Rembobinage » : à la tête de lecture, les dernières secondes
        repassent à l'envers en accéléré (effet VHS + son), puis la vidéo
        reprend depuis ce moment."""

        clip = self._clip(clip_id)
        if clip is None:
            return False
        media = self.project.media.get(clip.media_id)
        if media is None or media.is_image or clip.is_freeze_frame:
            self.errorOccurred.emit("Rembobinage : choisis un clip vidéo.")
            return False
        position = self.playback.timeline_position_us
        if not clip.timeline_start_us + 300_000 <= position <= clip.timeline_end_us - 100_000:
            self.errorOccurred.emit(
                "Rembobinage : place la tête de lecture dans le clip, après au moins 0,3 s."
            )
            return False
        back = min(int(seconds * 1_000_000), position - clip.timeline_start_us)
        source_at = clip.source_in_us + clip.timeline_to_source_offset_us(position - clip.timeline_start_us)
        source_back = clip.timeline_to_source_offset_us(back)
        start, end = max(0, source_at - source_back), source_at
        clip_id = clip.id

        def done(path: str, error: str) -> None:
            target = next((c for c in self.project.timeline.clips if c.id == clip_id), None)
            if error or target is None:
                if error:
                    self.errorOccurred.emit(error)
                return
            before = self._snapshot()
            try:
                self._insert_rewind(target, path, media, start, end, position, back)
            except TimelineError as exc:
                self._restore_snapshot(before)
                self.errorOccurred.emit(str(exc))
                return
            self._timeline_mutated(
                "Rembobinage ajouté.", history_label="Rembobinage", before=before,
                seek_position=max(0, position - 1_000_000),
            )

        self._reverse_job(media, start, end, done)
        return True

    def _insert_rewind(self, clip, path, media, start, end, position, back) -> None:
        from uuid import uuid4

        from cuvio.core.clip_effects import ClipEffect

        engine = self.timeline_engine
        reversed_media = self._import_reversed(path, media, start, end)
        speed = 300.0
        left, right = engine.split_clip(clip.id, position)
        rewind_length = round((end - start) * 100.0 / speed)
        # Place libre : la partie droite (et la suite de la piste) recule de la
        # durée du rembobinage + du passage rejoué.
        shift = rewind_length + back
        for other in self.project.timeline.clips:
            if other.track == clip.track and other.timeline_start_us >= position:
                other.timeline_start_us += shift
        rewind = TimelineClip(
            id=str(uuid4()), media_id=reversed_media.id, timeline_start_us=position,
            source_in_us=0, source_out_us=min(reversed_media.duration_us, end - start),
            track=clip.track, speed_percent=speed, preserve_pitch=False, muted=False,
            # V0.10.10.1 : le son du passage, à l'envers et accéléré (le vrai
            # bruit de cassette rembobinée), un peu baissé sous le bruitage.
            volume_db=-4.0,
            position_x=clip.position_x, position_y=clip.position_y,
            scale_percent=clip.scale_percent, rotation_degrees=clip.rotation_degrees,
            crop_left_percent=clip.crop_left_percent, crop_right_percent=clip.crop_right_percent,
            crop_top_percent=clip.crop_top_percent, crop_bottom_percent=clip.crop_bottom_percent,
        )
        for kind, amount in (("vhs", 80.0), ("tremblement", 35.0)):
            effect = ClipEffect.create(kind)
            effect.amount = amount
            rewind.effects.append(effect)
        self.project.timeline.clips.append(rewind)
        engine.sort()
        engine.validate()
        # La partie droite reprend « back » plus tôt : le passage est rejoué.
        engine.trim_start(right.id, right.source_in_us - right.timeline_to_source_offset_us(back),
                          media.duration_us)
        self._place_recipe_sound("rembobinage", position,
                                 end_limit_us=position + rewind.duration_us)

    def detach_audio(self, clip_ids: list[str], *, track: int | None = None) -> list:
        """Sépare le son des clips vidéo sur une piste audio (A1, A2…)."""

        from uuid import uuid4

        clips = [
            c for c in self._selected_video_clips(clip_ids, fallback=False)
            if self.project.media[c.media_id].has_audio and not c.is_freeze_frame
        ]
        made = []
        for clip in clips:
            existing = self._linked_audio(clip.id)
            if existing is not None:
                made.append(existing)
                continue
            audio = TimelineClip(
                id=str(uuid4()), media_id=clip.media_id,
                timeline_start_us=clip.timeline_start_us,
                source_in_us=clip.source_in_us, source_out_us=clip.source_out_us,
                track=(track if track is not None
                       else self._free_audio_track(clip.timeline_start_us, clip.timeline_end_us)),
                volume_db=clip.volume_db, muted=clip.muted, speed_percent=clip.speed_percent,
                preserve_pitch=clip.preserve_pitch,
                audio_fade_in_us=clip.audio_fade_in_us, audio_fade_out_us=clip.audio_fade_out_us,
                voice_enhancement_enabled=clip.voice_enhancement_enabled,
                linked_video_id=clip.id,
            )
            self.project.timeline.clips.append(audio)
            clip.muted = True
            made.append(audio)
        if made:
            self.timeline_engine.sort()
            self.timeline_engine.validate()
        return made

    def _linked_audio(self, video_id: str):
        return next(
            (c for c in self.project.timeline.clips if c.linked_video_id == video_id), None
        )

    def _free_audio_track(self, start_us: int, end_us: int) -> int:
        timeline = self.project.timeline
        for attempt in range(2):
            for track in timeline.audio_track_ids:
                if not any(
                    c.track == track and c.timeline_start_us < end_us and start_us < c.timeline_end_us
                    for c in timeline.clips
                ):
                    return track
            if attempt == 0:
                try:
                    self.timeline_engine.add_audio_track()
                except TimelineError:
                    break
        raise TimelineError("Pas de piste audio libre (3 pistes au maximum).")

    def detach_audio_action(self, clip_ids: list[str]) -> bool:
        before = self._snapshot()
        try:
            made = self.detach_audio(clip_ids)
        except TimelineError as exc:
            self._restore_snapshot(before)
            self.errorOccurred.emit(str(exc))
            return False
        if not made:
            self.errorOccurred.emit("Aucun son à détacher sur ce clip.")
            return False
        self._timeline_mutated(
            "Son détaché sur une piste audio.", history_label="Détacher le son",
            before=before, seek_position=self.playback.timeline_position_us,
        )
        return True

    def apply_jl_cut(self, clip_id: str, kind: str, seconds: float = 1.0) -> bool:
        """Coupe J (le son du clip arrive avant son image) ou L (le son du clip
        continue sur le clip suivant). Les deux sons sont détachés sur une
        même piste audio, puis leur point de coupe glisse de ``seconds``."""

        clip = self._clip(clip_id)
        if clip is None:
            return False
        timeline = self.project.timeline
        tolerance = 80_000
        if kind == "J":
            other = next((c for c in timeline.clips if c.track == clip.track and c.id != clip.id
                          and abs(c.timeline_end_us - clip.timeline_start_us) <= tolerance), None)
            first, second = other, clip
        else:
            other = next((c for c in timeline.clips if c.track == clip.track and c.id != clip.id
                          and abs(c.timeline_start_us - clip.timeline_end_us) <= tolerance), None)
            first, second = clip, other
        if other is None:
            self.errorOccurred.emit(
                "Coupe J / L : le clip doit être collé à un autre clip "
                + ("avant lui." if kind == "J" else "après lui.")
            )
            return False
        delta = int(max(0.1, float(seconds)) * 1_000_000)
        media_first = self.project.media[first.media_id]
        media_second = self.project.media[second.media_id]
        if not (media_first.has_audio and media_second.has_audio):
            self.errorOccurred.emit("Coupe J / L : les deux clips doivent avoir du son.")
            return False
        # Ce qui existe vraiment dans les fichiers autour du raccord.
        if kind == "J":
            handle = second.source_to_timeline_offset_us(second.source_in_us)
        else:
            handle = first.source_to_timeline_offset_us(
                max(0, media_first.duration_us - first.source_out_us))
        delta = min(delta, handle, first.duration_us - 100_000, second.duration_us - 100_000)
        if delta < 50_000:
            self.errorOccurred.emit(
                "Coupe J / L : pas assez d’images "
                + ("avant le début du clip" if kind == "J" else "après la fin du clip")
                + " dans le fichier d’origine."
            )
            return False
        before = self._snapshot()
        try:
            a = self._linked_audio(first.id)
            b = self._linked_audio(second.id)
            if a is None or b is None or a.track != b.track:
                # Une piste libre pour les deux sons, raccord compris.
                for existing in (a, b):
                    if existing is not None:
                        self.project.timeline.clips.remove(existing)
                        video = next(c for c in self.project.timeline.clips
                                     if c.id == existing.linked_video_id)
                        video.muted = existing.muted
                track = self._free_audio_track(first.timeline_start_us - delta,
                                               second.timeline_end_us + delta)
                self.detach_audio([first.id, second.id], track=track)
                a = self._linked_audio(first.id)
                b = self._linked_audio(second.id)
            if kind == "J":
                # Le son de B commence plus tôt ; celui de A s'arrête plus tôt.
                self.timeline_engine.trim_end(
                    a.id, a.source_out_us - a.timeline_to_source_offset_us(delta),
                    media_first.duration_us)
                self.timeline_engine.trim_start(
                    b.id, b.source_in_us - b.timeline_to_source_offset_us(delta),
                    media_second.duration_us)
            else:
                # Le son de A continue ; celui de B commence plus tard.
                self.timeline_engine.trim_start(
                    b.id, b.source_in_us + b.timeline_to_source_offset_us(delta),
                    media_second.duration_us)
                self.timeline_engine.trim_end(
                    a.id, a.source_out_us + a.timeline_to_source_offset_us(delta),
                    media_first.duration_us)
            a.audio_fade_out_us = max(a.audio_fade_out_us, min(150_000, a.duration_us // 3))
            b.audio_fade_in_us = max(b.audio_fade_in_us, min(150_000, b.duration_us // 3))
            a.clamp_fades()
            b.clamp_fades()
        except TimelineError as exc:
            self._restore_snapshot(before)
            self.errorOccurred.emit(str(exc))
            return False
        label = "Coupe J" if kind == "J" else "Coupe L"
        self._timeline_mutated(
            f"{label} : le son "
            + ("arrive avant l’image." if kind == "J" else "continue sur le plan suivant."),
            history_label=label, before=before,
            seek_position=self.playback.timeline_position_us,
        )
        return True

    # V0.10.9 : fond vert ------------------------------------------------

    def _clip_source_frame(self, clip):
        from cuvio.services.chroma_sample import source_frame

        media = self.project.media.get(clip.media_id)
        if media is None:
            return None
        position = self.playback.timeline_position_us
        if not clip.timeline_start_us <= position < clip.timeline_end_us:
            position = clip.timeline_start_us + clip.duration_us // 2
        offset = clip.timeline_to_source_offset_us(position - clip.timeline_start_us)
        time_us = clip.freeze_source_us if clip.is_freeze_frame else clip.source_in_us + offset
        return source_frame(media, time_us, clip)

    def enable_chroma_key(self, clip_ids: list[str], enabled: bool = True) -> bool:
        """Active le fond vert ; la couleur du fond est trouvée toute seule."""

        from cuvio.services.chroma_sample import auto_key_color

        clips = self._selected_video_clips(clip_ids, fallback=False)
        if not clips:
            self.errorOccurred.emit("Fond vert : sélectionne d’abord un clip vidéo.")
            return False
        before = self._snapshot()
        found = None
        for clip in clips:
            clip.chroma_enabled = bool(enabled)
            if enabled:
                frame = self._clip_source_frame(clip)
                colour = auto_key_color(frame) if frame is not None else None
                if colour:
                    clip.chroma_color = colour
                    found = colour
            clip.clamp_layer()
        message = "Fond vert désactivé."
        if enabled:
            message = (
                f"Fond vert activé (couleur trouvée : {found})." if found else
                "Fond vert activé. Couleur du fond non trouvée : utilise la pipette."
            )
        self._timeline_mutated(
            message, history_label="Fond vert", before=before,
            seek_position=self.playback.timeline_position_us,
        )
        return True

    def pick_chroma_color(self, clip_id: str, fx: float, fy: float) -> bool:
        """Pipette : couleur clé prise à un point de l'image source du clip."""

        from cuvio.services.chroma_sample import sample_color

        clip = self._clip(clip_id)
        if clip is None:
            return False
        frame = self._clip_source_frame(clip)
        if frame is None:
            self.errorOccurred.emit("Pipette : image du clip illisible à cet instant.")
            return False
        before = self._snapshot()
        clip.chroma_color = sample_color(frame, fx, fy)
        clip.chroma_enabled = True
        clip.clamp_layer()
        self._timeline_mutated(
            f"Couleur du fond : {clip.chroma_color}.", history_label="Fond vert",
            before=before, seek_position=self.playback.timeline_position_us,
        )
        return True

    # V0.10.8 : masques -------------------------------------------------

    def add_clip_mask(self, clip_id: str, shape: str, area) -> str | None:
        """Ajoute un masque (zone en fraction de l'image du clip)."""

        from cuvio.core.layers import MAX_MASKS, ClipMask

        clip = self._clip(clip_id)
        if clip is None:
            return None
        if len(clip.masks) >= MAX_MASKS:
            self.errorOccurred.emit(f"{MAX_MASKS} masques au maximum par clip.")
            return None
        x, y, w, h = (float(v) for v in area)
        before = self._snapshot()
        mask = ClipMask.create(shape, x, y, w, h)
        clip.masks.append(mask)
        self._timeline_mutated(
            "Masque ajouté.", history_label="Masque", before=before,
            seek_position=self.playback.timeline_position_us,
        )
        return mask.id

    def update_clip_mask(self, clip_id: str, mask_id: str, values: dict) -> bool:
        clip = self._clip(clip_id)
        mask = next((m for m in clip.masks if m.id == str(mask_id)), None) if clip else None
        if mask is None:
            return False
        before = self._snapshot()
        for name in ("shape", "x", "y", "w", "h", "feather_percent", "invert", "mode"):
            if name in values:
                setattr(mask, name, values[name])
        mask.clamp()
        self._timeline_mutated(
            "Masque modifié.", history_label="Masque", before=before,
            seek_position=self.playback.timeline_position_us,
        )
        return True

    def remove_clip_mask(self, clip_id: str, mask_id: str) -> bool:
        clip = self._clip(clip_id)
        if clip is None or not any(m.id == str(mask_id) for m in clip.masks):
            return False
        before = self._snapshot()
        clip.masks = [m for m in clip.masks if m.id != str(mask_id)]
        self._timeline_mutated(
            "Masque supprimé.", history_label="Masque", before=before,
            seek_position=self.playback.timeline_position_us,
        )
        return True

    def apply_layer_preset(self, clip_ids: list[str] | None, preset_key: str) -> bool:
        """Place les clips : image dans l'image, moitié d'écran, plein cadre.

        « duo_cote » / « duo_haut_bas » : deux clips sélectionnés, posés côte à
        côte (le clip de la piste du dessous à gauche / en haut).
        """

        import dataclasses

        from cuvio.core.layers import layer_preset, preset_placement

        clips = self._selected_video_clips(clip_ids, fallback=True)
        if not clips:
            self.errorOccurred.emit("Sélectionne d’abord un clip vidéo.")
            return False
        if preset_key in ("duo_cote", "duo_haut_bas"):
            if len(clips) != 2:
                self.errorOccurred.emit(
                    "Écran partagé : sélectionne 2 clips, sur 2 pistes, qui se "
                    "chevauchent dans le temps."
                )
                return False
            number = self.project.timeline.video_track_number
            first, second = sorted(
                clips, key=lambda c: (number(c.track) or 0, c.timeline_start_us)
            )
            names = (
                ("moitie_gauche", "moitie_droite") if preset_key == "duo_cote"
                else ("moitie_haut", "moitie_bas")
            )
            plan = [(first, layer_preset(names[0])), (second, layer_preset(names[1]))]
        else:
            preset = layer_preset(preset_key)
            if preset is None:
                return False
            plan = [(clip, preset) for clip in clips]
        settings = self.project.settings
        before = self._snapshot()
        for clip, preset in plan:
            media = self.project.media.get(clip.media_id)
            if media is None:
                continue
            placement = preset_placement(
                preset, media.width or settings.width, media.height or settings.height,
                settings.width, settings.height,
            )
            for name in ("position_x", "position_y", "scale_percent"):
                clip.property_keyframes.pop(name, None)
                clip.keyframe_reserve.pop(name, None)
            for name, value in dataclasses.asdict(placement).items():
                setattr(clip, name, value)
            clip.crop_ratio = "free"
            if not clip.has_property_animation("rotation_degrees"):
                clip.rotation_degrees = 0.0
            clip.border_percent = preset.border_percent
            clip.corner_radius_percent = preset.corner_radius_percent
            if preset.key != "plein_cadre":
                # Incrustation : on entend les deux clips (jeu + caméra).
                clip.keep_lower_audio = True
            clip.clamp_visual_effects()
            clip.clamp_layer()
        low = [
            c for c, p in plan
            if not p.fill and self.project.timeline.video_track_number(c.track) == 1
        ]
        message = "Clip placé." if len(plan) == 1 else f"{len(plan)} clips placés."
        if low:
            message += " Astuce : pose ce clip sur une piste au-dessus pour voir l’image dessous."
        self._timeline_mutated(
            message,
            history_label="Incrustation",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )
        return True

    def apply_background_blur(self, clip_ids: list[str] | None = None) -> bool:
        """V0.10.4 : « Fond flou » sur tous les clips qui laissent des bandes
        noires (format différent du projet). Sélection, sinon tout le projet."""

        timeline = self.project.timeline
        selected = [c for c in (self._clip(cid) for cid in clip_ids or []) if c is not None]
        pool = selected or list(timeline.clips)
        ratio = self.project.settings.width / max(1, self.project.settings.height)
        chosen = []
        for clip in pool:
            media = self.project.media.get(clip.media_id)
            if media is None or not media.has_video or not timeline.is_video_track(clip.track):
                continue
            if any(e.kind == "fond_flou" for e in clip.effects):
                continue
            aspect = (media.width or 1) / max(1, media.height or 1)
            if abs(aspect / ratio - 1.0) < 0.03:
                continue
            chosen.append(clip)
        if not chosen:
            self.errorOccurred.emit(
                "Aucun clip à bandes noires : tous les clips ont déjà le format du "
                "projet (ou un fond flou)."
            )
            return False
        before = self._snapshot()
        try:
            for clip in chosen:
                effect = self.timeline_engine.add_clip_effect(clip.id, "fond_flou")
                # En premier dans la pile : les autres effets s'appliquent à
                # l'image entière (fond compris).
                for _ in range(len(clip.effects) - 1):
                    self.timeline_engine.move_clip_effect(clip.id, effect.id, -1)
        except TimelineError as exc:
            self._restore_snapshot(before)
            self.errorOccurred.emit(str(exc))
            return False
        self._timeline_mutated(
            f"Fond flou ajouté sur {len(chosen)} clip(s).",
            history_label="Fond flou",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )
        return True

    def apply_ken_burns_to_photos(self, *, intensity: str = "normal") -> bool:
        """V0.10.4 : Ken Burns sur toutes les photos du montage (un Ctrl+Z)."""

        timeline = self.project.timeline
        photos = [
            c.id for c in timeline.clips
            if timeline.is_video_track(c.track)
            and getattr(self.project.media.get(c.media_id), "is_image", False)
            and not c.has_property_animation("scale_percent")
        ]
        if not photos:
            self.errorOccurred.emit("Aucune photo sans animation dans le montage.")
            return False
        return self.apply_effect_recipe(
            "ken_burns", photos, intensity=intensity, scope="clips", with_sound=False
        )

    def copy_effects_to_clips(
        self, source_clip_id: str, clip_ids: list[str] | None = None
    ) -> bool:
        """Remplace la pile d'effets des autres clips par celle du clip source.

        Cibles : les autres clips sélectionnés, sinon toute la piste. Les
        intensités animées sont recopiées à la même place relative (coupées à
        la durée de chaque clip).
        """

        from cuvio.core.keyframes import PropertyKeyframe

        source = self._clip(source_clip_id)
        if source is None:
            return False
        if not source.effects:
            self.errorOccurred.emit("Ce clip n’a aucun effet à recopier.")
            return False
        others = [c for c in self._working_clips(clip_ids or [source.id]) if c.id != source.id]
        if not others:
            self.errorOccurred.emit("Aucun autre clip vidéo sur cette piste.")
            return False
        before = self._snapshot()
        try:
            for target in others:
                for old in list(target.effects):
                    self.timeline_engine.remove_clip_effect(target.id, old.id)
                for effect in source.effects:
                    copy = self.timeline_engine.add_clip_effect(target.id, effect.kind)
                    copy.amount = effect.amount
                    copy.enabled = effect.enabled
                    points = source.keyframes_for(effect.property_name)
                    if points:
                        target.property_keyframes[copy.property_name] = [
                            PropertyKeyframe(min(p.time_us, target.duration_us), p.value,
                                             p.interpolation)
                            for p in points if p.time_us <= target.duration_us
                        ] or [PropertyKeyframe(0, points[-1].value, points[-1].interpolation)]
        except TimelineError as exc:
            self._restore_snapshot(before)
            self.errorOccurred.emit(str(exc))
            return False
        self._timeline_mutated(
            f"Effets recopiés sur {len(others)} clip(s).",
            history_label="Effets recopiés",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )
        return True

    def _beat_zoom_keys(
        self, recipe, clip, start_us: int, end_us: int, frame: float,
        music_ids: list[str] | None = None,
    ) -> list:
        """Courbe de zoom (temps absolus) posée sur chaque temps de la musique.

        - motif ``pulse`` : le zoom de la recette rejoué sur chaque temps ;
        - motif ``alterne`` (V0.10.3) : plan large / plan serré un temps sur
          deux, en saut net.
        """

        from cuvio.core.effect_recipes import resolve_moment
        from cuvio.core.keyframes import PropertyKeyframe

        beats = sorted({
            self._snap_project_frame(b)
            for b in self._beat_times(clip, start_us, end_us, music_ids)
        })
        keys: list = []
        frame_us = int(round(frame))
        if recipe.beat_pattern == "alterne":
            tight = getattr(self, "_alternate_tight", None) or max(
                (p.value for p in recipe.zoom), default=1.15
            )
            if beats:
                keys.append(PropertyKeyframe(max(start_us, beats[0] - frame_us), 1.0, "hold"))
            for index, beat in enumerate(beats):
                value = tight if index % 2 == 0 else 1.0
                if keys and beat <= keys[-1].time_us:
                    keys[-1] = PropertyKeyframe(keys[-1].time_us, value, "hold")
                    continue
                keys.append(PropertyKeyframe(beat, value, "hold"))
            if beats and end_us > keys[-1].time_us:
                keys.append(PropertyKeyframe(end_us, 1.0, "hold"))
            return keys
        for index, beat in enumerate(beats):
            limit = beats[index + 1] - frame_us if index + 1 < len(beats) else None
            for point in recipe.zoom:
                time_us = resolve_moment(
                    point.at, start=beat, end=beat, frame=frame_us, release_us=0
                )
                if point.at not in ("avant", "debut"):
                    time_us = self._snap_project_frame(time_us)
                    if limit is not None:
                        time_us = min(time_us, limit)
                if keys and time_us <= keys[-1].time_us:
                    continue
                keys.append(PropertyKeyframe(time_us, float(point.value), point.interpolation))
        return keys

    def _music_clip(self, clip, start_us: int, end_us: int, music_ids: list[str] | None):
        """Clip son qui donne le rythme.

        1. un clip des pistes audio SÉLECTIONNÉ (Ctrl+clic sur la musique) ;
        2. sinon le clip des pistes audio qui recouvre le plus la plage ;
        3. sinon le son du clip vidéo lui-même.
        """

        timeline = self.project.timeline

        def overlap(item) -> int:
            return max(0, min(item.timeline_end_us, end_us) - max(item.timeline_start_us, start_us))

        def audible(item) -> bool:
            return (
                not item.muted
                and getattr(self.project.media.get(item.media_id), "has_audio", False)
            )

        chosen = [c for c in (self._clip(cid) for cid in music_ids or []) if c and audible(c)]
        chosen = [c for c in chosen if overlap(c) > 0]
        if chosen:
            return max(chosen, key=overlap)
        audio = [
            item for item in timeline.clips
            if not timeline.is_video_track(item.track) and audible(item) and overlap(item) > 0
        ]
        if audio:
            return max(audio, key=overlap)
        return clip if audible(clip) else None

    def _beat_times(
        self, clip, start_us: int, end_us: int, music_ids: list[str] | None = None
    ) -> list[int]:
        """Temps de la musique (µs timeline) entre ``start_us`` et ``end_us``.

        V0.10.3 : suivi du tempo (``track_beats``) sur la plage élargie de
        quelques secondes, pour que le tempo soit bien établi même sur un
        clip court.
        """

        from cuvio.services.beat_detection import decode_mono, track_beats

        source = self._music_clip(clip, start_us, end_us, music_ids)
        if source is None:
            return []
        media = self.project.media[source.media_id]
        context = 4_000_000
        s0 = max(source.timeline_start_us, start_us - context)
        e0 = min(source.timeline_end_us, end_us + context)
        if min(source.timeline_end_us, end_us) - max(source.timeline_start_us, start_us) < 200_000:
            return []
        speed = max(0.01, float(source.speed_percent) / 100.0)
        source_start = source.source_in_us + source.timeline_to_source_offset_us(
            s0 - source.timeline_start_us
        )
        samples = decode_mono(
            media.source_path, source_start / 1_000_000, (e0 - s0) / 1_000_000 * speed
        )
        lo = max(start_us, source.timeline_start_us)
        hi = min(end_us, source.timeline_end_us)
        times = (s0 + int(round(t / speed * 1_000_000)) for t in track_beats(samples))
        return [t for t in times if lo <= t < hi]

    def _recipe_targets(self, clip, start_us: int, end_us: int) -> list:
        """Clips de la même piste couverts par l'effet, à partir de ``clip``."""

        targets = [clip]
        for other in sorted(self.project.timeline.clips, key=lambda c: c.timeline_start_us):
            if other is clip or other.track != clip.track:
                continue
            if other.timeline_start_us < clip.timeline_end_us:
                continue
            if other.timeline_start_us >= end_us:
                break
            media = self.project.media.get(other.media_id)
            if media is None or not media.has_video:
                continue
            targets.append(other)
        return targets

    def _place_recipe_sound(
        self, sound_key: str, position_us: int, *, end_limit_us: int | None = None,
        path: str | None = None,
    ) -> str:
        """Importe le bruitage et le pose sur la première piste audio libre.

        V0.10.2 : le son s'arrête (avec un court fondu) à ``end_limit_us``,
        la fin du dernier clip touché par l'effet.
        """

        from cuvio.services.sfx_library import sound_path

        path = path or sound_path(sound_key)
        media, _created = self.media_library.import_file(self.project, str(path))
        length = None
        if end_limit_us is not None and position_us + media.duration_us > end_limit_us:
            length = max(TimelineEngine.MIN_CLIP_DURATION_US, int(end_limit_us - position_us))
        timeline = self.project.timeline
        tracks = list(timeline.audio_track_ids)
        for attempt in range(2):
            for track in tracks:
                try:
                    placed = self.timeline_engine.insert_media(
                        media,
                        timeline_start_us=int(position_us),
                        ripple_on_collision=False,
                        track=track,
                        clip_duration_us=length,
                    )
                    if length is not None:
                        placed.audio_fade_out_us = min(120_000, placed.duration_us // 2)
                    return ""
                except TimelineError:
                    continue
            if attempt == 0:
                try:
                    tracks = [self.timeline_engine.add_audio_track()]
                except TimelineError:
                    break
        return " (pas de piste audio libre : bruitage non ajouté)"

    def remove_clip_effect(self, clip_id: str, effect_id: str) -> None:
        if self._clip(clip_id) is None:
            return
        before = self._snapshot()
        try:
            self.timeline_engine.remove_clip_effect(clip_id, effect_id)
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return
        self._timeline_mutated(
            "Effet retiré.",
            history_label="Suppression d’un effet",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )

    def move_clip_effect(self, clip_id: str, effect_id: str, offset: int) -> None:
        if self._clip(clip_id) is None:
            return
        before = self._snapshot()
        try:
            self.timeline_engine.move_clip_effect(clip_id, effect_id, offset)
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return
        self._timeline_mutated(
            "Ordre des effets modifié.",
            history_label="Ordre des effets",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )

    def begin_direct_visual_edit(self, clip_id: str) -> None:
        if self._clip(clip_id) is None:
            return
        if self._direct_edit_clip_id != str(clip_id):
            self._direct_edit_before = self._snapshot()
            self._direct_edit_clip_id = str(clip_id)
        self.playback.pause()

    def begin_direct_title_edit(self, title_id: str) -> None:
        if self._title(title_id) is None:
            return
        token = f"title:{title_id}"
        if self._direct_edit_clip_id != token:
            self._direct_edit_before = self._snapshot()
            self._direct_edit_clip_id = token
        self.playback.pause()

    def begin_direct_subtitle_edit(self, cue_id: str) -> None:
        if not any(cue.id == str(cue_id) for cue in self.project.subtitles):
            return
        if self.project.subtitle_track.locked:
            self.errorOccurred.emit("La piste de sous-titres est verrouillée.")
            return
        token = f"subtitle:{cue_id}"
        if self._direct_edit_clip_id != token:
            self._direct_edit_before = self._snapshot()
            self._direct_edit_clip_id = token
        self.playback.pause()

    def preview_direct_subtitle_position(
        self, cue_id: str, values: dict[str, float]
    ) -> None:
        token = f"subtitle:{cue_id}"
        if self._direct_edit_clip_id != token:
            self.begin_direct_subtitle_edit(cue_id)
        if self._direct_edit_clip_id != token:
            return
        self._apply_direct_subtitle_position(values)
        self.playback.refresh_current_frame()

    def commit_direct_subtitle_position(
        self, cue_id: str, values: dict[str, float]
    ) -> None:
        token = f"subtitle:{cue_id}"
        if self._direct_edit_clip_id != token:
            self.begin_direct_subtitle_edit(cue_id)
        if self._direct_edit_clip_id != token:
            return
        before = self._direct_edit_before
        self._apply_direct_subtitle_position(values)
        self._clear_direct_edit()
        if before is None:
            return
        resized = "font_size_px" in values
        self._timeline_mutated(
            "Taille des sous-titres changée dans le lecteur." if resized
            else "Sous-titres déplacés dans le lecteur.",
            history_label="Taille des sous-titres" if resized
            else "Position verticale des sous-titres",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )

    def preview_direct_title_transform(
        self, title_id: str, values: dict[str, float]
    ) -> None:
        token = f"title:{title_id}"
        if self._direct_edit_clip_id != token:
            self.begin_direct_title_edit(title_id)
        try:
            self._apply_direct_title_transform(title_id, values)
        except (TimelineError, TypeError, ValueError) as exc:
            self.errorOccurred.emit(str(exc))

    def commit_direct_title_transform(
        self, title_id: str, values: dict[str, float]
    ) -> None:
        token = f"title:{title_id}"
        if self._direct_edit_clip_id != token:
            self.begin_direct_title_edit(title_id)
        before = self._direct_edit_before
        try:
            self._apply_direct_title_transform(title_id, values)
        except (TimelineError, TypeError, ValueError) as exc:
            self.errorOccurred.emit(str(exc))
            self._clear_direct_edit()
            return
        self._clear_direct_edit()
        if before is None:
            return
        self._timeline_mutated(
            "Titre déplacé dans le lecteur.",
            history_label="Transformation directe du titre",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )

    def preview_direct_transform(
        self, clip_id: str, values: dict[str, float]
    ) -> None:
        if self._direct_edit_clip_id != str(clip_id):
            self.begin_direct_visual_edit(clip_id)
        try:
            self._apply_direct_transform(clip_id, values)
        except (TimelineError, TypeError, ValueError) as exc:
            self.errorOccurred.emit(str(exc))
            return
        self.playback.refresh_current_frame()

    def commit_direct_transform(
        self, clip_id: str, values: dict[str, float]
    ) -> None:
        if self._direct_edit_clip_id != str(clip_id):
            self.begin_direct_visual_edit(clip_id)
        before = self._direct_edit_before
        try:
            self._apply_direct_transform(clip_id, values)
        except (TimelineError, TypeError, ValueError) as exc:
            self.errorOccurred.emit(str(exc))
            self._clear_direct_edit()
            return
        self._clear_direct_edit()
        if before is None:
            return
        self._timeline_mutated(
            "Transformation directe appliquée.",
            history_label="Transformation directe",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )

    def preview_direct_crop(
        self, clip_id: str, values: dict[str, object]
    ) -> None:
        if self._direct_edit_clip_id != str(clip_id):
            self.begin_direct_visual_edit(clip_id)
        try:
            self._apply_direct_crop(clip_id, values)
        except (TimelineError, TypeError, ValueError) as exc:
            self.errorOccurred.emit(str(exc))
            return
        self.playback.refresh_current_frame()

    def commit_direct_crop(
        self, clip_id: str, values: dict[str, object]
    ) -> None:
        if self._direct_edit_clip_id != str(clip_id):
            self.begin_direct_visual_edit(clip_id)
        before = self._direct_edit_before
        try:
            self._apply_direct_crop(clip_id, values)
        except (TimelineError, TypeError, ValueError) as exc:
            self.errorOccurred.emit(str(exc))
            self._clear_direct_edit()
            return
        self._clear_direct_edit()
        if before is None:
            return
        self._timeline_mutated(
            "Recadrage direct appliqué.",
            history_label="Recadrage direct",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )

    def _apply_direct_transform(
        self, clip_id: str, values: dict[str, float]
    ) -> None:
        clip = self._clip(clip_id)
        if clip is None:
            return
        relative_time = self._clip_relative_frame_time(clip)
        static_values: dict[str, float] = {}
        supported = {
            "position_x",
            "position_y",
            "scale_percent",
            "rotation_degrees",
            "opacity_percent",
        }
        for property_name, value in values.items():
            if property_name not in supported:
                continue
            numeric_value = float(value)
            if clip.has_property_animation(property_name):
                existing = next(
                    (
                        item
                        for item in clip.keyframes_for(property_name)
                        if item.time_us == relative_time
                    ),
                    None,
                )
                self.timeline_engine.set_property_keyframe(
                    clip_id,
                    property_name,
                    relative_time,
                    numeric_value,
                    existing.interpolation if existing is not None else "smooth",
                )
            else:
                static_values[property_name] = numeric_value
        if static_values:
            self.timeline_engine.set_clip_transform(clip_id, **static_values)

    def _apply_direct_title_transform(
        self, title_id: str, values: dict[str, float]
    ) -> None:
        title = self._title(title_id)
        if title is None:
            return
        relative_time = self._title_relative_frame_time(title)
        static_values: dict[str, float] = {}
        supported = {
            "position_x", "position_y", "scale_percent", "scale_x_percent",
            "scale_y_percent", "rotation_degrees", "opacity_percent",
            "crop_left_percent", "crop_right_percent", "directional_blur_px",
            "directional_blur_angle_degrees",
        }
        for property_name, value in values.items():
            if property_name not in supported:
                continue
            numeric_value = float(value)
            if title.has_property_animation(property_name):
                existing = next(
                    (
                        item
                        for item in title.keyframes_for(property_name)
                        if item.time_us == relative_time
                    ),
                    None,
                )
                self.timeline_engine.set_title_property_keyframe(
                    title_id,
                    property_name,
                    relative_time,
                    numeric_value,
                    existing.interpolation if existing is not None else "smooth",
                )
            else:
                static_values[property_name] = numeric_value
        if static_values:
            self.timeline_engine.set_title_properties(title_id, static_values)

    def _apply_subtitle_size(self, size: float) -> None:
        """V0.13.7 : la taille change pour tous les sous-titres (style de la piste) ;
        un sous-titre qui a sa propre taille suit dans la même proportion."""

        track = self.project.subtitle_track
        old = max(1.0, float(track.style.font_size_px))
        track.style.font_size_px = size
        track.clamp()
        ratio = track.style.font_size_px / old
        if abs(ratio - 1.0) < 1e-6:
            return
        for cue in self.project.subtitles:
            style = cue.look.get("style") if cue.look else None
            if isinstance(style, dict) and "font_size_px" in style:
                cue.look = {**cue.look, "style": {
                    **style, "font_size_px": round(float(style["font_size_px"]) * ratio, 2)}}

    def _apply_direct_subtitle_position(self, values: dict[str, float]) -> None:
        if self.project.subtitle_track.locked:
            return
        if "font_size_px" in values:
            self._apply_subtitle_size(float(values["font_size_px"]))
            return
        if "position_y_percent" not in values:
            return
        position = max(5.0, min(95.0, float(values["position_y_percent"])))
        # A caption with its own position (V0.4.9.11) moves alone.
        token = str(self._direct_edit_clip_id or "")
        cue_id = token[len("subtitle:"):] if token.startswith("subtitle:") else ""
        for cue in self.project.subtitles:
            if cue.id == cue_id and "position_y_percent" in cue.look:
                cue.look = {**cue.look, "position_y_percent": round(position, 4)}
                return
        self.project.subtitle_track.position_y_percent = position
        self.project.subtitle_track.clamp()

    def toggle_title_property_keyframe(
        self,
        title_id: str,
        property_name: str,
        timeline_position_us: int,
        value: float,
    ) -> None:
        title = self._title(title_id)
        if title is None:
            return
        relative_time = self._title_relative_frame_time(
            title,
            timeline_position_us,
        )
        existing = next(
            (
                item
                for item in title.keyframes_for(property_name)
                if item.time_us == relative_time
            ),
            None,
        )
        before = self._snapshot()
        try:
            if existing is None:
                self.timeline_engine.set_title_property_keyframe(
                    title_id,
                    property_name,
                    relative_time,
                    float(value),
                    "smooth",
                )
                message = "Keyframe de titre ajoutée."
                history = "Ajout d’une keyframe de titre"
            else:
                current_value = title.property_value_at(
                    property_name,
                    title.timeline_start_us + relative_time,
                )
                self.timeline_engine.remove_title_property_keyframe(
                    title_id,
                    property_name,
                    relative_time,
                )
                if not title.has_property_animation(property_name):
                    self.timeline_engine.set_title_properties(
                        title_id,
                        {property_name: current_value},
                    )
                message = "Keyframe de titre supprimée."
                history = "Suppression d’une keyframe de titre"
        except (TimelineError, TypeError, ValueError) as exc:
            self.errorOccurred.emit(str(exc))
            return
        self._timeline_mutated(
            message,
            history_label=history,
            before=before,
            seek_position=title.timeline_start_us + relative_time,
        )

    def set_title_property_keyframe_interpolation(
        self,
        title_id: str,
        property_name: str,
        time_us: int,
        interpolation: str,
    ) -> None:
        before = self._snapshot()
        try:
            self.timeline_engine.set_title_property_keyframe_interpolation(
                title_id,
                property_name,
                int(time_us),
                interpolation,
            )
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return
        self._timeline_mutated(
            "Interpolation du titre modifiée.",
            history_label="Interpolation d’une propriété de titre",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )

    def restore_title(self, title_id: str, snapshot: dict[str, object]) -> None:
        """Put a title back in a previously memorised state (one undo step).

        Everything is restored (text, style, transforms, keyframes, effects)
        except its place on the timeline, which the user may have changed on
        purpose afterwards.
        """

        index = self.project.timeline.title_clip_index(str(title_id))
        if index < 0 or not isinstance(snapshot, dict):
            return
        current = self.project.timeline.title_clips[index]
        before = self._snapshot()
        try:
            restored = TitleClip.from_dict(deepcopy(snapshot))
            restored.id = current.id
            restored.timeline_start_us = current.timeline_start_us
            restored.track = current.track
            restored.clamp()
            self.project.timeline.title_clips[index] = restored
            try:
                self.timeline_engine.validate()
            except (TimelineError, TypeError, ValueError):
                self.project.timeline.title_clips[index] = current
                raise
        except (TimelineError, TypeError, ValueError, KeyError) as exc:
            self.errorOccurred.emit(f"Impossible de rétablir le titre : {exc}")
            return
        diagnostic_log("title_restored", title_id=current.id)
        self._timeline_mutated(
            "Modifications du titre annulées.",
            history_label="Annulation des modifications du titre",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )

    # -- Title keyframe « points » (several properties at one instant) -----

    def set_title_keyframe_point(
        self,
        title_id: str,
        timeline_position_us: int,
        values: dict[str, object],
    ) -> None:
        """Add or update one point memorising several properties at once."""

        title = self._title(title_id)
        if title is None or not values:
            return
        relative_time = self._title_relative_frame_time(title, int(timeline_position_us))
        before = self._snapshot()
        try:
            for property_name, value in dict(values).items():
                if property_name not in TITLE_ANIMATABLE_PROPERTIES:
                    continue
                existing = next(
                    (
                        item
                        for item in title.keyframes_for(property_name)
                        if item.time_us == relative_time
                    ),
                    None,
                )
                self.timeline_engine.set_title_property_keyframe(
                    title_id,
                    property_name,
                    relative_time,
                    float(value),
                    existing.interpolation if existing is not None else "smooth",
                )
        except (TimelineError, TypeError, ValueError) as exc:
            self.errorOccurred.emit(str(exc))
            return
        self._timeline_mutated(
            "Point d’animation enregistré.",
            history_label="Point d’animation de titre",
            before=before,
            seek_position=title.timeline_start_us + relative_time,
        )

    def remove_title_keyframe_point(self, title_id: str, timeline_position_us: int) -> None:
        title = self._title(title_id)
        if title is None:
            return
        relative_time = self._title_relative_frame_time(title, int(timeline_position_us))
        names = [
            name
            for name in tuple(TITLE_ANIMATABLE_PROPERTIES)
            if any(item.time_us == relative_time for item in title.keyframes_for(name))
        ]
        if not names:
            return
        before = self._snapshot()
        try:
            for name in names:
                current_value = title.property_value_at(
                    name, title.timeline_start_us + relative_time
                )
                self.timeline_engine.remove_title_property_keyframe(
                    title_id, name, relative_time
                )
                if not title.has_property_animation(name):
                    self.timeline_engine.set_title_properties(
                        title_id, {name: current_value}
                    )
        except (TimelineError, TypeError, ValueError) as exc:
            self.errorOccurred.emit(str(exc))
            return
        self._timeline_mutated(
            "Point d’animation supprimé.",
            history_label="Suppression d’un point d’animation de titre",
            before=before,
            seek_position=title.timeline_start_us + relative_time,
        )

    def set_title_keyframe_point_interpolation(
        self, title_id: str, timeline_position_us: int, interpolation: str
    ) -> None:
        title = self._title(title_id)
        if title is None:
            return
        relative_time = self._title_relative_frame_time(title, int(timeline_position_us))
        names = [
            name
            for name in tuple(TITLE_ANIMATABLE_PROPERTIES)
            if any(item.time_us == relative_time for item in title.keyframes_for(name))
        ]
        if not names:
            return
        before = self._snapshot()
        try:
            for name in names:
                self.timeline_engine.set_title_property_keyframe_interpolation(
                    title_id, name, relative_time, interpolation
                )
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return
        self._timeline_mutated(
            "Mouvement entre les points modifié.",
            history_label="Interpolation d’un point de titre",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )

    def clear_title_keyframes(self, title_id: str, values: dict[str, object] | None = None) -> None:
        """Remove every manual keyframe and keep the displayed state."""

        title = self._title(title_id)
        if title is None:
            return
        names = [
            name for name in tuple(TITLE_ANIMATABLE_PROPERTIES)
            if title.has_property_animation(name)
        ]
        if not names:
            return
        position = min(
            max(self.playback.timeline_position_us, title.timeline_start_us),
            title.timeline_end_us,
        )
        kept = {name: title.property_value_at(name, position) for name in names}
        for name, value in dict(values or {}).items():
            if name in kept:
                kept[name] = float(value)
        before = self._snapshot()
        try:
            for name in names:
                self.timeline_engine.clear_title_property_keyframes(title_id, name)
            self.timeline_engine.set_title_properties(title_id, kept)
        except (TimelineError, TypeError, ValueError) as exc:
            self.errorOccurred.emit(str(exc))
            return
        self._timeline_mutated(
            "Animation manuelle du titre effacée.",
            history_label="Effacement de l’animation du titre",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )

    def set_title_animation(
        self,
        title_id: str,
        category: str,
        effect_id: str,
        duration_frames: int,
        parameters: dict[str, object] | None = None,
    ) -> None:
        """Apply/replace a semantic title animation as one undoable edit."""

        before = self._snapshot()
        if effect_id == "letter_fade":
            # V0.12.4 : la durée découle du délai entre deux lettres.
            current = self._title(title_id)
            if current is not None:
                duration_frames = self._letter_fade_frames(current.text, parameters)
        try:
            title = self.timeline_engine.set_title_animation(
                title_id,
                category,
                effect_id,
                duration_frames,
                parameters,
            )
        except (TimelineError, TypeError, ValueError) as exc:
            self.errorOccurred.emit(str(exc))
            return
        self._timeline_mutated(
            "Animation de titre appliquée.",
            history_label="Application d’une animation de titre",
            before=before,
            seek_position=max(
                title.timeline_start_us,
                min(self.playback.timeline_position_us, title.timeline_end_us - 1),
            ),
        )

    def _letter_fade_frames(self, text: str, parameters) -> int:
        from cuvio.core.title_animation_catalog import letter_fade_duration_frames

        try:
            delay = float(dict(parameters or {}).get("letter_delay_s", 0.1))
        except (TypeError, ValueError):
            delay = 0.1
        settings = self.project.settings
        return letter_fade_duration_frames(text, delay, settings.fps_numerator,
                                           settings.fps_denominator)

    def remove_title_animation(self, title_id: str, category: str) -> None:
        """Remove one slot while keeping all manually-authored keyframes."""

        before = self._snapshot()
        try:
            title = self.timeline_engine.remove_title_animation(title_id, category)
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return
        self._timeline_mutated(
            "Animation de titre retirée.",
            history_label="Suppression d’une animation de titre",
            before=before,
            seek_position=max(
                title.timeline_start_us,
                min(self.playback.timeline_position_us, title.timeline_end_us - 1),
            ),
        )

    def _apply_direct_crop(
        self, clip_id: str, values: dict[str, object]
    ) -> None:
        clip = self._clip(clip_id)
        if clip is None:
            return
        self.timeline_engine.set_clip_crop(
            clip_id,
            left_percent=float(
                values.get("crop_left_percent", clip.crop_left_percent)
            ),
            right_percent=float(
                values.get("crop_right_percent", clip.crop_right_percent)
            ),
            top_percent=float(
                values.get("crop_top_percent", clip.crop_top_percent)
            ),
            bottom_percent=float(
                values.get("crop_bottom_percent", clip.crop_bottom_percent)
            ),
            ratio=str(values.get("crop_ratio", "free")),
        )

    def _apply_direct_color(
        self, clip_id: str, values: dict[str, float]
    ) -> None:
        clip = self._clip(clip_id)
        if clip is None:
            return
        relative_time = self._clip_relative_frame_time(clip)
        static_values: dict[str, float] = {}
        for property_name, value in values.items():
            if property_name not in COLOR_PROPERTY_DEFAULTS:
                continue
            if clip.has_property_animation(property_name):
                existing = next(
                    (
                        item
                        for item in clip.keyframes_for(property_name)
                        if item.time_us == relative_time
                    ),
                    None,
                )
                self.timeline_engine.set_property_keyframe(
                    clip_id,
                    property_name,
                    relative_time,
                    float(value),
                    existing.interpolation if existing is not None else "smooth",
                )
            else:
                static_values[property_name] = float(value)
        if static_values:
            self.timeline_engine.set_clip_color(clip_id, **static_values)

    def _clear_direct_edit(self) -> None:
        self._direct_edit_before = None
        self._direct_edit_clip_id = None

    def toggle_property_keyframe(
        self,
        clip_id: str,
        property_name: str,
        timeline_position_us: int,
        value: float,
    ) -> None:
        clip = self._clip(clip_id)
        if clip is None:
            return
        relative_time = self._clip_relative_frame_time(
            clip,
            timeline_position_us,
        )
        existing = next(
            (
                item
                for item in clip.keyframes_for(property_name)
                if item.time_us == relative_time
            ),
            None,
        )
        before = self._snapshot()
        try:
            if existing is None:
                self.timeline_engine.set_property_keyframe(
                    clip_id,
                    property_name,
                    relative_time,
                    float(value),
                    "smooth",
                )
                message = "Keyframe ajoutée."
                history = "Ajout d’une keyframe de propriété"
            else:
                current_value = clip.property_value_at(
                    property_name,
                    clip.timeline_start_us + relative_time,
                )
                self.timeline_engine.remove_property_keyframe(
                    clip_id,
                    property_name,
                    relative_time,
                )
                if not clip.has_property_animation(property_name):
                    self._set_static_property(clip_id, property_name, current_value)
                message = "Keyframe supprimée."
                history = "Suppression d’une keyframe de propriété"
            if property_name in {"position_x", "position_y", "scale_percent"}:
                clip.auto_reframe = False
        except (TimelineError, TypeError, ValueError) as exc:
            self.errorOccurred.emit(str(exc))
            return
        self._timeline_mutated(
            message,
            history_label=history,
            before=before,
            seek_position=clip.timeline_start_us + relative_time,
        )

    def set_property_keyframe_interpolation(
        self,
        clip_id: str,
        property_name: str,
        time_us: int,
        interpolation: str,
    ) -> None:
        before = self._snapshot()
        try:
            self.timeline_engine.set_property_keyframe_interpolation(
                clip_id,
                property_name,
                int(time_us),
                interpolation,
            )
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return
        self._timeline_mutated(
            "Interpolation de la propriété modifiée.",
            history_label="Interpolation d’une propriété",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )

    def reset_clip_property(self, clip_id: str, property_name: str) -> None:
        defaults = {
            "position_x": 0.0,
            "position_y": 0.0,
            "scale_percent": 100.0,
            "opacity_percent": 100.0,
            "volume_db": 0.0,
            **COLOR_PROPERTY_DEFAULTS,
        }
        if property_name not in defaults:
            self.errorOccurred.emit("Cette propriété ne peut pas être réinitialisée.")
            return
        clip = self._clip(clip_id)
        if clip is None:
            return
        before = self._snapshot()
        try:
            self.timeline_engine.clear_property_keyframes(clip_id, property_name)
            self._set_static_property(clip_id, property_name, defaults[property_name])
            if property_name in {"position_x", "position_y", "scale_percent"}:
                clip.auto_reframe = False
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return
        self._timeline_mutated(
            "Propriété réinitialisée.",
            history_label="Réinitialisation d’une propriété",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )

    def copy_clip_properties(self, clip_id: str) -> None:
        clip = self._clip(clip_id)
        if clip is None:
            return
        self._properties_clipboard = {
            "position_x": clip.position_x,
            "position_y": clip.position_y,
            "scale_percent": clip.scale_percent,
            "rotation_degrees": clip.rotation_degrees,
            "opacity_percent": clip.opacity_percent,
            "color_correction_enabled": clip.color_correction_enabled,
            "lut_path": clip.lut_path,
            "lut_name": clip.lut_name,
            "lut_enabled": clip.lut_enabled,
            "lut_intensity_percent": clip.lut_intensity_percent,
            **{name: float(getattr(clip, name)) for name in COLOR_PROPERTY_NAMES},
            "crop_left_percent": clip.crop_left_percent,
            "crop_right_percent": clip.crop_right_percent,
            "crop_top_percent": clip.crop_top_percent,
            "crop_bottom_percent": clip.crop_bottom_percent,
            "crop_ratio": clip.crop_ratio,
            "flip_horizontal": clip.flip_horizontal,
            "flip_vertical": clip.flip_vertical,
            "volume_db": clip.volume_db,
            "muted": clip.muted,
            "video_fade_in_us": clip.video_fade_in_us,
            "video_fade_out_us": clip.video_fade_out_us,
            "audio_fade_in_us": clip.audio_fade_in_us,
            "audio_fade_out_us": clip.audio_fade_out_us,
            "auto_reframe": clip.auto_reframe,
            "property_keyframes": {
                name: [item.to_dict() for item in values]
                for name, values in clip.property_keyframes.items()
            },
        }
        self.statusMessage.emit("Propriétés du clip copiées.")

    def paste_clip_properties(self, clip_id: str) -> None:
        if self._properties_clipboard is None:
            self.statusMessage.emit("Aucune propriété n’a encore été copiée.")
            return
        clip = self._clip(clip_id)
        if clip is None:
            return
        media = self.project.media.get(clip.media_id)
        if media is None:
            return
        values = deepcopy(self._properties_clipboard)
        before = self._snapshot()
        try:
            if media.has_video:
                self.timeline_engine.set_clip_transform(
                    clip_id,
                    position_x=float(values["position_x"]),
                    position_y=float(values["position_y"]),
                    scale_percent=float(values["scale_percent"]),
                    rotation_degrees=float(values["rotation_degrees"]),
                    opacity_percent=float(values["opacity_percent"]),
                )
                self.timeline_engine.set_clip_fades(
                    clip_id,
                    video_fade_in_us=int(values["video_fade_in_us"]),
                    video_fade_out_us=int(values["video_fade_out_us"]),
                )
                self.timeline_engine.set_clip_crop(
                    clip_id,
                    left_percent=float(values.get("crop_left_percent", 0.0)),
                    right_percent=float(values.get("crop_right_percent", 0.0)),
                    top_percent=float(values.get("crop_top_percent", 0.0)),
                    bottom_percent=float(values.get("crop_bottom_percent", 0.0)),
                    ratio=str(values.get("crop_ratio", "free")),
                )
                self.timeline_engine.set_clip_flips(
                    clip_id,
                    horizontal=bool(values.get("flip_horizontal", False)),
                    vertical=bool(values.get("flip_vertical", False)),
                )
                self.timeline_engine.set_clip_color(
                    clip_id,
                    enabled=bool(values.get("color_correction_enabled", True)),
                    **{
                        name: float(values.get(name, COLOR_PROPERTY_DEFAULTS[name]))
                        for name in COLOR_PROPERTY_NAMES
                    },
                )
                self.timeline_engine.set_clip_lut(
                    clip_id,
                    path=str(values.get("lut_path", "")),
                    name=str(values.get("lut_name", "")),
                    enabled=bool(values.get("lut_enabled", True)),
                    intensity_percent=float(
                        values.get("lut_intensity_percent", 100.0)
                    ),
                )
            if media.has_audio:
                self.timeline_engine.set_clip_audio(
                    clip_id,
                    volume_db=float(values["volume_db"]),
                    muted=bool(values["muted"]),
                )
                self.timeline_engine.set_clip_fades(
                    clip_id,
                    audio_fade_in_us=int(values["audio_fade_in_us"]),
                    audio_fade_out_us=int(values["audio_fade_out_us"]),
                )
            restored: dict[str, list[PropertyKeyframe]] = {}
            raw_properties = values.get("property_keyframes", {})
            if isinstance(raw_properties, dict):
                for name, raw_keyframes in raw_properties.items():
                    if (name == "volume_db" and not media.has_audio) or (
                        name != "volume_db" and not media.has_video
                    ):
                        continue
                    restored[name] = [
                        PropertyKeyframe.from_dict(item, name)
                        for item in raw_keyframes
                        if isinstance(item, dict)
                    ]
            clip.property_keyframes = restored
            clip.clamp_keyframes()
            clip.auto_reframe = bool(values.get("auto_reframe", False))
        except (TimelineError, TypeError, ValueError, KeyError) as exc:
            self.errorOccurred.emit(f"Impossible de coller les propriétés : {exc}")
            return
        self._timeline_mutated(
            "Propriétés appliquées au clip.",
            history_label="Collage des propriétés",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )

    def _set_static_property(
        self,
        clip_id: str,
        property_name: str,
        value: float,
    ) -> None:
        if property_name.startswith("effect:"):
            self.timeline_engine.update_clip_effect(
                clip_id, property_name[len("effect:"):], amount=value
            )
        elif property_name == "volume_db":
            self.timeline_engine.set_clip_audio(clip_id, volume_db=value)
        elif property_name in COLOR_PROPERTY_DEFAULTS:
            self.timeline_engine.set_clip_color(
                clip_id,
                **{property_name: value},
            )
        else:
            self.timeline_engine.set_clip_transform(
                clip_id,
                **{property_name: value},
            )

    def add_transform_keyframe(
        self,
        clip_id: str,
        timeline_position_us: int,
        values: dict[str, object],
    ) -> None:
        clip = self._clip(clip_id)
        if clip is None:
            return
        before = self._snapshot()
        relative_time = self._clip_relative_frame_time(
            clip, timeline_position_us
        )
        current = clip.transform_at(clip.timeline_start_us + relative_time)
        media = self.project.media.get(clip.media_id)
        if media is None:
            return
        interpolation = str(values.get("interpolation", "smooth"))
        try:
            if media.has_video:
                self.timeline_engine.set_transform_keyframe(
                    clip_id,
                    relative_time,
                    position_x=float(values.get("position_x", current[0])),
                    position_y=float(values.get("position_y", current[1])),
                    scale_percent=float(values.get("scale_percent", current[2])),
                    interpolation=interpolation,
                )
                for property_name, fallback in (
                    ("rotation_degrees", clip.rotation_degrees),
                    ("opacity_percent", clip.opacity_percent),
                    *(
                        (name, float(getattr(clip, name)))
                        for name in COLOR_PROPERTY_NAMES
                    ),
                ):
                    self.timeline_engine.set_property_keyframe(
                        clip_id,
                        property_name,
                        relative_time,
                        float(values.get(property_name, fallback)),
                        interpolation,
                    )
            if media.has_audio:
                self.timeline_engine.set_property_keyframe(
                    clip_id,
                    "volume_db",
                    relative_time,
                    float(values.get("volume_db", clip.volume_db)),
                    interpolation,
                )
        except (TimelineError, TypeError, ValueError) as exc:
            self.errorOccurred.emit(str(exc))
            return
        self._timeline_mutated(
            "Keyframe ajoutée ou actualisée.",
            history_label="Ajout d’une keyframe",
            before=before,
            seek_position=clip.timeline_start_us + relative_time,
        )

    def set_transform_keyframe_values(
        self,
        clip_id: str,
        time_us: int,
        values: dict[str, float],
    ) -> None:
        """Update exactly one selected keyframe without inferring the playhead."""

        clip = self._clip(clip_id)
        if clip is None:
            return
        keyframe = next(
            (
                item
                for item in clip.transform_keyframes
                if item.time_us == int(time_us)
            ),
            None,
        )
        if keyframe is None:
            self.errorOccurred.emit("Cette keyframe n’existe plus.")
            return
        before = self._snapshot()
        try:
            self.timeline_engine.set_transform_keyframe(
                clip_id,
                keyframe.time_us,
                position_x=float(values.get("position_x", keyframe.position_x)),
                position_y=float(values.get("position_y", keyframe.position_y)),
                scale_percent=float(
                    values.get("scale_percent", keyframe.scale_percent)
                ),
                interpolation=keyframe.interpolation,
            )
            for property_name in ("rotation_degrees", "opacity_percent"):
                if property_name not in values:
                    continue
                existing = next(
                    (
                        item
                        for item in clip.keyframes_for(property_name)
                        if item.time_us == keyframe.time_us
                    ),
                    None,
                )
                self.timeline_engine.set_property_keyframe(
                    clip_id,
                    property_name,
                    keyframe.time_us,
                    float(values[property_name]),
                    existing.interpolation if existing else keyframe.interpolation,
                )
        except (TimelineError, TypeError, ValueError) as exc:
            self.errorOccurred.emit(str(exc))
            return
        self._timeline_mutated(
            "Keyframe modifiée.",
            history_label="Modification d’une keyframe",
            before=before,
            seek_position=clip.timeline_start_us + keyframe.time_us,
        )

    def remove_transform_keyframe(self, clip_id: str, time_us: int) -> None:
        clip = self._clip(clip_id)
        if clip is None:
            return
        before = self._snapshot()
        try:
            self.timeline_engine.remove_transform_keyframe(clip_id, int(time_us))
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return
        self._timeline_mutated(
            "Keyframe supprimée.",
            history_label="Suppression d’une keyframe",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )

    def apply_autozoom_keyframes(
        self,
        clip_id: str,
        keyframes: list[TransformKeyframe],
        *,
        replace_existing: bool = True,
        auto_reframe: bool = False,
    ) -> None:
        clip = self._clip(clip_id)
        if clip is None:
            return
        if not keyframes:
            if replace_existing and clip.transform_keyframes:
                before = self._snapshot()
                try:
                    self.timeline_engine.clear_transform_keyframes(clip_id)
                    clip.auto_reframe = False
                except TimelineError as exc:
                    self.errorOccurred.emit(str(exc))
                    return
                self._timeline_mutated(
                    "Clip trop court ou sans parole : animation existante retirée.",
                    history_label="Nettoyage autozoom",
                    before=before,
                    seek_position=self.playback.timeline_position_us,
                )
                return
            self.statusMessage.emit(
                "Aucune séquence parlée assez longue pour générer un autozoom."
            )
            return
        before = self._snapshot()
        try:
            values = keyframes if replace_existing else [*clip.transform_keyframes, *keyframes]
            self.timeline_engine.set_transform_keyframes(clip_id, values)
            clip.auto_reframe = bool(auto_reframe and replace_existing)
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return
        if before == self._snapshot():
            self.statusMessage.emit("Aucun autozoom à appliquer sur ce clip.")
            return
        self._timeline_mutated(
            f"Autozoom appliqué ({len(keyframes)} keyframes).",
            history_label="Autozoom",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )

    def clear_transform_keyframes(self, clip_id: str) -> None:
        clip = self._clip(clip_id)
        # V0.9.1 : un morceau coupé peut être animé sans point visible (les
        # images-clés voisines sont hors du clip) : il faut pouvoir l'effacer.
        if clip is None or not (clip.keyframe_times or clip.property_keyframes):
            return
        before = self._snapshot()
        current_position = self.playback.timeline_position_us
        current = clip.transform_at(current_position)
        rotation = clip.property_value_at("rotation_degrees", current_position)
        opacity = clip.property_value_at("opacity_percent", current_position)
        volume = clip.property_value_at("volume_db", current_position)
        color_values = {
            name: clip.property_value_at(name, current_position)
            for name in COLOR_PROPERTY_NAMES
        }
        try:
            for property_name in list(clip.property_keyframes):
                self.timeline_engine.clear_property_keyframes(
                    clip_id,
                    property_name,
                )
            clip.auto_reframe = False
            self.timeline_engine.set_clip_transform(
                clip_id,
                position_x=current[0],
                position_y=current[1],
                scale_percent=current[2],
                rotation_degrees=rotation,
                opacity_percent=opacity,
            )
            self.timeline_engine.set_clip_audio(clip_id, volume_db=volume)
            self.timeline_engine.set_clip_color(clip_id, **color_values)
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return
        self._timeline_mutated(
            "Animation supprimée ; la valeur actuelle est conservée.",
            history_label="Suppression des keyframes",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )

    def move_transform_keyframe(
        self, clip_id: str, old_time_us: int, new_time_us: int
    ) -> None:
        clip = self._clip(clip_id)
        if clip is None:
            return
        frame_us = frame_duration_us(
            self.project.settings.fps_numerator,
            self.project.settings.fps_denominator,
        )
        snapped = round(round(int(new_time_us) / frame_us) * frame_us)
        snapped = max(0, min(snapped, clip.duration_us))
        if snapped == int(old_time_us):
            return
        before = self._snapshot()
        try:
            self.timeline_engine.move_transform_keyframe(
                clip_id, int(old_time_us), snapped
            )
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            self.timelineChanged.emit(self.project.timeline)
            return
        self._timeline_mutated(
            "Keyframe déplacée.",
            history_label="Déplacement d’une keyframe",
            before=before,
            seek_position=clip.timeline_start_us + snapped,
        )

    def set_transform_keyframe_interpolation(
        self, clip_id: str, time_us: int, interpolation: str
    ) -> None:
        before = self._snapshot()
        try:
            self.timeline_engine.set_transform_keyframe_interpolation(
                clip_id, int(time_us), interpolation
            )
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return
        self._timeline_mutated(
            "Interpolation de la keyframe modifiée.",
            history_label="Interpolation d’une keyframe",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )

    def reset_clip_transform(self, clip_id: str) -> None:
        clip = self._clip(clip_id)
        if clip is None:
            return
        before = self._snapshot()
        try:
            for property_name in (
                "position_x",
                "position_y",
                "scale_percent",
                "rotation_degrees",
                "opacity_percent",
            ):
                self.timeline_engine.clear_property_keyframes(
                    clip_id,
                    property_name,
                )
            self.timeline_engine.set_clip_transform(
                clip_id,
                position_x=0.0,
                position_y=0.0,
                scale_percent=100.0,
                rotation_degrees=0.0,
                opacity_percent=100.0,
            )
            self.timeline_engine.set_clip_crop(
                clip_id,
                left_percent=0.0,
                right_percent=0.0,
                top_percent=0.0,
                bottom_percent=0.0,
                ratio="free",
            )
            self.timeline_engine.set_clip_flips(
                clip_id,
                horizontal=False,
                vertical=False,
            )
            clip.auto_reframe = False
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return
        self._timeline_mutated(
            "Transformation, recadrage et retournements réinitialisés.",
            history_label="Réinitialisation visuelle",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )

    def set_clip_fades(self, clip_id: str, values: dict[str, int]) -> None:
        clip = self._clip(clip_id)
        if clip is None:
            return
        before = self._snapshot()
        try:
            self.timeline_engine.set_clip_fades(clip_id, **values)
        except (TimelineError, TypeError) as exc:
            self.errorOccurred.emit(str(exc))
            return
        if before == self._snapshot():
            return
        self._timeline_mutated(
            "Fondus du clip modifiés.",
            history_label="Fondus du clip",
            before=before,
            seek_position=self.playback.timeline_position_us,
        )

    def copy_clips(self, clip_ids: list[str]) -> bool:
        ids = set(clip_ids)
        selected = [
            clip for clip in self.project.timeline.sorted_clips() if clip.id in ids
        ]
        if not selected:
            self.statusMessage.emit("Sélectionnez au moins un clip à copier.")
            return False
        origin = min(clip.timeline_start_us for clip in selected)
        self._clipboard = [
            {
                "media_id": clip.media_id,
                "offset_us": clip.timeline_start_us - origin,
                "source_in_us": clip.source_in_us,
                "source_out_us": clip.source_out_us,
                "volume_db": clip.volume_db,
                "muted": clip.muted,
                "track": clip.track,
                "position_x": clip.position_x,
                "position_y": clip.position_y,
                "scale_percent": clip.scale_percent,
                "rotation_degrees": clip.rotation_degrees,
                "opacity_percent": clip.opacity_percent,
                "color_correction_enabled": clip.color_correction_enabled,
                "lut_path": clip.lut_path,
                "lut_name": clip.lut_name,
                "lut_enabled": clip.lut_enabled,
                "lut_intensity_percent": clip.lut_intensity_percent,
                **{
                    name: float(getattr(clip, name))
                    for name in COLOR_PROPERTY_NAMES
                },
                "crop_left_percent": clip.crop_left_percent,
                "crop_right_percent": clip.crop_right_percent,
                "crop_top_percent": clip.crop_top_percent,
                "crop_bottom_percent": clip.crop_bottom_percent,
                "crop_ratio": clip.crop_ratio,
                "flip_horizontal": clip.flip_horizontal,
                "flip_vertical": clip.flip_vertical,
                "video_fade_in_us": clip.video_fade_in_us,
                "video_fade_out_us": clip.video_fade_out_us,
                "audio_fade_in_us": clip.audio_fade_in_us,
                "audio_fade_out_us": clip.audio_fade_out_us,
                "voice_enhancement_enabled": clip.voice_enhancement_enabled,
                "auto_reframe": clip.auto_reframe,
                "property_keyframes": {
                    name: [item.to_dict() for item in values]
                    for name, values in clip.property_keyframes.items()
                },
                "transform_keyframes": [
                    keyframe.to_dict() for keyframe in clip.transform_keyframes
                ],
            }
            for clip in selected
        ]
        self.statusMessage.emit(f"{len(selected)} clip(s) copié(s).")
        return True

    def cut_clips(self, clip_ids: list[str]) -> None:
        if self.copy_clips(clip_ids):
            self.delete_clips(clip_ids, ripple=False)

    def paste_clips(self, timeline_position_us: int) -> list[str]:
        if not self._clipboard:
            self.statusMessage.emit("Le presse-papiers de clips est vide.")
            return []
        before = self._snapshot()
        try:
            clips = self.timeline_engine.paste_clips(
                deepcopy(self._clipboard),
                self._snap_project_frame(timeline_position_us),
            )
        except TimelineError as exc:
            self.errorOccurred.emit(str(exc))
            return []
        self._timeline_mutated(
            f"{len(clips)} clip(s) collé(s).",
            history_label="Collage",
            before=before,
        )
        return [clip.id for clip in clips]

    def set_subtitle_text(self, cue_id: str, text: str, label: str = "Modification d’un sous-titre") -> bool:
        """V0.13.9 : nouveau texte d'un seul sous-titre (retour à la ligne choisi
        dans le lecteur), un seul Ctrl+Z ; les temps des mots sont gardés."""

        cues = list(self.project.subtitles)
        for index, cue in enumerate(cues):
            if cue.id == str(cue_id):
                if cue.text == text:
                    return False
                cues[index] = cue.edited(text=text)
                return self.set_subtitles(cues, history_label=str(label))
        return False

    def set_subtitles(
        self,
        cues: list[SubtitleCue],
        *,
        history_label: str = "Modification des sous-titres",
        mark_timeline_synced: bool = False,
        source_timeline_signature: str | None = None,
        language: str | None = None,
    ) -> bool:
        """Replace the editable subtitle track as one undoable operation.

        ``language`` (V0.13.0, transcription) : les sous-titres vont dans la
        piste de cette langue, qui devient active ; une piste d'une autre
        langue (traduction) est gardée.
        """

        if self.project.subtitle_track.locked:
            self.errorOccurred.emit("La piste de sous-titres est verrouillée.")
            return False

        normalized = normalized_subtitles([
            SubtitleCue.from_dict(cue.to_dict()) for cue in cues
        ])
        before = self._snapshot()
        previous_signature = self.project.subtitle_timeline_signature
        language_changed = False
        if language:
            from copy import deepcopy as _deepcopy

            from cuvio.core.subtitle_languages import find_track, switch_language

            code = str(language).strip().lower()
            project = self.project
            if code != project.subtitle_language:
                if find_track(project, code) is not None:
                    switch_language(project, code)
                elif project.subtitle_language:
                    from cuvio.core.subtitle_languages import store_language

                    store_language(project, code, [], _deepcopy(project.subtitle_track),
                                   activate=True)
                else:
                    project.subtitle_language = code
                language_changed = True
            project.subtitle_translated_from = ""
        self.project.subtitles = normalized
        if source_timeline_signature is not None:
            self.project.subtitle_timeline_signature = str(source_timeline_signature)
        elif mark_timeline_synced:
            self.project.subtitle_timeline_signature = timeline_audio_signature(
                self.project
            )
        if (
            before.get("subtitles")
            == [cue.to_dict() for cue in self.project.subtitles]
            and previous_signature == self.project.subtitle_timeline_signature
            and not language_changed
        ):
            return False
        self.project.touch()
        self._record_history(history_label, before)
        self._mark_dirty()
        self.projectChanged.emit(self.project)
        self.playback.refresh_timeline()
        self.statusMessage.emit(
            f"{len(self.project.subtitles)} sous-titre(s) enregistré(s) dans le projet."
        )
        diagnostic_log(
            "subtitle_project_updated",
            count=len(self.project.subtitles),
            label=history_label,
            # The transcription passes the signature it was made from.
            timeline_synced=bool(mark_timeline_synced or source_timeline_signature),
        )
        return True

    # -- V0.13.3 : personnes qui parlent ----------------------------------

    def can_detect_speakers(self) -> tuple[bool, str]:
        project = self.project
        if not project.subtitles:
            return False, "Transcrivez d’abord le montage (bouton « Transcrire »)."
        if project.subtitle_translated_from:
            return False, ("La piste affichée est une traduction : affichez la langue "
                           "d’origine pour reconnaître qui parle.")
        if not project.timeline.clips:
            return False, "La timeline est vide."
        return True, ""

    def _commit_speakers(self, before: dict[str, Any], speakers, cues, *,
                         history_label: str, message: str) -> bool:
        from cuvio.services.speaker_assign import colorized, follow_speakers

        project = self.project
        project.speakers = list(speakers)
        enabled = bool(project.subtitle_speaker_colors)
        project.subtitles = normalized_subtitles(colorized(cues, project.speakers, enabled))
        for track in project.subtitle_languages:
            track.cues = normalized_subtitles(colorized(
                follow_speakers(track.cues, project.subtitles), project.speakers, enabled))
        if self._same_project_state(before, self._snapshot()):
            return False
        project.touch()
        self._record_history(history_label, before)
        self._mark_dirty()
        self.projectChanged.emit(project)
        self.playback.refresh_timeline()
        self.statusMessage.emit(message)
        diagnostic_log("speakers_updated", label=history_label,
                       speakers=len(project.speakers), colors=enabled)
        return True

    def apply_speaker_detection(self, result: dict[str, Any]) -> bool:
        """Résultat de la reconnaissance des voix : sous-titres coupés aux
        changements de personne, noms gardés d'une fois à l'autre. Un Ctrl+Z."""

        from cuvio.services.speaker_assign import apply_detection

        project = self.project
        if project.subtitle_track.locked:
            self.errorOccurred.emit("La piste de sous-titres est verrouillée.")
            return False
        current = sorted(project.subtitles, key=lambda cue: (cue.start_us, cue.end_us))
        if [cue.to_dict() for cue in current] != [cue.to_dict() for cue in result["cues"]]:
            self.errorOccurred.emit(
                "Les sous-titres ont changé pendant l’écoute : relancez la reconnaissance.")
            return False
        before = self._snapshot()
        cues, speakers = apply_detection(
            current, result["owners"], result["labels"], result["units"],
            existing=project.speakers, max_lines=project.subtitle_track.max_lines)
        if project.subtitle_track.dialogue_dashes and len(speakers) >= 2:
            # V1.11.0 : répliques rapides et voix superposées : un sous-titre à tirets.
            from cuvio.services.speaker_assign import dialogue_cues, overlapped_ranges

            cues = dialogue_cues(cues, overlaps=overlapped_ranges(
                result["units"], result.get("overlap") or []))
        count = len(speakers)
        self._commit_speakers(
            before, speakers, cues, history_label="Reconnaissance des personnes",
            message=(f"{count} personne reconnue." if count == 1
                     else f"{count} personnes reconnues."))
        return True

    def set_cues_speaker(self, cue_ids, speaker_id: str) -> bool:
        """Personne de sous-titres choisis ; ``"+"`` = une nouvelle personne."""

        from cuvio.core.models import SPEAKER_COLORS, Speaker
        from cuvio.services.speaker_assign import with_speaker

        project = self.project
        if project.subtitle_track.locked:
            self.errorOccurred.emit("La piste de sous-titres est verrouillée.")
            return False
        before = self._snapshot()
        speakers = list(project.speakers)
        if speaker_id == "+":
            used = {speaker.id for speaker in speakers}
            number = 1
            while f"p{number}" in used:
                number += 1
            colors = {speaker.color for speaker in speakers}
            color = next((c for c in SPEAKER_COLORS if c not in colors), SPEAKER_COLORS[0])
            speakers.append(Speaker(f"p{number}", f"Personne {len(speakers) + 1}", color))
            speaker_id = speakers[-1].id
        cues = with_speaker(project.subtitles, {str(i) for i in cue_ids}, str(speaker_id))
        return self._commit_speakers(before, speakers, cues,
                                     history_label="Personne d’un sous-titre",
                                     message="Personne du sous-titre changée.")

    def rename_speaker(self, speaker_id: str, name: str) -> bool:
        from cuvio.core.models import Speaker

        before = self._snapshot()
        speakers = [Speaker(s.id, name if s.id == speaker_id else s.name, s.color)
                    for s in self.project.speakers]
        return self._commit_speakers(before, speakers, list(self.project.subtitles),
                                     history_label="Nom d’une personne",
                                     message=f"Personne renommée : {name}.")

    def set_speaker_color(self, speaker_id: str, color: str) -> bool:
        from cuvio.core.models import Speaker

        before = self._snapshot()
        speakers = [Speaker(s.id, s.name, color if s.id == speaker_id else s.color)
                    for s in self.project.speakers]
        return self._commit_speakers(before, speakers, list(self.project.subtitles),
                                     history_label="Couleur d’une personne",
                                     message="Couleur de la personne changée.")

    def merge_speakers(self, drop_id: str, keep_id: str) -> bool:
        """Deux voix reconnues sont la même personne."""

        from cuvio.services.speaker_assign import replaced_speaker

        if drop_id == keep_id:
            return False
        before = self._snapshot()
        speakers = [s for s in self.project.speakers if s.id != drop_id]
        cues = replaced_speaker(self.project.subtitles, drop_id, keep_id)
        keep = next((s.name for s in speakers if s.id == keep_id), "")
        return self._commit_speakers(before, speakers, cues,
                                     history_label="Fusion de deux personnes",
                                     message=f"Fusionné avec {keep}.")

    def set_speaker_colors_enabled(self, enabled: bool) -> bool:
        before = self._snapshot()
        self.project.subtitle_speaker_colors = bool(enabled)
        return self._commit_speakers(
            before, self.project.speakers, list(self.project.subtitles),
            history_label="Couleur par personne",
            message=("Sous-titres colorés par personne." if enabled
                     else "Sous-titres dans la couleur du style."))

    def forget_speakers(self) -> bool:
        from cuvio.services.speaker_assign import colorized, with_speaker

        before = self._snapshot()
        project = self.project
        project.subtitle_speaker_colors = False
        cues = colorized(project.subtitles, project.speakers, False)
        cues = with_speaker(cues, {cue.id for cue in cues}, "")
        for track in project.subtitle_languages:
            plain = colorized(track.cues, project.speakers, False)
            track.cues = with_speaker(plain, {cue.id for cue in plain}, "")
        return self._commit_speakers(before, [], cues, history_label="Oubli des personnes",
                                     message="Personnes retirées des sous-titres.")

    # -- V0.4.9.2 : remise en place après un changement de montage ---------

    def subtitles_outside_timeline(self) -> list[SubtitleCue]:
        end = max(0, int(self.project.timeline.duration_us))
        return [cue for cue in self.project.subtitles if cue.start_us >= end]

    def remove_subtitles_outside_timeline(self) -> int:
        """Delete the captions that start after the end of the edit."""

        outside = {cue.id for cue in self.subtitles_outside_timeline()}
        if not outside:
            return 0
        kept = [cue for cue in self.project.subtitles if cue.id not in outside]
        if self.set_subtitles(kept, history_label="Suppression des sous-titres hors timeline"):
            diagnostic_log("subtitles_outside_removed", count=len(outside))
            return len(outside)
        return 0

    def shift_subtitles(self, delta_us: int) -> bool:
        """Move every caption (and its word timings) by ``delta_us``.

        Captions pushed entirely before 0 are removed; one straddling 0 is
        cut at 0.  One undo step.
        """

        delta = int(delta_us)
        if delta == 0 or not self.project.subtitles:
            return False
        moved: list[SubtitleCue] = []
        for cue in self.project.subtitles:
            start, end = cue.start_us + delta, cue.end_us + delta
            if end <= 0:
                continue
            shifted = SubtitleCue(
                id=cue.id, start_us=start if start >= 0 else 0, end_us=end, text=cue.text,
                words=[
                    SubtitleWord(word.text, word.start_us + delta, word.end_us + delta,
                                 word.probability)
                    for word in cue.words
                    if word.end_us + delta > 0
                ],
                look=dict(cue.look),
                speaker=cue.speaker,
            )
            moved.append(shifted)
        changed = self.set_subtitles(
            moved, history_label=f"Décalage des sous-titres ({delta / 1_000_000:+.2f} s)"
        )
        if changed:
            diagnostic_log("subtitles_shifted", delta_us=delta, count=len(moved))
        return changed

    def update_subtitle_cue(
        self,
        cue_id: str,
        values: dict[str, Any],
        *,
        history_label: str = "Modification d’un sous-titre",
    ) -> bool:
        """Edit one cue without bypassing lock, history or word timing rules."""

        if self.project.subtitle_track.locked:
            self.errorOccurred.emit("La piste de sous-titres est verrouillée.")
            return False
        index = next(
            (i for i, cue in enumerate(self.project.subtitles) if cue.id == str(cue_id)),
            -1,
        )
        if index < 0:
            return False
        cue = self.project.subtitles[index]
        text = str(values.get("text", cue.text)).strip()
        start_us = max(0, int(values.get("start_us", cue.start_us)))
        end_us = int(values.get("end_us", cue.end_us))
        if not text:
            self.errorOccurred.emit("Le texte du sous-titre est vide.")
            return False
        if end_us <= start_us:
            self.errorOccurred.emit("La fin doit être postérieure au début.")
            return False
        updated = cue.edited(text=text, start_us=start_us, end_us=end_us)
        if updated.to_dict() == cue.to_dict():
            return False
        cues = [SubtitleCue.from_dict(item.to_dict()) for item in self.project.subtitles]
        cues[index] = updated
        return self.set_subtitles(cues, history_label=history_label)

    def delete_subtitle_cues(self, cue_ids) -> int:
        """Delete several captions as one undo step (V0.4.9.3)."""

        wanted = {str(cue_id) for cue_id in cue_ids}
        if self.project.subtitle_track.locked:
            self.errorOccurred.emit("La piste de sous-titres est verrouillée.")
            return 0
        cues = [
            SubtitleCue.from_dict(cue.to_dict())
            for cue in self.project.subtitles
            if cue.id not in wanted
        ]
        removed = len(self.project.subtitles) - len(cues)
        if not removed:
            return 0
        label = "Suppression d’un sous-titre" if removed == 1 else f"Suppression de {removed} sous-titres"
        return removed if self.set_subtitles(cues, history_label=label) else 0

    def delete_subtitle_cue(self, cue_id: str) -> bool:
        if self.project.subtitle_track.locked:
            self.errorOccurred.emit("La piste de sous-titres est verrouillée.")
            return False
        cues = [
            SubtitleCue.from_dict(cue.to_dict())
            for cue in self.project.subtitles
            if cue.id != str(cue_id)
        ]
        if len(cues) == len(self.project.subtitles):
            return False
        return self.set_subtitles(cues, history_label="Suppression d’un sous-titre")

    # ------------------------------------------------- V0.13.0 : langues
    def _subtitle_language_mutated(self, label: str, before: dict[str, Any]) -> None:
        self.project.touch()
        self._record_history(label, before)
        self._mark_dirty()
        self.projectChanged.emit(self.project)
        self.playback.refresh_timeline()
        diagnostic_log("subtitle_languages_changed", label=label,
                       active=self.project.subtitle_language,
                       others=[t.language for t in self.project.subtitle_languages])

    def switch_subtitle_language(self, code: str) -> bool:
        """Affiche (et incruste) la piste de sous-titres de la langue ``code``."""

        from cuvio.core.subtitle_languages import language_name, switch_language

        before = self._snapshot()
        if not switch_language(self.project, code):
            return False
        self._subtitle_language_mutated(
            f"Sous-titres : {language_name(code)}", before)
        self.statusMessage.emit(f"Sous-titres affichés : {language_name(code)}.")
        return True

    def set_subtitle_language_code(self, code: str) -> bool:
        """Indique la langue de la piste active (sous-titres importés…)."""

        code = str(code or "").strip().lower()
        if code == self.project.subtitle_language:
            return False
        from cuvio.core.subtitle_languages import find_track

        if find_track(self.project, code) is not None:
            self.errorOccurred.emit("Une autre piste de sous-titres a déjà cette langue.")
            return False
        before = self._snapshot()
        self.project.subtitle_language = code
        self._subtitle_language_mutated("Langue des sous-titres", before)
        return True

    def add_translated_subtitles(self, target: str, cues: list[SubtitleCue], source: str) -> bool:
        """Nouvelle piste traduite (même style que la piste d'origine), affichée."""

        from copy import deepcopy as _deepcopy

        from cuvio.core.subtitle_languages import language_name, store_language

        target = str(target).strip().lower()
        before = self._snapshot()
        if not self.project.subtitle_language:
            self.project.subtitle_language = str(source).strip().lower()
        track = _deepcopy(self.project.subtitle_track)
        track.locked = False
        store_language(self.project, target, list(cues), track,
                       translated_from=str(source).strip().lower(), activate=True)
        self._subtitle_language_mutated(
            f"Traduction des sous-titres ({language_name(target)})", before)
        self.statusMessage.emit(
            f"{len(cues)} sous-titre(s) traduits en {language_name(target).lower()}.")
        return True

    def remove_subtitle_language(self, code: str) -> bool:
        from cuvio.core.subtitle_languages import language_name, remove_language

        before = self._snapshot()
        if not remove_language(self.project, code):
            self.errorOccurred.emit(
                "Impossible de supprimer la seule piste de sous-titres "
                "(videz-la plutôt).")
            return False
        self._subtitle_language_mutated(
            f"Suppression des sous-titres ({language_name(code)})", before)
        return True

    def set_subtitle_track_settings(
        self,
        values: dict[str, Any],
        *,
        history_label: str = "Réglages de la piste de sous-titres",
    ) -> bool:
        """Change the shared subtitle style/visibility/lock as one undo step.

        ``values`` is a partial dict of ``SubtitleTrackSettings`` fields; a
        partial ``style`` dict is merged into the current style.
        """

        current = self.project.subtitle_track.to_dict()
        merged = {**current, **{k: v for k, v in dict(values).items() if k != "style"}}
        if isinstance(values.get("style"), dict):
            merged["style"] = {**current["style"], **values["style"]}
        updated = SubtitleTrackSettings.from_dict(merged)
        if updated.to_dict() == current:
            return False
        if self.project.subtitle_track.locked and updated.locked and set(values) - {"locked", "visible"}:
            self.errorOccurred.emit("La piste de sous-titres est verrouillée.")
            return False
        before = self._snapshot()
        self.project.subtitle_track = updated
        # Applying a style that recommends a caption length (Podcast: five
        # words) re-cuts captions that already own Whisper timings, in the
        # same undo step. Plain edits of the length setting are untouched.
        if (
            "style_id" in values
            and "max_words" in values
            and updated.max_words != int(current.get("max_words", 0) or 0)
            and any(cue.words for cue in self.project.subtitles)
        ):
            from cuvio.services.transcription_service import regroup_subtitle_cues

            duration_us = max(
                self.project.timeline.duration_us,
                max((cue.end_us for cue in self.project.subtitles), default=0),
            )
            self.project.subtitles = regroup_subtitle_cues(
                self.project.subtitles,
                duration_us=duration_us,
                max_words=updated.max_words,
                max_lines=updated.max_lines,
            )
        self.project.touch()
        self._record_history(history_label, before)
        self._mark_dirty()
        self.projectChanged.emit(self.project)
        self.playback.refresh_timeline()
        diagnostic_project_snapshot(self.project, history_label)
        return True

    def convert_subtitles_to_titles(self) -> int:
        """Turn every caption into a normal, editable title (V0.4.8.4).

        Same text, timing, look and position as the burned subtitle.  The
        subtitle track is then hidden (kept for SRT export).  One undo step.
        """

        from cuvio.engines.subtitle_render import subtitle_title_layer

        cues = [
            cue for cue in self.project.subtitles
            if cue.text.strip() and cue.end_us > cue.start_us
        ]
        if not cues:
            self.errorOccurred.emit("Aucun sous-titre à convertir.")
            return 0
        before = self._snapshot()
        created = 0
        try:
            for cue in cues:
                layer = subtitle_title_layer(self.project, cue)
                title = self.timeline_engine.insert_title(
                    text=layer.text,
                    timeline_start_us=cue.start_us,
                    duration_us=max(TimelineEngine.MIN_CLIP_DURATION_US, cue.end_us - cue.start_us),
                    style=layer.style,
                )
                title.position_x = layer.position_x
                title.position_y = layer.position_y
                title.clamp()
                created += 1
            self.timeline_engine.validate()
        except (TimelineError, TypeError, ValueError) as exc:
            self._restore_snapshot(before)
            self.errorOccurred.emit(f"Conversion en titres impossible : {exc}")
            return 0
        track = self.project.subtitle_track
        track.burn_in = False
        self._timeline_mutated(
            f"{created} sous-titre(s) convertis en titres.",
            history_label="Conversion des sous-titres en titres",
            before=before,
        )
        diagnostic_log("subtitles_converted_to_titles", count=created)
        return created

    def regroup_subtitles(self, max_words: int, max_lines: int) -> bool:
        """Store the words/lines per caption and re-cut the existing captions.

        Uses the word timings kept from the transcription (no new Whisper
        pass).  Settings + captions change as one undo step.
        """

        from cuvio.services.transcription_service import regroup_subtitle_cues

        if not any(cue.words for cue in self.project.subtitles):
            # Nothing to re-cut (V0.4.9.2): only remember the setting.
            return self.set_subtitle_track_settings(
                {"max_words": int(max_words), "max_lines": int(max_lines)}
            )
        if self.project.subtitle_track.locked:
            self.errorOccurred.emit("La piste de sous-titres est verrouillée.")
            return False
        track = SubtitleTrackSettings.from_dict(
            {
                **self.project.subtitle_track.to_dict(),
                "max_words": int(max_words),
                "max_lines": int(max_lines),
            }
        )
        duration_us = max(
            self.project.timeline.duration_us,
            max((cue.end_us for cue in self.project.subtitles), default=0),
        )
        cues = regroup_subtitle_cues(
            self.project.subtitles,
            duration_us=duration_us,
            max_words=track.max_words,
            max_lines=track.max_lines,
        )
        before = self._snapshot()
        if (
            track.to_dict() == self.project.subtitle_track.to_dict()
            and [cue.to_dict() for cue in cues] == before.get("subtitles")
        ):
            return False
        self.project.subtitle_track = track
        self.project.subtitles = cues
        self.project.touch()
        self._record_history("Découpage des sous-titres", before)
        self._mark_dirty()
        self.projectChanged.emit(self.project)
        self.playback.refresh_timeline()
        self.statusMessage.emit(
            f"{len(cues)} sous-titre(s) — "
            + (f"{track.max_words} mot(s) max" if track.max_words else "découpage automatique")
        )
        diagnostic_log(
            "subtitles_regrouped",
            max_words=track.max_words,
            max_lines=track.max_lines,
            cue_count=len(cues),
        )
        return True

    def undo(self) -> None:
        result = self.history.undo()
        if result is None:
            return
        label, snapshot = result
        self._restore_snapshot(snapshot)
        self.statusMessage.emit(f"Annulé : {label}.")
        diagnostic_log("undo", label=label)

    def redo(self) -> None:
        result = self.history.redo()
        if result is None:
            return
        label, snapshot = result
        self._restore_snapshot(snapshot)
        self.statusMessage.emit(f"Rétabli : {label}.")
        diagnostic_log("redo", label=label)

    def step_playhead(self, frame_count: int) -> None:
        duration = frame_duration_us(
            self.project.settings.fps_numerator,
            self.project.settings.fps_denominator,
        )
        self.playback.pause()
        self.playback.seek_timeline(
            self.playback.timeline_position_us + round(duration * int(frame_count))
        )

    def edit_points(self) -> list[int]:
        """Début de la séquence, fin de chaque clip et début de chaque clip, triés
        (les « points de montage » où Haut / Bas amènent la tête)."""

        timeline = self.project.timeline
        points = {0, int(timeline.duration_us)}
        for clip in timeline.clips:
            points.add(int(clip.timeline_start_us))
            points.add(int(clip.timeline_end_us))
        return sorted(points)

    def go_to_edit(self, direction: int) -> int | None:
        """Amène la tête au point de montage précédent (``-1``) ou suivant (``1``)."""

        frame = frame_duration_us(
            self.project.settings.fps_numerator, self.project.settings.fps_denominator)
        here = int(self.playback.timeline_position_us)
        tolerance = max(1, frame // 2)
        points = self.edit_points()
        if direction < 0:
            candidates = [p for p in points if p < here - tolerance]
            target = candidates[-1] if candidates else None
        else:
            candidates = [p for p in points if p > here + tolerance]
            target = candidates[0] if candidates else None
        if target is None:
            return None
        self.playback.pause()
        self.playback.seek_timeline(target)
        return target

    def go_to_sequence_edge(self, end: bool) -> int:
        target = int(self.project.timeline.duration_us) if end else 0
        self.playback.pause()
        self.playback.seek_timeline(target)
        return target

    def _clip_relative_frame_time(
        self,
        clip: TimelineClip,
        timeline_position_us: int | None = None,
    ) -> int:
        absolute = (
            self.playback.timeline_position_us
            if timeline_position_us is None
            else int(timeline_position_us)
        )
        frame_us = frame_duration_us(
            self.project.settings.fps_numerator,
            self.project.settings.fps_denominator,
        )
        relative = max(0, min(absolute - clip.timeline_start_us, clip.duration_us))
        snapped = round(round(relative / frame_us) * frame_us)
        return max(0, min(snapped, clip.duration_us))

    def _title_relative_frame_time(
        self,
        title,
        timeline_position_us: int | None = None,
    ) -> int:
        absolute = (
            self.playback.timeline_position_us
            if timeline_position_us is None
            else int(timeline_position_us)
        )
        frame_us = frame_duration_us(
            self.project.settings.fps_numerator,
            self.project.settings.fps_denominator,
        )
        relative = max(0, min(absolute - title.timeline_start_us, title.duration_us))
        snapped = round(round(relative / frame_us) * frame_us)
        return max(0, min(snapped, title.duration_us))

    def autosave_if_needed(self) -> None:
        if not self._dirty:
            return
        try:
            self.autosave_manager.save(self.project, self.project_path)
        except CuvioError as exc:
            self.statusMessage.emit(str(exc))
            diagnostic_log("autosave_failed", level="ERROR", message=str(exc))
            return
        self.statusMessage.emit("Sauvegarde automatique effectuée.")
        diagnostic_log(
            "autosave_complete",
            project_id=self.project.id,
            project_path=(str(self.project_path) if self.project_path else None),
        )

    def latest_recovery(self) -> RecoveryCandidate | None:
        return self.autosave_manager.latest_recovery()

    def recover(self, candidate: RecoveryCandidate) -> bool:
        try:
            recovered = self.autosave_manager.load(candidate)
            recovered_engine = TimelineEngine(
                recovered.timeline,
                transition_tolerance_us=self._transition_tolerance_us(recovered),
            )
            recovered_engine.validate()
            if any(
                clip.media_id not in recovered.media
                for clip in recovered.timeline.clips
            ):
                raise TimelineError(
                    "La sauvegarde automatique référence un média inconnu."
                )
        except CuvioError as exc:
            self.errorOccurred.emit(str(exc))
            return False
        self.project = recovered
        self.timeline_engine = recovered_engine
        self.project_path = candidate.original_project_path
        self._clipboard.clear()
        self.history.clear()
        self._attach_project()
        self._set_dirty(True)
        self._emit_full_project()
        self._emit_history()
        self.statusMessage.emit("Projet récupéré depuis la sauvegarde automatique.")
        return True

    def discard_autosave(self) -> None:
        self.autosave_manager.remove(self.project.id)

    def ignore_recovery(self, candidate: RecoveryCandidate) -> None:
        # V0.18.12 : rangée dans « Ignorées » 7 jours au lieu d'être effacée.
        self.autosave_manager.set_aside(candidate.project_id)

    def _clip(self, clip_id: str) -> TimelineClip | None:
        index = self.project.timeline.clip_index(clip_id)
        if index < 0:
            self.errorOccurred.emit("Le clip sélectionné n’existe plus.")
            return None
        return self.project.timeline.clips[index]

    def _title(self, title_id: str):
        index = self.project.timeline.title_clip_index(str(title_id))
        if index < 0:
            self.errorOccurred.emit("Le titre sélectionné n’existe plus.")
            return None
        return self.project.timeline.title_clips[index]

    def _timeline_mutated(
        self,
        message: str,
        history_label: str,
        before: dict[str, Any],
        seek_position: int | None = None,
    ) -> None:
        self._follow_edit_with_subtitles(before, history_label)
        if self._same_project_state(before, self._snapshot()):
            # V0.10.0.1 : action sans effet réel (case recochée, flèche en
            # bout de pile…) : ni étape d'annulation vide, ni reconstruction
            # de la timeline (qui détruisait le clip sous la souris).
            return
        self.project.touch()
        self._record_history(history_label, before)
        self._mark_dirty()
        self.timelineChanged.emit(self.project.timeline)
        self.projectChanged.emit(self.project)
        self.playback.refresh_timeline()
        if seek_position is not None:
            self.playback.seek_timeline(seek_position)
        self.statusMessage.emit(message)
        diagnostic_project_snapshot(self.project, history_label)

    def _follow_edit_with_subtitles(self, before: dict[str, Any], label: str) -> None:
        """Captions follow their clips (V0.4.9.10), in the same undo step."""

        project = self.project
        # V0.13.0 : les pistes des autres langues suivent le montage aussi.
        self._follow_edit_with_other_languages(before, label)
        if not project.subtitles or project.subtitle_track.locked:
            return
        try:
            from cuvio.core.models import TimelineClip
            from cuvio.services.subtitle_link import relink_subtitles
            from cuvio.services.transcription_service import _caption_text, _join_tokens

            old_clips = [
                TimelineClip.from_dict(item)
                for item in (before.get("timeline") or {}).get("clips") or []
            ]
            if [c.to_dict() for c in old_clips] == [c.to_dict() for c in project.timeline.clips]:
                return
            max_lines = project.subtitle_track.max_lines
            cues, report = relink_subtitles(
                old_clips, project.timeline.clips, project.subtitles, project.media,
                join_words=lambda words: _caption_text(_join_tokens(words), max_lines),
            )
        except Exception as exc:  # noqa: BLE001 - an edit must never fail here
            diagnostic_log("subtitle_follow_failed", level="WARNING",
                           error_type=type(exc).__name__, error=str(exc), action=label)
            return
        if not any(report.values()):
            return
        was_synced = bool(project.subtitle_timeline_signature) and (
            project.subtitle_timeline_signature
            == timeline_audio_signature(Project.from_dict(before))
        )
        project.subtitles = normalized_subtitles(cues)
        if was_synced:
            # Still the transcription of this edit: no « montage changed » warning.
            project.subtitle_timeline_signature = timeline_audio_signature(project)
        diagnostic_log("subtitles_followed_edit", action=label, **report)

    def _follow_edit_with_other_languages(self, before: dict[str, Any], label: str) -> None:
        project = self.project
        tracks = [t for t in project.subtitle_languages if t.cues and not t.track.locked]
        if not tracks:
            return
        try:
            from cuvio.core.models import TimelineClip
            from cuvio.services.subtitle_link import relink_subtitles
            from cuvio.services.transcription_service import _caption_text, _join_tokens

            old_clips = [
                TimelineClip.from_dict(item)
                for item in (before.get("timeline") or {}).get("clips") or []
            ]
            if [c.to_dict() for c in old_clips] == [c.to_dict() for c in project.timeline.clips]:
                return
            for track in tracks:
                max_lines = track.track.max_lines
                cues, report = relink_subtitles(
                    old_clips, project.timeline.clips, track.cues, project.media,
                    join_words=lambda words, n=max_lines: _caption_text(_join_tokens(words), n),
                )
                if any(report.values()):
                    track.cues = normalized_subtitles(cues)
        except Exception as exc:  # noqa: BLE001 - an edit must never fail here
            diagnostic_log("subtitle_languages_follow_failed", level="WARNING",
                           error_type=type(exc).__name__, error=str(exc), action=label)

    def _audio_mutated(
        self, message: str, history_label: str, before: dict[str, Any]
    ) -> None:
        self.project.touch()
        self._record_history(history_label, before)
        self._mark_dirty()
        self.timelineChanged.emit(self.project.timeline)
        self.projectChanged.emit(self.project)
        self.playback.refresh_audio_settings()
        self.statusMessage.emit(message)
        diagnostic_project_snapshot(self.project, history_label)

    def set_stabilization(
        self, clip_id: str, mode: str, key: str = "", zoom: float = 1.0
    ) -> bool:
        """V0.7.0: turn stabilisation on (douce/forte) or off ("") for a clip."""

        clip = self._clip(clip_id)
        if clip is None:
            return False
        mode = mode if mode in ("douce", "forte", "maximale") else ""
        if mode and not (key or clip.stabilize_key):
            return False
        before = self._snapshot()
        clip.stabilize_mode = mode
        if mode:
            clip.stabilize_key = key or clip.stabilize_key
            clip.stabilize_zoom = max(1.0, min(2.0, float(zoom)))
        if before == self._snapshot():
            return False
        names = {"douce": "douce", "forte": "forte", "maximale": "maximale"}
        if mode:
            message = (
                f"Stabilisation {names[mode]} appliquée (zoom {clip.stabilize_zoom * 100:.0f} %)."
            )
            label = "Stabilisation"
        else:
            message = "Stabilisation retirée."
            label = "Retirer la stabilisation"
        diagnostic_log("stabilization_changed", clip_id=clip.id, mode=mode,
                       zoom=clip.stabilize_zoom, key=clip.stabilize_key)
        self._timeline_mutated(message, label, before)
        return True

    def set_face_blur(
        self, clip_id: str, tracks, key: str = "", style: str = "flou"
    ) -> bool:
        """V0.8.0: blur the chosen face tracks of a clip (empty = no blur)."""

        clip = self._clip(clip_id)
        if clip is None:
            return False
        chosen = tuple(sorted({int(item) for item in tracks if int(item) > 0}))
        if chosen and not (key or clip.face_blur_key):
            return False
        before = self._snapshot()
        clip.face_blur_tracks = chosen
        if chosen:
            clip.face_blur_key = key or clip.face_blur_key
            clip.face_blur_style = style if style in ("flou", "flou_fort") else "flou"
        if before == self._snapshot():
            return False
        if chosen:
            message = "Flou de visage appliqué."
            label = "Flou de visage"
        else:
            message = "Flou de visage retiré."
            label = "Retirer le flou de visage"
        diagnostic_log("face_blur_changed", clip_id=clip.id, tracks=list(chosen),
                       style=clip.face_blur_style, key=clip.face_blur_key)
        self._timeline_mutated(message, label, before)
        return True

    # ------------------------------------------------------- V0.12.0 détourage
    SUBJECT_VALUES = ("subject_mode", "subject_blur", "subject_color", "subject_softness")

    def set_subject_cutout(self, clip_id: str, values: dict, key: str = "") -> bool:
        """Détourage d'un clip : mode du fond ("" = retiré) et réglages (un Ctrl+Z).

        ``key`` : masques fraîchement calculés pour ce clip (sinon ceux du clip).
        """

        clip = self._clip(clip_id)
        if clip is None:
            return False
        mode = values.get("subject_mode", clip.subject_mode)
        if mode and not (key or clip.subject_key):
            return False
        before = self._snapshot()
        if key:
            clip.subject_key = str(key)
        for name in self.SUBJECT_VALUES:
            if name in values:
                setattr(clip, name, values[name])
        clip.clamp_layer()
        if before == self._snapshot():
            return False
        if not clip.subject_mode:
            message, label = "Détourage retiré.", "Retirer le détourage"
        elif "subject_mode" in values or key:
            names = {"flou": "fond flou", "couleur": "fond de couleur",
                     "transparent": "fond transparent", "original": "fond d'origine"}
            message, label = f"Détourage appliqué ({names[clip.subject_mode]}).", "Détourage"
        else:
            message, label = "Détourage réglé.", "Réglage du détourage"
        diagnostic_log("subject_cutout_changed", clip_id=clip.id, mode=clip.subject_mode,
                       blur=clip.subject_blur, softness=clip.subject_softness,
                       colour=clip.subject_color, key=clip.subject_key)
        self._timeline_mutated(message, label, before)
        return True

    # ------------------------------------------------------- V0.8.3 suivi de sujet
    def follow_target(self, kind: str, item_id: str):
        """(élément, début µs, durée µs) d'un titre ou d'un clip ; None s'il n'existe plus."""

        if kind == "title":
            index = self.project.timeline.title_clip_index(str(item_id))
            if index < 0:
                return None
            item = self.project.timeline.title_clips[index]
            return item, item.timeline_start_us, item.duration_us
        index = self.project.timeline.clip_index(str(item_id))
        if index < 0:
            return None
        item = self.project.timeline.clips[index]
        return item, item.timeline_start_us, item.duration_us

    def apply_subject_follow(self, kind: str, item_id: str, points) -> bool:
        """Remplace la position d'un titre ou d'un clip par ``points``
        (temps relatif, x, y) : keyframes linéaires, un seul Ctrl+Z."""

        found = self.follow_target(kind, item_id)
        if found is None or not points:
            self.errorOccurred.emit("L’élément choisi n’existe plus.")
            return False
        before = self._snapshot()
        try:
            for name in ("position_x", "position_y"):
                if kind == "title":
                    self.timeline_engine.clear_title_property_keyframes(item_id, name)
                else:
                    self.timeline_engine.clear_property_keyframes(item_id, name)
            for time_us, x, y in points:
                for name, value in (("position_x", x), ("position_y", y)):
                    if kind == "title":
                        self.timeline_engine.set_title_property_keyframe(
                            item_id, name, int(time_us), float(value), "linear")
                    else:
                        self.timeline_engine.set_property_keyframe(
                            item_id, name, int(time_us), float(value), "linear")
        except (TimelineError, TypeError, ValueError) as exc:
            self.errorOccurred.emit(str(exc))
            self._restore_snapshot(before)
            return False
        if before == self._snapshot():
            return False
        diagnostic_log("subject_follow_applied", kind=kind, item_id=str(item_id),
                       keyframes=len(points))
        self._timeline_mutated(
            f"L’élément suit le sujet ({len(points)} points).",
            "Suivi de sujet", before,
        )
        return True

    def apply_subject_framing(self, clip_id: str, scale_percent: float, points) -> bool:
        """V0.8.3.1 : le clip zoome (échelle fixe) et sa position suit le
        sujet (keyframes linéaires). Remplace son animation d'échelle et de
        position ; un seul Ctrl+Z."""

        clip = self._clip(clip_id)
        if clip is None or not points:
            self.errorOccurred.emit("Le clip du sujet n’existe plus.")
            return False
        before = self._snapshot()
        try:
            for name in ("position_x", "position_y", "scale_percent"):
                self.timeline_engine.clear_property_keyframes(clip_id, name)
            if clip.transform_keyframes:
                self.timeline_engine.clear_transform_keyframes(clip_id)
            clip.auto_reframe = False
            first = points[0]
            self.timeline_engine.set_clip_transform(
                clip_id, position_x=float(first[1]), position_y=float(first[2]),
                scale_percent=float(scale_percent),
            )
            if len(points) > 1:
                for time_us, x, y in points:
                    for name, value in (("position_x", x), ("position_y", y)):
                        self.timeline_engine.set_property_keyframe(
                            clip_id, name, int(time_us), float(value), "linear")
        except (TimelineError, TypeError, ValueError) as exc:
            self.errorOccurred.emit(str(exc))
            self._restore_snapshot(before)
            return False
        if before == self._snapshot():
            return False
        diagnostic_log("subject_framing_applied", clip_id=str(clip_id),
                       scale_percent=round(float(scale_percent), 1), keyframes=len(points))
        self._timeline_mutated(
            "La vidéo est cadrée sur le sujet. Ctrl+Z pour annuler.",
            "Cadrage sur le sujet", before,
        )
        return True

    def set_work_area(
        self, start_us: int | None = None, end_us: int | None = None, *, clear: bool = False
    ) -> bool:
        """Set one bound (or clear) the work area. Setting a start after the
        end (or an end before the start) drops the other bound."""

        timeline = self.project.timeline
        before = self._snapshot()
        if clear:
            timeline.work_start_us = timeline.work_end_us = None
            label = "Retirer l’espace de travail"
        else:
            if start_us is not None:
                timeline.work_start_us = max(0, int(start_us))
                if timeline.work_end_us is not None and timeline.work_end_us <= timeline.work_start_us:
                    timeline.work_end_us = None
                label = "Début de l’espace de travail"
            if end_us is not None:
                timeline.work_end_us = max(0, int(end_us))
                if timeline.work_start_us is not None and timeline.work_start_us >= timeline.work_end_us:
                    timeline.work_start_us = None
                label = "Fin de l’espace de travail"
        if before == self._snapshot():
            return False
        self.project.touch()
        self._record_history(label, before)
        self._mark_dirty()
        self.timelineChanged.emit(self.project.timeline)
        self.projectChanged.emit(self.project)
        area = timeline.work_area
        self.statusMessage.emit(
            "Espace de travail retiré." if area is None else
            f"Espace de travail : {area[0] / 1e6:.2f} s → {area[1] / 1e6:.2f} s"
        )
        return True

    def _snapshot(self) -> dict[str, Any]:
        # V0.9.3 : copie dédiée aux données JSON, 3 à 4 fois plus rapide que
        # deepcopy sur un long montage (deux photos par modification).
        return _copy_json(self.project.to_dict())

    # V0.9.2 : réglages continus (curseurs, champs glissés) fondus en une
    # seule étape d'annulation par geste. Les actions ponctuelles (coupe,
    # suppression…) ne sont jamais fusionnées.
    CONTINUOUS_HISTORY_LABELS = frozenset({
        "Modification du titre",
        "Réglages de la piste de sous-titres",
        "Correction couleur",
        "Transformation vidéo",
        "Volume du clip",
        "Fondus du clip",
        "Recadrage",
        "Réglage d’effet",
    })

    @staticmethod
    def _same_project_state(before: dict[str, Any], after: dict[str, Any]) -> bool:
        """Vrai si rien n'a changé, la date de modification mise à part."""

        if before == after:
            return True
        try:
            if before.keys() != after.keys():
                return False
            for key in before:
                if key == "project":
                    a = dict(before[key] or {})
                    b = dict(after[key] or {})
                    a.pop("modified_at", None)
                    b.pop("modified_at", None)
                    if a != b:
                        return False
                elif before[key] != after[key]:
                    return False
            return True
        except (AttributeError, TypeError):
            return False

    def _record_history(self, label: str, before: dict[str, Any]) -> None:
        merge_key = label if label in self.CONTINUOUS_HISTORY_LABELS else None
        holding = False
        if merge_key is not None:
            try:
                from PySide6.QtCore import Qt as _Qt
                from PySide6.QtGui import QGuiApplication

                holding = bool(QGuiApplication.mouseButtons() & _Qt.MouseButton.LeftButton)
            except Exception:  # noqa: BLE001 - pas d'interface (tests)
                holding = False
        after = self._snapshot()
        if self._same_project_state(before, after):
            return
        self.history.record(label, before, after, merge_key=merge_key, holding=holding)
        self._emit_history()

    def _restore_snapshot(self, data: dict[str, Any]) -> None:
        position = self.playback.timeline_position_us
        self.project = Project.from_dict(data)
        self._attach_project()
        self._set_dirty(True)
        self._emit_full_project()
        self.playback.seek_timeline(min(position, self.project.timeline.duration_us))
        self._emit_history()

    def _attach_project(self) -> None:
        # V0.10.8 : vidéos de téléphone tournées (projets plus anciens).
        try:
            from cuvio.services.media_rotation import ensure_media_rotation

            fixed = ensure_media_rotation(self.project)
            if fixed:
                diagnostic_log("media_rotation_fixed", media=fixed)
        except Exception as exc:  # noqa: BLE001 - jamais bloquant
            diagnostic_log("media_rotation_check_failed", level="WARNING", error=str(exc))
        try:
            self.timeline_engine.set_timeline(
                self.project.timeline,
                transition_tolerance_us=self._transition_tolerance_us(self.project),
            )
        except TimelineError as exc:
            # V0.23.2 : séquence abîmée (plans qui se chevauchent, souvent après un
            # import) : on la répare au lieu de refuser de l'ouvrir à chaque clic.
            from cuvio.core.timeline_repair import repair_overlaps

            settings = self.project.settings
            frame = frame_duration_us(settings.fps_numerator, settings.fps_denominator)
            fixes = repair_overlaps(self.project.timeline, frame_us=frame)
            if not fixes:
                raise
            self.timeline_engine.set_timeline(
                self.project.timeline,
                transition_tolerance_us=self._transition_tolerance_us(self.project),
            )
            diagnostic_log("timeline_repaired", level="WARNING", error=str(exc)[:300],
                           fixes=len(fixes))
            self.statusMessage.emit(
                f"Séquence réparée : {len(fixes)} plan(s) qui se chevauchaient ont été "
                "ajustés.")
        self.playback.set_project(self.project)
        diagnostic_project_snapshot(self.project, "project_attached")

    def _emit_full_project(self) -> None:
        # Comme lors d'une édition, le rafraîchissement global clôt le lot.
        self.timelineChanged.emit(self.project.timeline)
        self.projectChanged.emit(self.project)
        self.mediaChanged.emit(self.project.media)

    def _emit_history(self) -> None:
        self.historyChanged.emit(
            self.history.can_undo,
            self.history.can_redo,
            self.history.undo_label,
            self.history.redo_label,
        )

    def _mark_dirty(self) -> None:
        self.project.touch()
        self._set_dirty(True)

    def _set_dirty(self, value: bool) -> None:
        value = bool(value)
        if self._dirty == value:
            return
        self._dirty = value
        self.dirtyChanged.emit(value)

    def _snap_project_frame(self, value_us: int) -> int:
        return snap_to_frame(
            int(value_us),
            self.project.settings.fps_numerator,
            self.project.settings.fps_denominator,
        )

    def _track_label(self, track: int) -> str:
        return self.project.timeline.track_label(track, long=True)


def _reversed_values(keys: list) -> list:
    """Mêmes instants, valeurs dans l'ordre inverse (zoom → dézoom)."""

    from cuvio.core.keyframes import PropertyKeyframe

    values = [k.value for k in keys][::-1]
    return [PropertyKeyframe(k.time_us, v, k.interpolation) for k, v in zip(keys, values)]


def _motion_blur_keys(zoom_keys: list, frame_us: int) -> list:
    """V0.10.4 : intensité du flou de mouvement pendant les zooms RAPIDES.

    Un saut (mode « hold ») ou une variation d'au moins 4 % en moins de
    0,35 s allume le flou le temps du mouvement (et deux images après).
    """

    from cuvio.core.keyframes import PropertyKeyframe, parse_interpolation

    windows: list[tuple[int, int]] = []
    for left, right in zip(zoom_keys, zoom_keys[1:]):
        change = abs(right.value - left.value)
        duration = right.time_us - left.time_us
        base, _strength = parse_interpolation(left.interpolation)
        if change < 0.04:
            continue
        if base == "hold":
            windows.append((right.time_us, right.time_us))
        elif duration <= 350_000:
            windows.append((left.time_us, right.time_us))
    keys: list = []
    for begin, finish in windows:
        on = begin
        off = finish + 2 * frame_us
        if keys and keys[-1].time_us >= on - frame_us:
            keys[-2] = PropertyKeyframe(max(keys[-2].time_us, finish), 100.0, "linear")
            keys[-1] = PropertyKeyframe(max(keys[-1].time_us, off), 0.0, "linear")
            continue
        keys.extend([
            PropertyKeyframe(on - frame_us, 0.0, "linear"),
            PropertyKeyframe(on, 100.0, "linear"),
            PropertyKeyframe(max(on, finish), 100.0, "linear"),
            PropertyKeyframe(off, 0.0, "linear"),
        ])
    return keys
