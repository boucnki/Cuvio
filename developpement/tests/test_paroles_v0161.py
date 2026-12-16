"""V0.16.1 : paroles de la musique en sous-titres, dans le rythme."""
import tempfile
import wave
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from cuvio.core.models import Project, SubtitleCue, TimelineClip
from cuvio.core.models.subtitle import SubtitleWord
from cuvio.services import lyrics as ly
from cuvio.services import transcription_service as ts

S = 1_000_000
_KEEP: list = []
BEATS = [i * 500_000 for i in range(80)]          # 120 BPM


def _cue(start, end, text="la la la"):
    words = text.split()
    step = (end - start) // len(words)
    return SubtitleCue(start, end, text, words=[
        SubtitleWord(w, start + i * step, start + (i + 1) * step) for i, w in enumerate(words)])


def test_phrases_land_on_beats_without_overlap():
    cues = [_cue(1_080_000, 2_420_000, "je marche seul"), _cue(2_530_000, 3_900_000, "dans la nuit"),
            _cue(6_130_000, 7_000_000, "encore")]
    out = ly.align_to_beats(cues, BEATS, frame_us=40_000)
    for cue, beat in zip(out, (1_000_000, 2_500_000, 6_000_000)):
        assert 0 <= beat - cue.start_us < 40_000          # l'image du temps, ou juste avant
        assert cue.end_us - cue.start_us >= ly.MIN_CUE_US
    assert all(a.end_us <= b.start_us for a, b in zip(out, out[1:]))
    assert out[0].end_us <= out[1].start_us
    first = out[0]
    assert first.words[0].start_us == first.start_us          # les mots suivent la phrase
    assert [w.text for w in first.words] == ["je", "marche", "seul"]


def test_far_from_a_beat_keeps_its_place_and_no_beats_is_a_noop():
    cue = _cue(1_240_000, 1_900_000)                          # à 0,5 temps d'un temps
    assert ly.align_to_beats([cue], BEATS, tolerance=0.2)[0].start_us == 1_240_000
    assert ly.align_to_beats([cue], [])[0].start_us == 1_240_000
    assert ly.align_to_beats([], BEATS) == []


def _project_with_music():
    from cuvio.core.models.media import MediaAsset

    project = Project()
    project.media["v"] = MediaAsset(id="v", filename="v.mp4", fps_numerator=30, fps_denominator=1,
                                    source_path="/x/v.mp4", duration_us=20 * S, width=1920,
                                    height=1080, has_video=True, has_audio=True)
    project.media["m"] = MediaAsset(id="m", filename="m.wav", fps_numerator=30, fps_denominator=1,
                                    source_path="/x/m.wav", duration_us=60 * S, width=0, height=0,
                                    has_video=False, has_audio=True)
    project.timeline.clips += [
        TimelineClip(id="c", media_id="v", timeline_start_us=0, source_in_us=0,
                     source_out_us=10 * S, track=0),
        TimelineClip(id="mus", media_id="m", timeline_start_us=0, source_in_us=0,
                     source_out_us=10 * S, track=2, volume_db=-12.0, audio_fade_in_us=500_000)]
    project.subtitles = [SubtitleCue(S, 2 * S, "parole du rush")]
    return project


def test_lyrics_project_keeps_only_the_music():
    project = _project_with_music()
    copy = ly.lyrics_project(project)
    assert [c.id for c in copy.timeline.clips] == ["mus"]
    assert copy.subtitles == [] and copy.timeline.title_clips == []
    assert copy.timeline.clips[0].volume_db == 0.0 and copy.timeline.clips[0].audio_fade_in_us == 0
    assert copy.subtitle_track.max_lines == 1
    assert [c.id for c in project.timeline.clips] == ["c", "mus"]      # l'original ne bouge pas
    assert ly.music_clip_for_lyrics(project).id == "mus"
    assert ly.lyrics_project(Project()) is None


def _write_wav(path, samples, rate=16_000):
    pcm = (np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes()
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate); w.writeframes(pcm)


def test_lyrics_mode_turns_the_silence_filter_off_and_aligns():
    received = {}

    class Info:
        language = "en"; language_probability = 0.9; duration = 4.0

    def segment(text, start, end):
        words = [SimpleNamespace(word=w, start=start + i * 0.4, end=start + i * 0.4 + 0.35,
                                 probability=0.9) for i, w in enumerate(text.split())]
        return SimpleNamespace(text=text, start=start, end=end, words=words,
                               no_speech_prob=0.1, avg_logprob=-0.3)

    class Model:
        def transcribe(self, audio, **options):
            received.update(options)
            return iter([segment("hello darkness my old friend", 1.07, 3.0)]), Info()

    class Export:
        def render_audio_mix(self, _project, path, **_kwargs):
            _write_wav(Path(path), np.zeros(64_000))

        def cancel(self):
            pass

    service = ts.TranscriptionService(model_directory=Path(tempfile.mkdtemp()),
                                      export_engine=Export(),
                                      model_factory=lambda *a, **k: Model())
    service.lyrics_mode = True
    project = ly.lyrics_project(_project_with_music())
    cues = service.transcribe_project(project, language=None)
    assert received["vad_filter"] is False and "vad_parameters" not in received
    assert received["no_speech_threshold"] >= 0.9
    aligned = ly.align_to_beats(cues, BEATS)
    assert aligned and 0 <= 1_000_000 - aligned[0].start_us < 40_000
    assert aligned[0].text.lower().startswith("hello")
    service.lyrics_mode = False
    received.clear()
    service.transcribe_project(project, language=None)
    assert received["vad_filter"] is True


def test_controller_runs_lyrics_end_to_end():
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtWidgets import QApplication

    from cuvio.controllers.transcription_controller import TranscriptionController

    QApplication.instance() or QApplication([])

    class Info:
        language = "en"; language_probability = 0.9; duration = 4.0

    class Model:
        def transcribe(self, audio, **options):
            words = [SimpleNamespace(word=w, start=1.07 + i * 0.4, end=1.4 + i * 0.4,
                                     probability=0.9) for i, w in enumerate(["la", "nuit"])]
            seg = SimpleNamespace(text="la nuit", start=1.07, end=2.0, words=words,
                                  no_speech_prob=0.1, avg_logprob=-0.3)
            return iter([seg]), Info()

    class Export:
        def render_audio_mix(self, project, path, **_kwargs):
            assert [c.id for c in project.timeline.clips] == ["mus"]
            _write_wav(Path(path), np.zeros(64_000))

        def cancel(self):
            pass

    controller = TranscriptionController()
    controller._service = ts.TranscriptionService(
        model_directory=Path(tempfile.mkdtemp()), export_engine=Export(),
        model_factory=lambda *a, **k: Model())
    project = _project_with_music()
    project.timeline.beat_grid_us = list(BEATS)
    got, failed = [], []
    loop = QEventLoop()
    controller.completed.connect(lambda cues: (got.extend(cues), loop.quit()))
    controller.failed.connect(lambda message: (failed.append(message), loop.quit()))
    guard = QTimer()
    guard.setSingleShot(True)
    guard.timeout.connect(loop.quit)
    guard.start(20_000)
    controller.start(project, language=None, lyrics=True)
    loop.exec()
    guard.stop()
    assert not failed, failed
    assert len(got) == 1 and got[0].text == "la nuit"
    assert 0 <= 1_000_000 - got[0].start_us < 40_000
    assert controller._service.lyrics_mode is True
    if controller._worker is not None:                        # fin du fil (signal déjà reçu)
        controller._worker.wait(5000)
        QApplication.processEvents()
    controller.start(project, language="fr")                  # parole normale : mode coupé
    controller.cancel(); controller.shutdown()
    assert controller._service.lyrics_mode is False
    QApplication.processEvents()
    _KEEP.append(controller)
