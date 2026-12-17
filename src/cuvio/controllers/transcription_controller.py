from __future__ import annotations

import threading
import time

from PySide6.QtCore import QObject, QThread, Signal

from cuvio.core.models import Project
from cuvio.services.diagnostic_service import diagnostic_log
from cuvio.services.transcription_service import (
    DEFAULT_TRANSCRIPTION_PROFILE,
    TranscriptionError,
    TranscriptionService,
)


class TranscriptionWorker(QThread):
    progressChanged = Signal(int, str)
    transcriptionCompleted = Signal(object)
    transcriptionFailed = Signal(str)
    transcriptionCancelled = Signal()

    def __init__(
        self,
        project: Project,
        language: str | None,
        service: TranscriptionService,
        parent: QObject | None = None,
        postprocess=None,
        prelude=None,
        music_switch: dict | None = None,
    ) -> None:
        super().__init__(parent)
        self._postprocess = postprocess
        self._prelude = prelude
        self._music_switch = music_switch
        self._project = Project.from_dict(project.to_dict(include_sequences=False))
        self._language = language
        self._service = service
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()
        self._service.cancel()

    def _maybe_switch_to_lyrics(self) -> None:
        """V1.3.0 / V1.4.0 : chaque son sans image (mp3, wav…) est écouté une fois.
        - Tout le son audible est de la musique -> « Paroles de la musique ».
        - Une musique accompagne une voix (vidéo, voix off) -> la musique est
          retirée de ce que Whisper écoute : la voix est transcrite sans son fond."""

        plan = self._music_switch
        if plan is None or self._cancel_event.is_set():
            return
        self.progressChanged.emit(1, "J’écoute les sons du montage (voix ou musique ?)…")
        try:
            kinds = plan["check"]()
        except Exception as exc:  # noqa: BLE001 - doute : transcription habituelle
            diagnostic_log("transcription_audio_kind_failed", level="WARNING", error=repr(exc)[:200])
            return
        music_ids = {clip_id for clip_id, kind in kinds.items() if kind.is_music}
        diagnostic_log("transcription_audio_kind",
                       clips={clip_id: kind.as_dict() for clip_id, kind in kinds.items()},
                       music_clips=len(music_ids), other_sources=plan["other_sources"])
        if not music_ids:
            return
        speech_left = plan["other_sources"] or len(music_ids) < len(kinds)
        if speech_left:
            # Seulement la musique sans voix parlée : une voix off posée sur une
            # musique dans le même fichier reste écoutée.
            pure = {clip_id for clip_id in music_ids if kinds[clip_id].speech < 0.25}
            if not pure:
                return
            for clip in self._project.timeline.clips:
                if clip.id in pure:
                    clip.muted = True
            self.progressChanged.emit(
                2, "Musique de fond mise de côté : seule la voix est écoutée.")
            return
        if plan.get("project") is None:
            return
        self._project = Project.from_dict(plan["project"].to_dict(include_sequences=False))
        self._prelude, self._postprocess = plan["prelude"], plan["postprocess"]
        self._language = None
        self._service.lyrics_mode = True
        notify = plan.get("notify")
        if notify is not None:
            notify()
        self.progressChanged.emit(2, "Musique détectée : je cherche les paroles de la chanson…")

    def run(self) -> None:
        started = time.monotonic()
        try:
            self._maybe_switch_to_lyrics()
            if self._prelude is not None:
                # V0.16.2 : paroles cherchées en ligne ; l'écoute qui suit sert
                # à les caler sur ce qui est vraiment chanté.
                self.progressChanged.emit(3, "Recherche des paroles en ligne…")
                ready = self._prelude()
                guessed = getattr(self._prelude, "language", None)
                if not self._language and guessed:
                    self._language = guessed
                if ready is not None and not self._cancel_event.is_set():
                    self.progressChanged.emit(100, f"{len(ready)} ligne(s) de paroles.")
                    self.transcriptionCompleted.emit(ready)
                    return
            cues = self._service.transcribe_project(
                self._project,
                language=self._language,
                progress_callback=lambda percent, message: self.progressChanged.emit(
                    percent, message
                ),
                cancel_event=self._cancel_event,
            )
            if self._postprocess is not None and not self._cancel_event.is_set():
                self.progressChanged.emit(99, "Mise sur les temps de la musique…")
                cues = self._postprocess(cues)
        except TranscriptionError as exc:
            rescue = getattr(self._prelude, "fallback", None)
            if rescue is not None and not self._cancel_event.is_set():
                try:
                    ready = rescue()
                except Exception:  # noqa: BLE001
                    ready = None
                if ready:
                    diagnostic_log("lyrics_listen_failed", level="WARNING", error=str(exc)[-300:])
                    self.transcriptionCompleted.emit(ready)
                    return
            if self._cancel_event.is_set() or "annul" in str(exc).lower():
                diagnostic_log(
                    "transcription_worker_cancelled",
                    elapsed_ms=round((time.monotonic() - started) * 1_000),
                )
                self.transcriptionCancelled.emit()
            else:
                self.transcriptionFailed.emit(str(exc))
        except Exception as exc:
            diagnostic_log(
                "transcription_worker_unexpected_error",
                level="ERROR",
                error=repr(exc),
            )
            self.transcriptionFailed.emit(
                f"Erreur inattendue pendant la transcription : {exc}"
            )
        else:
            if self._cancel_event.is_set():
                self.transcriptionCancelled.emit()
            else:
                self.transcriptionCompleted.emit(cues)


class TranscriptionController(QObject):
    started = Signal()
    progress = Signal(int, str)
    completed = Signal(object)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._service = TranscriptionService()
        self._service.set_profile(DEFAULT_TRANSCRIPTION_PROFILE)
        self._worker: TranscriptionWorker | None = None
        self._preload_thread: threading.Thread | None = None

    def preload(self, profile: str = DEFAULT_TRANSCRIPTION_PROFILE) -> None:
        """Load the Whisper model in the background (no-op if not downloaded)."""

        if self.is_running:
            return
        if self._preload_thread is not None and self._preload_thread.is_alive():
            return
        self._service.set_profile(profile)
        service = self._service

        def load() -> None:
            started = time.monotonic()
            if service.preload():
                diagnostic_log(
                    "transcription_model_preloaded",
                    model=service.model_size,
                    elapsed_ms=round((time.monotonic() - started) * 1_000),
                )

        self._preload_thread = threading.Thread(
            target=load, name="whisper-preload", daemon=True
        )
        self._preload_thread.start()

    @property
    def last_language(self) -> str:
        """V0.13.0 : langue de la dernière transcription (choisie ou détectée)."""

        return str(getattr(self._service, "last_language", "") or "")

    @property
    def is_running(self) -> bool:
        return self._worker is not None and self._worker.isRunning()

    def start(
        self,
        project: Project,
        language: str | None = "fr",
        profile: str = DEFAULT_TRANSCRIPTION_PROFILE,
        keep_fillers: bool = False,
        vocabulary: str = "",
        lyrics: bool = False,
        music_clip_id: str | None = None,
        song: tuple[str, str] | None = None,
    ) -> None:
        if self.is_running:
            self.failed.emit("Une transcription est déjà en cours.")
            return
        self._service.set_profile(profile)
        self._service.keep_fillers = bool(keep_fillers)
        self._service.vocabulary = str(vocabulary or "")
        self._service.lyrics_mode = bool(lyrics)
        postprocess = None
        prelude = None
        self.lyrics_source = ""
        if lyrics:
            from cuvio.services.lyrics import lyrics_project

            source = project
            project = lyrics_project(source, music_clip_id)
            if project is None:
                self.failed.emit("Aucune musique dans cette séquence.")
                return
            prelude, postprocess = self._lyrics_plan(source, music_clip_id, song)
        self.auto_lyrics = False
        music_switch = None if lyrics else self._music_switch_plan(project)
        audible = [
            clip
            for clip in project.timeline.clips
            if project.media.get(clip.media_id)
            and project.media[clip.media_id].has_audio
            and project.timeline.is_audio_enabled(clip.track)
            and not clip.muted
        ]
        if not audible:
            self.failed.emit("Le montage ne contient aucune piste audio audible.")
            return
        worker = TranscriptionWorker(
            project, language, self._service, self, postprocess=postprocess,
            prelude=prelude, music_switch=music_switch)
        worker.progressChanged.connect(self.progress)
        worker.transcriptionCompleted.connect(self.completed)
        worker.transcriptionFailed.connect(self.failed)
        worker.transcriptionCancelled.connect(self.cancelled)
        worker.finished.connect(self._worker_finished)
        self._worker = worker
        diagnostic_log(
            "transcription_requested",
            project_id=project.id,
            duration_us=project.timeline.duration_us,
            audible_clip_count=len(audible),
            language=language or "auto",
            profile=profile,
            model=self._service.model_size,
        )
        self.started.emit()
        worker.start()

    auto_lyrics = False
    auto_music_detection = True

    def _music_switch_plan(self, project: Project) -> dict | None:
        if not self.auto_music_detection:
            return None
        try:
            from cuvio.infrastructure.ffmpeg_tools import FFmpegTools
            from cuvio.services.audio_kind import clip_kind
            from cuvio.services.fast_audio_mix import audible_clips
            from cuvio.services.lyrics import lyrics_project, music_clip_for_lyrics
            from cuvio.services.lyrics_online import guess_song

            clips = audible_clips(project)
            sound_only = [c for c in clips if not project.media[c.media_id].has_video]
            if not sound_only:
                return None
            other_sources = len(sound_only) < len(clips)
            switched = prelude = postprocess = None
            if not other_sources:
                music = music_clip_for_lyrics(project)
                if music is not None:
                    switched = lyrics_project(project)
                    prelude, postprocess = self._lyrics_plan(
                        project, None, guess_song(project.media[music.media_id].filename))
            ffmpeg = FFmpegTools.locate().ffmpeg
            # Un média écouté une fois (son plus long passage), même coupé en morceaux.
            longest: dict[str, object] = {}
            for clip in sound_only:
                best = longest.get(clip.media_id)
                if best is None or clip.source_duration_us > best.source_duration_us:
                    longest[clip.media_id] = clip
            jobs = {media_id: (project.media[media_id].source_path, int(clip.source_in_us),
                               int(clip.source_duration_us))
                    for media_id, clip in longest.items()}
            members = {clip.id: clip.media_id for clip in sound_only}
        except Exception as exc:  # noqa: BLE001 - jamais bloquant
            diagnostic_log("transcription_music_plan_failed", level="WARNING", error=repr(exc)[:200])
            return None

        def check() -> dict:
            per_media = {media_id: clip_kind(ffmpeg, *job) for media_id, job in jobs.items()}
            return {clip_id: per_media[media_id] for clip_id, media_id in members.items()}

        def notify() -> None:
            self.auto_lyrics = True

        return {"project": switched, "prelude": prelude, "postprocess": postprocess,
                "check": check, "notify": notify, "other_sources": other_sources}

    def _lyrics_plan(self, source: Project, music_clip_id: str | None,
                     song: tuple[str, str] | None):
        """(avant, après) pour les paroles : ``avant()`` cherche les paroles en
        ligne et rend les sous-titres si elles sont datées et que la durée
        correspond ; sinon Whisper tourne et ``après(entendu)`` choisit : fiche
        recalée sur ce qui a été entendu, paroles sans dates posées sur les mots
        entendus, ou simplement ce que Whisper a écrit. Tout finit sur les temps."""

        from cuvio.core.timecode import frame_duration_us
        from cuvio.services import lyrics_online as online
        from cuvio.services.lyrics import align_to_beats, music_clip_for_lyrics

        clip = music_clip_for_lyrics(source, music_clip_id)
        media = source.media.get(clip.media_id) if clip is not None else None
        grid = [int(t) for t in source.timeline.beat_grid_us]
        frame = max(1, round(float(frame_duration_us(
            source.settings.fps_numerator, source.settings.fps_denominator))))
        if clip is None or media is None:
            return None, None
        from cuvio.services.lyrics import music_group

        path, media_us = media.source_path, int(media.duration_us)
        group = music_group(source, clip)
        first = group[0]
        clip_start = int(first.timeline_start_us)
        clip_end = int(max(c.timeline_end_us for c in group))
        source_in, speed = int(first.source_in_us), max(25.0, float(first.speed_percent))
        state: dict = {"record": None, "beats": None}

        def file_to_timeline(value_us: int) -> int:
            return round(clip_start + (int(value_us) - source_in) * 100.0 / speed)

        def inside(value_us: int) -> int | None:
            # Une ligne commencée avant le début de la musique dans le montage
            # s'affiche dès ce début (avant : sautée, les paroles démarraient tard).
            return None if value_us >= clip_end else max(int(value_us), clip_start)

        def beats() -> list[int]:
            if state["beats"] is None:
                found = list(grid)
                if not found:
                    try:
                        from cuvio.services.music_edit import analyze_music

                        analysis = analyze_music(path, media_us / 1e6)
                        found = [file_to_timeline(round(b * 1e6)) for b in analysis.beats
                                 if b * 1e6 >= source_in]
                    except Exception as exc:  # noqa: BLE001 - paroles sans mise sur les temps
                        diagnostic_log("lyrics_beats_failed", level="WARNING",
                                       error=str(exc)[:200])
                state["beats"] = found
            return state["beats"]

        def finish(cues, origin: str, *, heard_timing: bool = False, **details):
            grid = beats()
            if heard_timing:
                # V0.16.3 : paroles calées sur l'écoute : elles restent où elles
                # sont chantées (seulement posées sur une image). Les avancer vers
                # un temps faisait voir une ligne avant qu'elle soit chantée.
                aligned = align_to_beats(cues, [], frame_us=frame)
            else:
                aligned = align_to_beats(cues, grid, frame_us=frame)
            self.lyrics_source = origin
            diagnostic_log("lyrics_aligned", cues=len(aligned), beats=len(beats()),
                           from_grid=bool(grid), source=origin, **details)
            return aligned

        def synced_cues(offset_us: int):
            lines = [(file_to_timeline(start) + offset_us, text)
                     for start, text in online.parse_lrc(state["record"].synced)]
            return online.cues_from_lines(lines, to_timeline=inside, end_us=clip_end)

        def before():
            """Paroles en ligne (si possible) ; l'écoute suit toujours (V0.16.2 :
            les dates d'une fiche ne collent pas forcément à cette version)."""

            if not song or not str(song[1]).strip():
                return None
            try:
                record = online.find_lyrics(str(song[0]), str(song[1]), media_us / 1e6)
            except Exception as exc:  # noqa: BLE001 - pas de réseau : l'écoute seule
                diagnostic_log("lyrics_online_failed", level="WARNING", error=str(exc)[:300])
                return None
            state["record"] = record
            if record is not None:
                # La langue des paroles guide l'écoute (chanson française prise
                # pour du norvégien chez Clément).
                before.language = online.lyrics_language(record.synced or record.plain)
            diagnostic_log(
                "lyrics_online", found=record is not None,
                language=getattr(before, "language", None),
                synced=bool(record and record.has_synced),
                record_duration_s=record.duration_s if record else None,
                media_duration_s=round(media_us / 1e6, 1))
            return None

        def fallback():
            """L'écoute a échoué : les dates de la fiche, telles quelles."""

            record = state["record"]
            if record is None or not record.has_synced:
                return None
            cues = synced_cues(0)
            return finish(cues, "en ligne (dates de la fiche, sans écoute)") if cues else None

        def after(heard):
            record = state["record"]
            if record is not None and record.has_synced:
                lines = [(file_to_timeline(start), text)
                         for start, text in online.parse_lrc(record.synced)]
                cues, summary = online.align_synced(lines, heard, end_us=clip_end, clamp=inside)
                if cues:
                    return finish(cues, "en ligne, calées à l’écoute", heard_timing=True,
                                  heard_cues=len(heard), **summary)
            if record is not None and record.plain.strip():
                cues = online.align_plain(record.plain, heard, end_us=clip_end)
                cues = [c for c in cues if inside(c.start_us) is not None]
                if len(cues) >= max(3, len(heard) // 2):
                    return finish(cues, "en ligne (posées sur l’écoute)", heard_timing=True)
            return finish(heard, "écoute (Whisper)")

        before.fallback = fallback  # type: ignore[attr-defined]
        return before, after

    def cancel(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.cancel()

    def shutdown(self, timeout_ms: int = 5_000) -> None:
        worker = self._worker
        if worker is None:
            return
        if worker.isRunning():
            worker.cancel()
            worker.wait(max(100, int(timeout_ms)))
        self._worker = None

    def _worker_finished(self) -> None:
        worker = self.sender()
        if worker is self._worker:
            self._worker = None
        if isinstance(worker, QThread):
            worker.deleteLater()


__all__ = ["TranscriptionController", "TranscriptionWorker"]
