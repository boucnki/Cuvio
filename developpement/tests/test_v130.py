"""V1.3.0 : sous-titres sur une musique, préparation du son rapide, tous les PC
(chemins avec apostrophes/accents/espaces, PC sans carte NVIDIA)."""
from __future__ import annotations

import os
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

S = 1_000_000
ROOT = Path(__file__).resolve().parents[2]
FFMPEG = shutil.which("ffmpeg") or ""
needs_ffmpeg = pytest.mark.skipif(not FFMPEG, reason="ffmpeg absent")


def test_version():
    import cuvio
    assert cuvio.__version__.startswith(("1.3", "1.4", "1.5", "1.6", "1.7", "1.8", "1.9", "1.10", "1.11", "1.12", "1.13"))


# -- fichiers de test --------------------------------------------------------------------

def _wav(path: Path, samples: np.ndarray, rate: int = 16_000) -> Path:
    pcm = (np.clip(samples, -1, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())
    return path


def _tone(seconds: float, freq: float = 440.0, amp: float = 0.3, rate: int = 16_000):
    t = np.arange(int(seconds * rate)) / rate
    return (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def _music(seconds: float = 12.0, rate: int = 16_000):
    t = np.arange(int(seconds * rate)) / rate
    out = np.zeros_like(t)
    for f in (220, 277, 330, 440):
        out += 0.1 * np.sin(2 * np.pi * f * t) * (0.6 + 0.4 * np.sin(2 * np.pi * 2 * t))
    for beat in np.arange(0, seconds, 0.5):
        idx = (t >= beat) & (t < beat + 0.12)
        out[idx] += 0.5 * np.sin(2 * np.pi * 60 * (t[idx] - beat)) * np.exp(-30 * (t[idx] - beat))
    return out.astype(np.float32)


def _media(mid: str, path: Path, seconds: float, *, video: bool = False) -> MediaAsset:
    return MediaAsset(id=mid, filename=path.name, fps_numerator=30, fps_denominator=1,
                      source_path=str(path), duration_us=int(seconds * S),
                      width=640 if video else 0, height=360 if video else 0,
                      has_video=video, has_audio=True)


# -- 1. son du montage sans rendu complet ------------------------------------------------

@needs_ffmpeg
def test_fast_mix_places_clips_with_volume_and_skips_muted_tracks(tmp_path):
    from cuvio.services.fast_audio_mix import fast_mix

    a = _wav(tmp_path / "a.wav", _tone(2.0, 440))
    b = _wav(tmp_path / "b.wav", _tone(1.0, 880))
    project = Project()
    project.media["a"] = _media("a", a, 2.0)
    project.media["b"] = _media("b", b, 1.0)
    project.timeline.clips += [
        TimelineClip(id="ca", media_id="a", timeline_start_us=1 * S, source_in_us=0,
                     source_out_us=2 * S, track=2),
        TimelineClip(id="cb", media_id="b", timeline_start_us=5 * S, source_in_us=0,
                     source_out_us=1 * S, track=2, volume_db=-6.0),
    ]
    mix = fast_mix(project, FFMPEG, normalize=False)
    assert mix is not None and abs(mix.size - 6 * 16_000) <= 2
    rms = lambda a_, b_: float(np.sqrt(np.mean(mix[int(a_ * 16000):int(b_ * 16000)] ** 2)))
    assert rms(0.1, 0.9) < 1e-3                      # silence avant le 1er clip
    assert 0.18 < rms(1.2, 2.8) < 0.24               # 0,3 crête -> 0,21 efficace
    assert rms(3.2, 4.8) < 1e-3
    assert 0.09 < rms(5.1, 5.9) < 0.12               # -6 dB
    project.timeline.track_state(2).muted = True
    assert fast_mix(project, FFMPEG) is None          # rien d'audible


@needs_ffmpeg
def test_fast_mix_follows_volume_keyframes_speed_and_fades(tmp_path):
    from cuvio.core.models.clip import PropertyKeyframe
    from cuvio.services.fast_audio_mix import fast_mix

    a = _wav(tmp_path / "a.wav", _tone(4.0, 300))
    project = Project()
    project.media["a"] = _media("a", a, 4.0)
    clip = TimelineClip(id="ca", media_id="a", timeline_start_us=0, source_in_us=0,
                        source_out_us=4 * S, track=2, speed_percent=200.0,
                        audio_fade_in_us=500_000)
    clip.property_keyframes["volume_db"] = [PropertyKeyframe(0, 0.0), PropertyKeyframe(1 * S, 0.0),
                                            PropertyKeyframe(1 * S + 10_000, -60.0),
                                            PropertyKeyframe(2 * S, -60.0)]
    project.timeline.clips.append(clip)
    mix = fast_mix(project, FFMPEG, normalize=False)
    assert mix is not None and abs(mix.size - 2 * 16_000) <= 2      # 4 s à 200 % = 2 s
    rms = lambda a_, b_: float(np.sqrt(np.mean(mix[int(a_ * 16000):int(b_ * 16000)] ** 2)))
    assert rms(0.0, 0.1) < rms(0.6, 0.9)                             # fondu d'entrée
    assert rms(1.2, 1.9) < 1e-3                                      # baissé à -60 dB


@needs_ffmpeg
def test_upper_video_sound_replaces_the_lower_one(tmp_path):
    from cuvio.services.fast_audio_mix import fast_mix

    low = tmp_path / "low.mp4"
    high = tmp_path / "high.mp4"
    for path, freq in ((low, 300), (high, 900)):
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "color=s=64x64:d=4",
                        "-f", "lavfi", "-i", f"sine=f={freq}:d=4", "-shortest", "-c:a", "aac",
                        str(path)], check=True)
    project = Project()
    project.media["l"] = _media("l", low, 4.0, video=True)
    project.media["h"] = _media("h", high, 4.0, video=True)
    project.timeline.clips += [
        TimelineClip(id="cl", media_id="l", timeline_start_us=0, source_in_us=0,
                     source_out_us=4 * S, track=0),
        TimelineClip(id="ch", media_id="h", timeline_start_us=2 * S, source_in_us=0,
                     source_out_us=1 * S, track=1),
    ]
    mix = fast_mix(project, FFMPEG, normalize=False)
    part = mix[int(2.2 * 16000):int(2.8 * 16000)]
    spectrum = np.abs(np.fft.rfft(part))
    freqs = np.fft.rfftfreq(part.size, 1 / 16000)
    assert abs(freqs[int(np.argmax(spectrum))] - 900) < 20         # seul le son du dessus


@needs_ffmpeg
def test_speech_tools_audio_is_fast_on_a_long_mostly_silent_sequence(tmp_path):
    """Chez Clément : 15 min de séquence (3 min de musique, un « whoosh » à la fin)
    -> 86 s de « Préparation de l'audio ». Ici : quelques secondes."""

    from cuvio.engines.export_engine import ExportEngine

    a = _wav(tmp_path / "Vance Joy - Riptide.wav", _music(60.0))
    w = _wav(tmp_path / "whoosh.wav", _tone(0.9, 1200))
    project = Project()
    project.media["a"] = _media("a", a, 60.0)
    project.media["w"] = _media("w", w, 0.9)
    project.timeline.clips += [
        TimelineClip(id="ca", media_id="a", timeline_start_us=0, source_in_us=0,
                     source_out_us=60 * S, track=2),
        TimelineClip(id="cw", media_id="w", timeline_start_us=900 * S, source_in_us=0,
                     source_out_us=900_000, track=2),
    ]
    out = tmp_path / "mix.wav"
    started = time.monotonic()
    ExportEngine().render_audio_mix(project, out)
    assert time.monotonic() - started < 15
    with wave.open(str(out), "rb") as reader:
        assert reader.getframerate() == 16_000 and reader.getnchannels() == 1
        assert abs(reader.getnframes() / 16_000 - 900.9) < 0.1


def test_normalize_for_speech_lifts_quiet_voices_without_clipping():
    from cuvio.services.fast_audio_mix import normalize_for_speech

    quiet = np.concatenate([np.zeros(16000), _tone(2.0, 300, amp=0.01)])
    loud = normalize_for_speech(quiet)
    assert float(np.sqrt(np.mean(loud[16000:] ** 2))) > 0.05
    assert float(np.max(np.abs(loud))) <= 1.0
    assert float(np.max(np.abs(loud[:16000]))) == 0.0


# -- 2. musique ou parole ----------------------------------------------------------------

def test_yamnet_tells_music_from_speech():
    from cuvio.services.audio_kind import classify

    assert classify(_music(12.0)).is_music
    voice = ROOT / "exemples" / "voix-a-nettoyer.wav"
    if voice.is_file() and FFMPEG:
        raw = subprocess.run([FFMPEG, "-v", "error", "-i", str(voice), "-ac", "1", "-ar", "16000",
                              "-f", "f32le", "-"], capture_output=True).stdout
        kind = classify(np.frombuffer(raw, np.float32))
        assert not kind.is_music and kind.speech > 0.5
    assert not classify(np.zeros(16000 * 5, np.float32)).is_music     # silence : rien


def test_only_sound_files():
    from cuvio.services.audio_kind import only_sound_files

    project = Project()
    project.media["m"] = _media("m", Path("/x/m.mp3"), 60)
    project.timeline.clips.append(TimelineClip(id="c", media_id="m", timeline_start_us=0,
                                               source_in_us=0, source_out_us=10 * S, track=2))
    assert only_sound_files(project)
    project.media["v"] = _media("v", Path("/x/v.mp4"), 60, video=True)
    project.timeline.clips.append(TimelineClip(id="cv", media_id="v", timeline_start_us=0,
                                               source_in_us=0, source_out_us=10 * S, track=0))
    assert not only_sound_files(project)


def test_a_cut_song_stays_one_song():
    from cuvio.services import lyrics as ly

    project = Project()
    project.media["m"] = _media("m", Path("/x/Vance Joy - Riptide.mp3"), 204)
    project.media["w"] = _media("w", Path("/x/whoosh.ogg"), 1)
    project.timeline.clips += [
        TimelineClip(id="p1", media_id="m", timeline_start_us=0, source_in_us=0,
                     source_out_us=16_517_000, track=2),
        TimelineClip(id="p2", media_id="m", timeline_start_us=16_517_000,
                     source_in_us=16_517_000, source_out_us=204 * S, track=2),
        TimelineClip(id="w", media_id="w", timeline_start_us=940 * S, source_in_us=0,
                     source_out_us=900_000, track=2),
    ]
    copy = ly.lyrics_project(project)
    assert [c.id for c in copy.timeline.clips] == ["p1", "p2"]       # le début n'est plus perdu
    assert ly.music_span_us(project, project.timeline.clips[1]) == (0, 204 * S)


@needs_ffmpeg
def test_generate_subtitles_on_a_song_switches_to_lyrics(tmp_path, qapp=None):
    from PySide6.QtWidgets import QApplication

    from cuvio.controllers.transcription_controller import TranscriptionController
    from cuvio.core.models import SubtitleCue

    app = QApplication.instance() or QApplication([])
    song = _wav(tmp_path / "Vance Joy - Riptide (Lyrics).wav", _music(20.0))
    project = Project()
    project.media["m"] = _media("m", song, 20.0)
    project.timeline.clips.append(TimelineClip(id="c", media_id="m", timeline_start_us=0,
                                               source_in_us=0, source_out_us=20 * S, track=2))
    controller = _keep(TranscriptionController())
    seen = {}

    def fake(project_, *, language=None, progress_callback=None, cancel_event=None):
        seen["language"] = language
        seen["lyrics_mode"] = controller._service.lyrics_mode
        seen["clips"] = [c.id for c in project_.timeline.clips]
        return [SubtitleCue(1 * S, 2 * S, "la la")]

    controller._service.transcribe_project = fake
    done = []
    controller.completed.connect(done.append)
    controller.failed.connect(lambda m: done.append(("failed", m)))
    controller.start(project, language="fr")
    end = time.monotonic() + 60
    while not done and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.02)
    assert done and not isinstance(done[0], tuple), done
    assert seen["lyrics_mode"] is True and seen["language"] is None     # langue détectée
    assert controller.auto_lyrics is True


@needs_ffmpeg
def test_generate_subtitles_on_a_voice_recording_stays_speech(tmp_path):
    from PySide6.QtWidgets import QApplication

    from cuvio.controllers.transcription_controller import TranscriptionController
    from cuvio.core.models import SubtitleCue

    voice = ROOT / "exemples" / "voix-a-nettoyer.wav"
    if not voice.is_file():
        pytest.skip("exemple absent")
    app = QApplication.instance() or QApplication([])
    project = Project()
    project.media["m"] = _media("m", voice, 10.0)
    project.timeline.clips.append(TimelineClip(id="c", media_id="m", timeline_start_us=0,
                                               source_in_us=0, source_out_us=8 * S, track=2))
    controller = _keep(TranscriptionController())
    seen = {}

    def fake(project_, *, language=None, progress_callback=None, cancel_event=None):
        seen["language"], seen["lyrics_mode"] = language, controller._service.lyrics_mode
        return [SubtitleCue(1 * S, 2 * S, "bonjour")]

    controller._service.transcribe_project = fake
    done = []
    controller.completed.connect(done.append)
    controller.start(project, language="fr")
    end = time.monotonic() + 60
    while not done and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.02)
    assert done and seen["lyrics_mode"] is False and seen["language"] == "fr"
    assert controller.auto_lyrics is False


def test_invented_credit_lines_are_dropped():
    from cuvio.services.transcription_service import is_hallucination

    seg = lambda text, ns=0.18, lp=-0.39: SimpleNamespace(text=text, no_speech_prob=ns, avg_logprob=lp)
    assert is_hallucination(seg("Sous-titres par Jérémy Diaz"))
    assert is_hallucination(seg("Sous-titrage réalisé par Kevin"))
    assert is_hallucination(seg("Subtitles by the community"))
    assert not is_hallucination(seg("Les sous-titres sont en bas de l'écran"))
    assert not is_hallucination(seg("C'est parti, on commence"))


def test_language_is_detected_by_default():
    text = (ROOT / "src" / "cuvio" / "ui" / "subtitle_window.py").read_text(encoding="utf-8")
    assert 'findData("fr"))\n' not in text and "transcription/language" in text


# -- 3. PC sans carte NVIDIA -------------------------------------------------------------

def test_precise_quality_uses_turbo_without_nvidia(monkeypatch):
    from cuvio.services import transcription_service as ts

    service = ts.TranscriptionService()
    service.set_profile("precise")
    assert service.model_size == ts.FRENCH_HIGH_ACCURACY_MODEL
    monkeypatch.setenv("CUVIO_TRANSCRIPTION_CPU", "1")
    notes = []
    service._adapt_to_hardware(lambda p, m: notes.append(m))
    assert service.model_size == ts.FAST_MODEL and notes
    monkeypatch.delenv("CUVIO_TRANSCRIPTION_CPU")
    monkeypatch.setattr(ts, "transcription_device", lambda: ("cuda", "int8_float16"))
    service.set_profile("precise")
    service._adapt_to_hardware()
    assert service.model_size == ts.FRENCH_HIGH_ACCURACY_MODEL     # carte NVIDIA : inchangé


# -- 4. chemins Windows de tout le monde (« L'équipe », « Clément », espaces) ------------

@needs_ffmpeg
def test_paths_with_apostrophe_accents_and_spaces_work_in_filter_graphs(tmp_path):
    from cuvio.core import xfade_pro
    from cuvio.engines import render_plan, transition_render
    from cuvio.services import face_blur_service, lut_preview_service, stabilization_service
    from cuvio.services import subject_cutout_service

    folder = tmp_path / "L'équipe de Clément" / "dossier (1)"
    folder.mkdir(parents=True)
    clip = folder / "masque d'été.mp4"
    subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=red:s=32x32:d=0.3",
                    str(clip)], check=True)
    helpers = [subject_cutout_service._escape_filter_path, stabilization_service._escape_filter_path,
               face_blur_service._escape_filter_path, render_plan._escape_filter_path,
               transition_render._escape_transition_filter_path, xfade_pro._escape,
               lut_preview_service.LutPreviewService._escape_filter_path]
    for helper in helpers:
        graph = (f"movie=filename='{helper(str(clip))}'[m];color=c=black:s=32x32:d=0.3[b];"
                 f"[b][m]overlay=shortest=1[v]")
        script = tmp_path / "g.txt"
        script.write_text(graph, encoding="utf-8")
        from cuvio.infrastructure.ffmpeg_tools import filter_complex_file_option
        done = subprocess.run([FFMPEG, "-v", "error", filter_complex_file_option(FFMPEG), str(script),
                               "-map", "[v]", "-f", "null", "-"], capture_output=True, text=True)
        assert done.returncode == 0, (helper, done.stderr)


@needs_ffmpeg
def test_reverse_listing_accepts_apostrophes(tmp_path):
    text = (ROOT / "src" / "cuvio" / "services" / "reverse_service.py").read_text(encoding="utf-8")
    assert "replace(\"'\", \"'\\\\''\")" in text


# -- 5. lecture : sauts de la tête de lecture ---------------------------------------------

def test_small_videos_are_decoded_by_the_processor_during_playback():
    from cuvio.services.live_preview_service import benefits_from_hardware_decode

    small = SimpleNamespace(width=640, height=360, video_codec="h264")
    full_hd = SimpleNamespace(width=1920, height=1080, video_codec="h264")
    hevc = SimpleNamespace(width=1920, height=1080, video_codec="hevc")
    uhd = SimpleNamespace(width=3840, height=2160, video_codec="h264")
    assert not benefits_from_hardware_decode(small)
    assert not benefits_from_hardware_decode(full_hd)
    assert benefits_from_hardware_decode(hevc) and benefits_from_hardware_decode(uhd)


def test_parallel_work_follows_the_pc():
    from cuvio.services import machine

    assert machine.cpu_threads() >= 1 and machine.ram_gb() > 0
    assert 1 <= machine.parallel_jobs(4) <= 4
    assert machine.parallel_jobs(4, heavy=True) <= machine.parallel_jobs(4)


# -- 6. petits écrans --------------------------------------------------------------------

def test_windows_never_exceed_the_screen():
    from PySide6.QtWidgets import QApplication, QWidget

    from cuvio.ui.screen_fit import available_size, fit_window

    app = QApplication.instance() or QApplication([])
    widget = QWidget()
    fit_window(widget, 5000, 5000, 4000, 4000)
    room = available_size(widget)
    assert room is not None
    assert widget.width() <= room[0] and widget.height() <= room[1]
    assert widget.minimumWidth() <= room[0] and widget.minimumHeight() <= room[1]
    del app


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
