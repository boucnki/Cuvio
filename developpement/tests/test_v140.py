"""V1.4.0 : sous-titres d'une voix sur un fond sonore (musique, bruit)."""
from __future__ import annotations

import shutil
import subprocess
import time
import wave
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from cuvio.core.models import Project, TimelineClip
from cuvio.core.models.media import MediaAsset
from cuvio.services import audio_kind as ak

S = 1_000_000
RATE = 16_000
ROOT = Path(__file__).resolve().parents[2]
FFMPEG = shutil.which("ffmpeg") or ""
VOICE = ROOT / "exemples" / "voix-a-nettoyer.wav"
needs_voice = pytest.mark.skipif(not (FFMPEG and VOICE.is_file()), reason="ffmpeg ou voix absents")


def test_version():
    import cuvio
    assert cuvio.__version__.startswith(("1.4", "1.5", "1.6", "1.7", "1.8", "1.9", "1.10", "1.11", "1.12", "1.13"))


def _voice() -> np.ndarray:
    raw = subprocess.run([FFMPEG, "-v", "error", "-i", str(VOICE), "-ac", "1", "-ar", str(RATE),
                          "-f", "f32le", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.float32).copy()


def _music(size: int) -> np.ndarray:
    t = np.arange(size) / RATE
    out = np.zeros(size)
    for f in (196, 247, 294, 392, 523):
        out += np.sin(2 * np.pi * f * t) * (0.5 + 0.5 * np.sin(2 * np.pi * 0.5 * t + f))
    for beat in np.arange(0, t[-1], 0.5):
        idx = (t >= beat) & (t < beat + 0.1)
        out[idx] += 2 * np.sin(2 * np.pi * 70 * (t[idx] - beat)) * np.exp(-25 * (t[idx] - beat))
    return out.astype(np.float32)


def _scene(snr_db: float):
    """Voix (3 s de silence, voix, 3 s, voix, 3 s) sous une musique à ``snr_db``."""

    voice = _voice()
    gap = np.zeros(RATE * 3, np.float32)
    clean = np.concatenate([gap, voice, gap, voice, gap])
    music = _music(clean.size)
    level = float(np.sqrt(np.mean(voice ** 2)))
    music *= level * 10 ** (-snr_db / 20) / float(np.sqrt(np.mean(music ** 2)))
    mix = clean + music
    mix = (mix / np.max(np.abs(mix)) * 0.8).astype(np.float32)
    frames = clean[: clean.size // 160 * 160].reshape(-1, 160)
    truth = np.sqrt(np.mean(frames ** 2, axis=1)) > level * 0.25
    return mix, truth


def _coverage(regions, truth):
    mask = np.zeros(truth.size, bool)
    for a, b in regions:
        mask[int(a * 100):int(b * 100)] = True
    return float((mask & truth).sum() / truth.sum()), float((mask & ~truth).sum() / (~truth).sum())


@needs_voice
def test_voice_under_music_is_found_where_whispers_own_filter_loses_it():
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    from cuvio.services.transcription_service import VAD_PARAMETERS

    mix, truth = _scene(0.0)                    # musique aussi forte que la voix
    silero = [(c["start"] / RATE, c["end"] / RATE)
              for c in get_speech_timestamps(mix, VadOptions(**VAD_PARAMETERS))]
    smap = ak.speech_map(mix)
    regions = ak.speech_regions(smap, mix.size / RATE, extra=silero)
    found, false = _coverage(regions, truth)
    alone, _ = _coverage(silero, truth)
    assert alone < 0.7                          # ce que Cuvio écoutait avant (44 %)
    assert found >= 0.9 and false <= 0.2        # maintenant : presque toute la voix
    assert smap.background_share >= 0.5


@needs_voice
def test_even_a_louder_music_keeps_most_of_the_voice():
    mix, truth = _scene(-6.0)
    regions = ak.speech_regions(ak.speech_map(mix), mix.size / RATE)
    found, false = _coverage(regions, truth)
    assert found >= 0.6 and false <= 0.15


def test_long_passages_are_cut_for_whisper_batches_at_a_quiet_moment():
    speech = np.full(200, 0.8, np.float32)
    speech[110] = 0.0                            # respiration vers 52,8 s
    smap = ak.SpeechMap(speech, np.zeros(200, np.float32), np.ones(200, bool))
    parts = ak.split_for_batches([(0.0, 90.0)], smap)
    assert all(b - a <= ak.MAX_CHUNK_S + 1e-6 for a, b in parts)
    assert parts[0][0] == 0.0 and parts[-1][1] == 90.0
    assert all(abs(x[1] - y[0]) < 1e-9 for x, y in zip(parts, parts[1:]))


def test_speech_map_is_fast():
    noise = np.random.default_rng(0).normal(0, 0.05, RATE * 300).astype(np.float32)
    started = time.monotonic()
    ak.speech_map(noise)
    assert time.monotonic() - started < 10                     # 5 min de son


# -- branchement dans la transcription ----------------------------------------------------

class _Model:
    def __init__(self):
        self.calls = []

    def transcribe(self, audio, **options):
        self.calls.append(options)
        return iter([]), SimpleNamespace(language="fr", language_probability=0.99)


def test_regions_become_whisper_clip_timestamps():
    from cuvio.services.transcription_service import TranscriptionService

    service = TranscriptionService()
    model = _Model()
    regions = [(1.0, 5.0), (10.0, 70.0)]
    smap = ak.SpeechMap(np.ones(200, np.float32), np.zeros(200, np.float32), np.ones(200, bool))
    options = {"language": "fr", "vad_filter": False, "_regions": regions, "_speech_map": smap}
    service._decode(model, np.zeros(RATE * 80, np.float32), options, False, "cpu")
    # V1.7.0 : passages de 20 s au plus à la suite.
    stamps = model.calls[0]["clip_timestamps"]
    assert stamps[:2] == [1.0, 5.0] and stamps[2] == 10.0 and stamps[-1] == 70.0
    assert all(b - a <= 20.0 + 1e-6 for a, b in zip(stamps[::2], stamps[1::2]))
    assert "_regions" not in model.calls[0] and "_speech_map" not in model.calls[0]


@needs_voice
def test_speech_plan_uses_both_detectors_with_the_real_engine():
    from cuvio.services.transcription_service import TranscriptionService, _speech_sample

    mix, _truth = _scene(0.0)
    service = TranscriptionService()
    plan = service._speech_plan(mix)
    assert plan is not None
    regions, smap = plan
    assert regions and smap.background_share > 0.3
    sample = _speech_sample(mix, plan)
    assert sample.size <= mix.size and sample.size >= RATE * 10
    service.lyrics_mode = True
    assert service._speech_plan(mix) is None                     # paroles : chemin à part


def test_a_phrase_over_nothing_is_dropped_only_if_whisper_doubts_too():
    from cuvio.services.transcription_service import _unsupported

    speech = np.zeros(100, np.float32)
    speech[40:60] = 0.7
    plan = ([(19.0, 29.0)], ak.SpeechMap(speech, np.zeros(100, np.float32), np.ones(100, bool)))
    seg = lambda a, b, ns: SimpleNamespace(start=a, end=b, no_speech_prob=ns)
    assert _unsupported(seg(2.0, 4.0, 0.6), plan)                # rien ne parle, Whisper doute
    assert not _unsupported(seg(2.0, 4.0, 0.1), plan)            # Whisper est sûr : gardé
    assert not _unsupported(seg(20.0, 24.0, 0.6), plan)          # on parle là
    assert not _unsupported(seg(2.0, 4.0, 0.9), None)


# -- musique de fond posée à côté d'une voix ------------------------------------------------

def _wav(path: Path, samples: np.ndarray) -> Path:
    pcm = (np.clip(samples, -1, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(RATE)
        writer.writeframes(pcm.tobytes())
    return path


def _media(mid, path, seconds, video=False):
    return MediaAsset(id=mid, filename=Path(path).name, fps_numerator=30, fps_denominator=1,
                      source_path=str(path), duration_us=int(seconds * S),
                      width=640 if video else 0, height=360 if video else 0,
                      has_video=video, has_audio=True)


def _run(controller, project, language="fr"):
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    done = []
    controller.completed.connect(done.append)
    controller.failed.connect(lambda m: done.append(("failed", m)))
    controller.start(project, language=language)
    end = time.monotonic() + 60
    while not done and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.02)
    return done


@needs_voice
def test_background_music_next_to_a_voice_is_left_out_of_the_listening(tmp_path):
    from cuvio.controllers.transcription_controller import TranscriptionController
    from cuvio.core.models import SubtitleCue

    voice = _wav(tmp_path / "voix off.wav", _voice())
    music = _wav(tmp_path / "Artiste - Musique de fond.wav", _music(RATE * 30) * 0.2)
    project = Project()
    project.media["v"] = _media("v", voice, 8)
    project.media["m"] = _media("m", music, 30)
    project.timeline.clips += [
        TimelineClip(id="voix", media_id="v", timeline_start_us=0, source_in_us=0,
                     source_out_us=8 * S, track=2),
        TimelineClip(id="musique", media_id="m", timeline_start_us=0, source_in_us=0,
                     source_out_us=30 * S, track=3),
    ]
    controller = _keep(TranscriptionController())
    seen = {}

    def fake(project_, *, language=None, progress_callback=None, cancel_event=None):
        seen["muted"] = {c.id: c.muted for c in project_.timeline.clips}
        seen["lyrics"] = controller._service.lyrics_mode
        return [SubtitleCue(1 * S, 2 * S, "bonjour")]

    controller._service.transcribe_project = fake
    done = _run(controller, project)
    assert done and not isinstance(done[0], tuple), done
    assert seen["muted"] == {"voix": False, "musique": True}
    assert seen["lyrics"] is False and controller.auto_lyrics is False
    assert not project.timeline.clips[1].muted                   # le montage ne change pas


@needs_voice
def test_music_under_a_video_is_left_out_too(tmp_path):
    from cuvio.controllers.transcription_controller import TranscriptionController
    from cuvio.core.models import SubtitleCue

    video = tmp_path / "rush.mp4"
    subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "color=s=64x64:d=8",
                    "-i", str(VOICE), "-shortest", "-c:a", "aac", str(video)], check=True)
    music = _wav(tmp_path / "fond.wav", _music(RATE * 20) * 0.3)
    project = Project()
    project.media["v"] = _media("v", video, 8, video=True)
    project.media["m"] = _media("m", music, 20)
    project.timeline.clips += [
        TimelineClip(id="rush", media_id="v", timeline_start_us=0, source_in_us=0,
                     source_out_us=8 * S, track=0),
        TimelineClip(id="musique", media_id="m", timeline_start_us=0, source_in_us=0,
                     source_out_us=20 * S, track=2),
    ]
    controller = _keep(TranscriptionController())
    seen = {}

    def fake(project_, *, language=None, progress_callback=None, cancel_event=None):
        seen["muted"] = {c.id: c.muted for c in project_.timeline.clips}
        return [SubtitleCue(1 * S, 2 * S, "bonjour")]

    controller._service.transcribe_project = fake
    done = _run(controller, project)
    assert done and seen["muted"] == {"rush": False, "musique": True}


def test_project_dependencies_match_the_installer():
    """Les montées de version ne doivent jamais toucher aux versions des bibliothèques
    (faster-whisper 1.2.1 était devenu 1.3.0 dans pyproject.toml)."""

    import re

    required = dict(re.findall(r"^([A-Za-z0-9_.-]+)==([^\s]+)$",
                               (ROOT / "requirements.txt").read_text(encoding="utf-8"), re.M))
    project = dict(re.findall(r'"([A-Za-z0-9_.-]+)==([^"]+)"',
                              (ROOT / "pyproject.toml").read_text(encoding="utf-8")))
    for name, version in project.items():
        assert required.get(name) == version, name


_ALIVE: list = []


def _keep(controller):
    """Le contrôleur et son fil restent vivants jusqu'à la fin des essais (un fil Qt
    détruit pendant qu'un signal l'attend fait planter les essais suivants)."""

    _ALIVE.append(controller)
    return controller


def teardown_module(_module):
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    for controller in _ALIVE:
        worker = getattr(controller, "_worker", None)
        if worker is not None:
            worker.wait(10_000)
    if app is not None:
        for _ in range(20):
            app.processEvents()
