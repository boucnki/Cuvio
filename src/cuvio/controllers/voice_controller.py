"""Son de la voix, en arrière-plan (V0.13.5).

Trois analyses, chacune suivie d'un « Appliquer » sur le fil principal (un
seul Ctrl+Z) :

* ``analyze`` : ronflement électrique dans les voix → réglage proposé ;
* ``speech`` : passages parlés, pour baisser la musique sous la voix ;
* ``loudness`` : volume perçu de chaque clip, pour l'égaliser.
"""

from __future__ import annotations

import threading
import time

from PySide6.QtCore import QObject, QThread, Signal

from cuvio.core.models import Project
from cuvio.services.diagnostic_service import diagnostic_log


class VoiceWorker(QThread):
    progressChanged = Signal(int, str)
    done = Signal(str, object)          # tâche, résultat
    workFailed = Signal(str)

    def __init__(self, project: Project, task: str, clip_ids, tools=None, parent=None,
                 settings: dict | None = None) -> None:
        super().__init__(parent)
        self._settings = dict(settings or {})
        self._project = Project.from_dict(project.to_dict(include_sequences=False))
        self._task = task
        self._clip_ids = list(clip_ids or [])
        self._tools = tools
        self.cancel_event = threading.Event()

    def cancel(self) -> None:
        self.cancel_event.set()

    def _targets(self, voices: bool | None):
        from cuvio.services.voice_audio import is_background_clip, is_voice_clip

        wanted = set(self._clip_ids)
        clips = []
        for clip in self._project.timeline.clips:
            media = self._project.media.get(clip.media_id)
            if media is None or not media.has_audio or (wanted and clip.id not in wanted):
                continue
            if voices is True and not is_voice_clip(self._project, clip):
                continue
            if voices is False and not is_background_clip(self._project, clip):
                continue
            clips.append(clip)
        return clips

    def run(self) -> None:
        from cuvio.services import voice_audio as va

        started = time.monotonic()
        try:
            if self._task == "analyze":
                result = self._analyze()
            elif self._task == "speech":
                if self._project.subtitles:
                    ranges = va.speech_ranges_from_subtitles(self._project)
                    source = "sous-titres"
                else:
                    ranges = va.speech_ranges_from_audio(
                        self._project, tools=self._tools,
                        progress=lambda p, m: self.progressChanged.emit(p, m),
                        cancel_event=self.cancel_event)
                    source = "voix"
                result = {"ranges": ranges, "source": source}
            elif self._task == "loudness":
                result = self._loudness()
            else:
                raise va.VoiceAudioError(f"Tâche inconnue : {self._task}")
        except va.VoiceAudioError as exc:
            self.workFailed.emit(str(exc))
            return
        except Exception as exc:  # noqa: BLE001 - filet du fil de travail
            diagnostic_log("voice_audio_error", level="ERROR", task=self._task,
                           error=repr(exc)[-1500:])
            self.workFailed.emit(f"Analyse impossible : {exc}")
            return
        diagnostic_log("voice_audio_done", task=self._task,
                       elapsed_s=round(time.monotonic() - started, 1),
                       summary=_summary(self._task, result))
        self.done.emit(self._task, result)

    def _analyze(self) -> dict:
        from cuvio.services import voice_audio as va

        clips = self._targets(None if self._clip_ids else True)
        if not clips:
            raise va.VoiceAudioError("Aucun clip avec une voix à analyser.")
        hums = {}
        for index, clip in enumerate(clips):
            if self.cancel_event.is_set():
                raise va.VoiceAudioError("Analyse annulée.")
            self.progressChanged.emit(round(90 * index / len(clips)),
                                      f"Écoute de la voix… {index + 1}/{len(clips)}")
            samples = va.decode_clip(self._project, clip, max_seconds=60, tools=self._tools)
            hums[clip.id] = va.detect_hum(samples)
        found = [hum.frequency for hum in hums.values() if hum.frequency]
        frequency = max(set(found), key=found.count) if found else None
        # V0.13.6 : avant / après avec les réglages choisis, sur le premier
        # clip (1 min) : bruit de fond, voix et écart entre les deux.
        from cuvio.core.audio_enhancement import normalized_voice_settings

        settings = normalized_voice_settings(self._settings)
        if frequency:
            settings.update(hum=True, hum_hz=frequency)
        self.progressChanged.emit(92, "Comparaison avant / après…")
        effect = va.voice_effect(self._project, clips[0], settings, tools=self._tools)
        return {"clip_ids": [clip.id for clip in clips], "hum_hz": frequency, "effect": effect,
                "hum_clips": sum(1 for hum in hums.values() if hum.frequency),
                "strength_db": max((hum.strength_db for hum in hums.values()), default=0.0)}

    def _loudness(self) -> dict:
        from cuvio.services import voice_audio as va

        clips = self._targets(None)
        if not clips:
            raise va.VoiceAudioError("Aucun clip avec du son.")
        values = {}
        for index, clip in enumerate(clips):
            if self.cancel_event.is_set():
                raise va.VoiceAudioError("Mesure annulée.")
            self.progressChanged.emit(round(95 * index / len(clips)),
                                      f"Mesure du volume… {index + 1}/{len(clips)}")
            lufs = va.measure_loudness(self._project, clip, tools=self._tools)
            if lufs is None or not (clip.voice_enhancement_enabled and clip.voice_settings):
                values[clip.id] = lufs
                continue
            # V0.13.6 : voix propre : le gain va dans la chaîne (avant le
            # compresseur), deux essais pour tomber sur la cible malgré lui.
            from copy import deepcopy

            target = va.loudness_target(self._project, clip)
            trial = deepcopy(clip)
            gain = float(clip.voice_settings.get("gain_db", 0.0))
            result = lufs
            for _attempt in range(3):
                need = target - result
                if abs(need) < 0.5:
                    break
                gain = max(-20.0, min(24.0, gain + need))
                trial.voice_settings = dict(clip.voice_settings, gain_db=round(gain, 1))
                measured = va.measure_loudness(self._project, trial, tools=self._tools)
                if measured is None:
                    break
                result = measured
            values[clip.id] = {"lufs": lufs, "voice_gain_db": round(gain, 1),
                               "after_lufs": result}
        return values


def _summary(task: str, result) -> object:
    if task == "speech":
        ranges = result.get("ranges", [])
        return {"ranges": len(ranges), "source": result.get("source"),
                "seconds": round(sum(e - s for s, e in ranges) / 1e6, 1)}
    if task == "loudness":
        return {key: (value if not isinstance(value, float) else round(value, 1))
                for key, value in list(result.items())[:40]}
    return result


class VoiceController(QObject):
    started = Signal(str)
    progress = Signal(int, str)
    done = Signal(str, object)
    failed = Signal(str)
    finished = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._worker: VoiceWorker | None = None

    @property
    def is_running(self) -> bool:
        return self._worker is not None and self._worker.isRunning()

    def start(self, project: Project, task: str, clip_ids=None, tools=None,
              settings: dict | None = None) -> bool:
        if self.is_running:
            self.failed.emit("Une analyse du son est déjà en cours.")
            return False
        worker = VoiceWorker(project, task, clip_ids, tools, self, settings=settings)
        worker.progressChanged.connect(self.progress)
        worker.done.connect(self.done)
        worker.workFailed.connect(self.failed)
        worker.finished.connect(self._done)
        self._worker = worker
        diagnostic_log("voice_audio_requested", task=task, clips=len(list(clip_ids or [])))
        self.started.emit(task)
        worker.start()
        return True

    def cancel(self) -> None:
        if self._worker is not None:
            self._worker.cancel()

    def wait(self, timeout_ms: int = 30_000) -> None:
        if self._worker is not None:
            self._worker.wait(timeout_ms)

    def _done(self) -> None:
        worker, self._worker = self._worker, None
        if worker is not None:
            worker.deleteLater()
        self.finished.emit()


__all__ = ["VoiceController", "VoiceWorker"]
