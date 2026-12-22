"""V1.7.0 : la carte graphique ne bloque plus jamais la lecture."""
from __future__ import annotations

import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_lecture_fenetres_v0132 import _app, _session, _vlog  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


def test_version():
    import cuvio
    assert cuvio.__version__.startswith(("1.7", "1.8", "1.9", "1.10", "1.11", "1.12", "1.13"))


def test_av1_is_never_sent_to_the_card():
    from cuvio.services import hardware_profile as hp

    previous = hp.cached_profile()
    try:
        hp.set_profile_for_tests(hp.HardwareProfile(details={"cuda": "oui"}))
        assert hp.decode_hwaccel_arguments("av1") == []
        assert hp.decode_hwaccel_arguments("AV1") == []
        assert hp.decode_hwaccel_arguments("hevc") == ["-hwaccel", "cuda"]
        assert hp.decode_hwaccel_arguments("prores") == ["-hwaccel", "auto"]
        hp.set_profile_for_tests(None)
        assert hp.decode_hwaccel_arguments("av1") == []
    finally:
        hp.set_profile_for_tests(previous)


def test_every_tool_tells_the_card_which_format_it_reads():
    calls = []
    for path in (ROOT / "src").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        calls += [(path.name, line.strip()) for line in text.splitlines()
                  if "decode_hwaccel_arguments(" in line and "def " not in line]
    blind = [name for name, line in calls if "decode_hwaccel_arguments()" in line
             and name != "music_edit.py"]
    assert calls and blind == []


def test_av1_playback_stays_on_the_processor():
    from types import SimpleNamespace

    from cuvio.services.live_preview_service import benefits_from_hardware_decode

    assert not benefits_from_hardware_decode(SimpleNamespace(width=1920, height=1080,
                                                             video_codec="av1"))
    assert not benefits_from_hardware_decode(SimpleNamespace(width=3840, height=2160,
                                                             video_codec="av1"))
    assert benefits_from_hardware_decode(SimpleNamespace(width=3840, height=2160,
                                                         video_codec="h264"))


def test_a_stalled_card_gives_way_to_the_processor_at_once():
    """Chez Clément : 25 s sans image, puis encore 25 s sans la réduction GPU."""

    from cuvio.infrastructure.live_playback_backend import LiveVideoWorker
    from cuvio.services.live_preview_service import LivePreviewService

    _app()
    project = _vlog(2)
    worker = LiveVideoWorker(mock.MagicMock(), project, _session(), 0,
                             project.timeline.duration_us)
    assert worker.HARDWARE_FIRST_FRAME_TIMEOUT_S <= 5
    attempts = []

    def fake_stream(hardware_decode, gpu_scale=False):
        attempts.append((hardware_decode, gpu_scale))
        if hardware_decode:
            worker._used_gpu_scale = gpu_scale  # noqa: SLF001
            worker._last_stream_timed_out = True  # noqa: SLF001
            return "Aucune image après 4 s", False
        return None, True

    saved_gpu = LivePreviewService.gpu_scale_disabled
    LivePreviewService.hardware_stalled_media.clear()
    try:
        LivePreviewService.gpu_scale_disabled = False
        with mock.patch.object(worker, "_run_stream", side_effect=fake_stream), \
                mock.patch("cuvio.services.playback_windows.playback_windows",
                           return_value=[(0, project.timeline.duration_us)]):
            worker._run_live()  # noqa: SLF001
        assert attempts == [(True, True), (False, False)]
        assert LivePreviewService.hardware_stalled_media == {"m0", "m1"}
        assert not worker._window_hardware(0, project.timeline.duration_us)  # noqa: SLF001
    finally:
        LivePreviewService.gpu_scale_disabled = saved_gpu
        LivePreviewService.hardware_stalled_media.clear()


def test_hardware_watchdog_is_short():
    import sys as _sys
    import tempfile
    from types import SimpleNamespace

    from cuvio.infrastructure.live_playback_backend import LiveVideoWorker

    _app()
    project = _vlog(2)
    script = Path(tempfile.mkdtemp()) / "graphe.txt"
    script.write_text("", encoding="utf-8")
    prepared = SimpleNamespace(
        command=[_sys.executable, "-c", "import time; time.sleep(60)"],
        filter_script_path=script, width=4, height=4, fps_numerator=30,
        fps_denominator=1, frame_size=64)
    service = mock.MagicMock()
    service.build_video_command.return_value = prepared
    worker = LiveVideoWorker(service, project, _session(), 0, project.timeline.duration_us)
    worker.HARDWARE_FIRST_FRAME_TIMEOUT_S = 0.5
    worker._windows = [(0, project.timeline.duration_us)]  # noqa: SLF001
    import time
    started = time.monotonic()
    error, produced = worker._run_stream(hardware_decode=True)  # noqa: SLF001
    assert not produced and "Aucune image" in error
    assert worker._last_stream_timed_out  # noqa: SLF001
    assert time.monotonic() - started < 10


def test_subtitles_default_to_fast_quality():
    source = (ROOT / "src" / "cuvio" / "ui" / "subtitle_window.py").read_text(encoding="utf-8")
    assert 'settings.setValue("subtitles/quality", "fast")' in source
    assert '"precise" if _has_cuda()' not in source


# ---------------------------------------------------------------- sous-titres (V1.7.0)
class _Recorder:
    def __init__(self, segments=()):
        self.calls, self.segments = [], list(segments)

    def transcribe(self, audio, **options):
        from types import SimpleNamespace
        self.calls.append(options)
        return iter(self.segments), SimpleNamespace(language="fr", language_probability=1.0)


def _plan(regions, seconds=80):
    import numpy as np

    from cuvio.services import audio_kind as ak
    hops = int(seconds / 0.48) + 2
    return regions, ak.SpeechMap(np.ones(hops, np.float32), np.zeros(hops, np.float32),
                                 np.ones(hops, bool))


def test_fast_quality_gives_whisper_seconds_not_samples():
    """« Rapide » échouait à chaque fois : faster-whisper multiplie par 16 000."""

    import numpy as np

    from cuvio.services.transcription_service import TranscriptionService

    regions, smap = _plan([(2.6, 61.0)])
    calls = []

    class Pipeline:
        def __init__(self, model):
            pass

        def transcribe(self, audio, **options):
            calls.append(options)
            return iter([]), None

    import faster_whisper
    with mock.patch.object(faster_whisper, "BatchedInferencePipeline", Pipeline):
        TranscriptionService()._decode(_Recorder(), np.zeros(16000 * 70, np.float32),
                                       {"_regions": regions, "_speech_map": smap}, True, "cuda")
    stamps = calls[0]["clip_timestamps"]
    assert stamps[0]["start"] == 2.6 and stamps[-1]["end"] == 61.0
    assert all(item["end"] - item["start"] <= 28.0 + 1e-6 for item in stamps)


def test_batched_failure_falls_back_with_the_sequential_form():
    import numpy as np

    from cuvio.services.transcription_service import TranscriptionService

    regions, smap = _plan([(2.6, 61.0)])

    class Broken:
        def __init__(self, model):
            raise RuntimeError("non")

    model = _Recorder()
    import faster_whisper
    with mock.patch.object(faster_whisper, "BatchedInferencePipeline", Broken):
        TranscriptionService()._decode(model, np.zeros(16000 * 70, np.float32),
                                       {"_regions": regions, "_speech_map": smap}, True, "cuda")
    stamps = model.calls[0]["clip_timestamps"]
    assert all(isinstance(value, float) for value in stamps)


def test_speech_without_caption_is_found():
    """Vidéo de Romane : sous-titres de 2,8 à 27,3 s puis 57,3 s ; rien entre."""

    from types import SimpleNamespace

    from cuvio.services.transcription_service import missing_speech

    plan = _plan([(2.6, 61.0)])
    said = [SimpleNamespace(start=2.85, end=27.33), SimpleNamespace(start=57.33, end=60.87)]
    assert missing_speech(said, plan) == [(27.33, 57.33)]
    assert missing_speech([SimpleNamespace(start=2.6, end=61.0)], plan) == []


def test_missing_speech_is_transcribed_again_without_hint():
    from types import SimpleNamespace

    import numpy as np

    from cuvio.services.transcription_service import TranscriptionService

    plan = _plan([(2.6, 61.0)])
    found = SimpleNamespace(start=30.0, end=35.0, text=" Personnellement, j'ai attendu.",
                            no_speech_prob=0.01, avg_logprob=-0.1, words=[])
    invented = SimpleNamespace(start=40.0, end=45.0, text=" Sous-titrage ST' 501",
                               no_speech_prob=0.01, avg_logprob=-0.1, words=[])
    model = _Recorder([found, invented])
    said = [SimpleNamespace(start=2.85, end=27.33), SimpleNamespace(start=57.33, end=60.87)]
    service = TranscriptionService()
    recovered = service._recover_gaps(model, np.zeros(16000 * 70, np.float32), said, plan,
                                      {"language": "fr", "hotwords": "x", "_regions": [],
                                       "vad_parameters": {}})
    assert recovered == [found]
    options = model.calls[0]
    assert "hotwords" not in options and "_regions" not in options
    stamps = options["clip_timestamps"]
    assert stamps[0] == 27.33 and stamps[-1] == 57.33
    assert all(b - a <= 15.0 + 1e-6 for a, b in zip(stamps[::2], stamps[1::2]))


def test_no_punctuation_hint_is_repeated_to_whisper():
    source = (ROOT / "src" / "cuvio" / "services" / "transcription_service.py").read_text(
        encoding="utf-8")
    assert 'decode_options["hotwords"] = PUNCTUATION_HINTS[language]' not in source
