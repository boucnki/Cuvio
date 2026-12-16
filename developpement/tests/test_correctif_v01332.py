"""V0.13.3.2 : la transcription ne dépend plus de PyAV pour lire le son.

faster-whisper 1.2.1 ouvrait le fichier avec ``av.open(..., metadata_errors=…)``,
argument refusé par PyAV 19 : « open() got an unexpected keyword argument
'metadata_errors' ». Cuvio lit maintenant le son lui-même et donne à Whisper
un tableau déjà décodé.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

import numpy as np

from cuvio.core.models import Project
from cuvio.services import transcription_service as ts

DATA = Path(__file__).parent / "donnees" / "voix_3_personnes.wav"


def _write_wav(path: Path, samples: np.ndarray, rate: int = 16_000, channels: int = 1) -> None:
    with wave.open(str(path), "wb") as writer:
        writer.setnchannels(channels)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        writer.writeframes((np.clip(samples, -1, 1) * 32767).astype(np.int16).tobytes())


class AudioLoadingTests(unittest.TestCase):
    def test_timeline_wav_is_read_without_pyav(self) -> None:
        folder = Path(tempfile.mkdtemp())
        try:
            tone = 0.5 * np.sin(np.linspace(0, 2 * np.pi * 440, 16_000 * 2))
            path = folder / "timeline.wav"
            _write_wav(path, tone)
            with mock.patch("av.open", side_effect=TypeError("PyAV ne doit pas servir")):
                audio = ts.load_whisper_audio(path)
            self.assertIsInstance(audio, np.ndarray)
            self.assertEqual(audio.dtype, np.float32)
            self.assertEqual(len(audio), 32_000)
            self.assertAlmostEqual(float(np.abs(audio).max()), 0.5, delta=0.01)
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg absent")
    def test_other_formats_go_through_ffmpeg(self) -> None:
        folder = Path(tempfile.mkdtemp())
        try:
            tone = 0.4 * np.sin(np.linspace(0, 2 * np.pi * 300, 48_000))
            stereo = np.repeat(tone[:, None], 2, axis=1).reshape(-1)
            path = folder / "stereo48.wav"
            _write_wav(path, stereo, rate=48_000, channels=2)
            audio = ts.load_whisper_audio(path)
            self.assertIsInstance(audio, np.ndarray)
            self.assertAlmostEqual(len(audio) / 16_000, 1.0, delta=0.01)
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def test_real_dialog_matches_reference(self) -> None:
        audio = ts.load_whisper_audio(DATA)
        with wave.open(str(DATA), "rb") as reader:
            self.assertEqual(len(audio), reader.getnframes())

    def test_whisper_receives_an_array_for_detection_and_decoding(self) -> None:
        """Le vrai défaut : Whisper ne doit jamais recevoir un chemin."""

        received: list[object] = []

        class Info:
            language = "fr"
            language_probability = 0.99
            duration = 2.0

        class Model:
            def transcribe(self, audio, **_options):
                received.append(audio)
                if isinstance(audio, (str, Path)):
                    # Ce que fait faster-whisper 1.2.1 avec PyAV 19.
                    raise TypeError(
                        "open() got an unexpected keyword argument 'metadata_errors'")
                return iter([]), Info()

        class Export:
            def render_audio_mix(self, _project, path, **_kwargs):
                _write_wav(Path(path), np.zeros(32_000))

            def cancel(self):
                pass

        service = ts.TranscriptionService(
            model_directory=Path(tempfile.mkdtemp()), export_engine=Export(),
            model_factory=lambda *a, **k: Model())
        project = Project()
        with mock.patch.object(type(project.timeline), "duration_us",
                               new_callable=mock.PropertyMock, return_value=120_000_000):
            service.transcribe_project(project, language=None)    # détection + décodage
        self.assertGreaterEqual(len(received), 2)
        self.assertTrue(all(isinstance(item, np.ndarray) for item in received))


@unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg absent")
class FasterWhisperSourceTests(unittest.TestCase):
    def test_faster_whisper_skips_its_decoder_for_arrays(self) -> None:
        import inspect

        from faster_whisper import transcribe

        source = inspect.getsource(transcribe)
        self.assertGreaterEqual(source.count("if not isinstance(audio, np.ndarray)"), 2)


if __name__ == "__main__":
    unittest.main()
