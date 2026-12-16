"""V0.13.5 : son de la voix (voix propre, musique sous la voix, volume perçu,
vumètre), mesuré sur le vrai son rendu par FFmpeg au lecteur et à l'export."""

from __future__ import annotations

from cuvio.infrastructure.ffmpeg_tools import filter_complex_file_option

import json
import os
import shutil
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from cuvio.core.models import SubtitleCue, SubtitleWord  # noqa: E402

S = 1_000_000
DATA = Path(__file__).resolve().parent / "donnees"
HAS_FFMPEG = bool(shutil.which("ffmpeg"))


def _app():
    return QApplication.instance() or QApplication([])


def _write(path: Path, samples: np.ndarray, rate: int) -> None:
    with wave.open(str(path), "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        writer.writeframes((np.clip(samples, -1, 1) * 32767).astype(np.int16).tobytes())


def _read_voice() -> tuple[np.ndarray, int]:
    with wave.open(str(DATA / "voix_3_personnes.wav"), "rb") as reader:
        rate = reader.getframerate()
        data = np.frombuffer(reader.readframes(reader.getnframes()), np.int16) / 32768.0
    return data.astype(np.float64), rate


def _db(values: np.ndarray) -> float:
    return 20 * np.log10(max(1e-9, float(np.sqrt(np.mean(values ** 2)))))


def _hum_db(samples: np.ndarray, rate: int, frequency: float) -> float:
    size = 1 << 16
    spectrum = np.abs(np.fft.rfft(samples[:size] * np.hanning(size)))
    index = int(round(frequency * size / rate))
    return 20 * np.log10(spectrum[index - 2:index + 3].max() + 1e-12)


@unittest.skipUnless(HAS_FFMPEG and (DATA / "voix_3_personnes.wav").is_file(),
                     "FFmpeg ou données absents")
class VoiceSoundTests(unittest.TestCase):
    """Une voix avec un ronflement à 50 Hz, une musique pendant toute la voix."""

    @classmethod
    def setUpClass(cls) -> None:
        from cuvio.controllers.app_controller import AppController
        from cuvio.services.media_library import MediaLibrary

        _app()
        cls.folder = Path(tempfile.mkdtemp(prefix="cuvio-son-"))
        voice, rate = _read_voice()
        t = np.arange(len(voice)) / rate
        hum = 0.03 * np.sin(2 * np.pi * 50 * t) + 0.012 * np.sin(2 * np.pi * 100 * t)
        _write(cls.folder / "voix.wav", voice * 0.8 + hum, rate)
        t48 = np.arange(int(len(voice) / rate * 48_000)) / 48_000
        music = sum(np.sin(2 * np.pi * f * t48) for f in (220.0, 277.2, 329.6)) * 0.05
        _write(cls.folder / "musique.wav", music, 48_000)
        playback = mock.MagicMock()
        playback.timeline_position_us = 0
        cls.controller = AppController(playback)
        project = cls.controller.project
        project.timeline.audio_track_count = 2
        library = MediaLibrary()
        voice_asset, _ = library.import_file(project, str(cls.folder / "voix.wav"))
        music_asset, _ = library.import_file(project, str(cls.folder / "musique.wav"))
        engine = cls.controller.timeline_engine
        cls.voice_clip = engine.insert_media(voice_asset, 0, track=2)
        cls.music_clip = engine.insert_media(music_asset, 0, track=3)
        data = json.loads((DATA / "voix_3_personnes.json").read_text(encoding="utf-8"))
        cls.words = [(round(a * S), round(b * S)) for u in data for _w, a, b in u["words"]]
        project.subtitles = [SubtitleCue(
            start_us=self_words[0][0], end_us=self_words[-1][1], text="x " * len(self_words),
            words=[SubtitleWord("x", a, b) for a, b in self_words])
            for self_words in [cls.words]]

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.folder, ignore_errors=True)

    # -- rendus -------------------------------------------------------------
    def _export_audio(self) -> np.ndarray:
        from cuvio.engines.export_engine import ExportEngine, export_profiles

        project = self.controller.project
        engine = ExportEngine()
        settings = export_profiles(project)[0]
        script = self.folder / "mix.ffscript"
        script.write_text(engine._build_audio_filter_script(project, settings), encoding="utf-8")  # noqa: SLF001
        out = subprocess.run(
            [engine.tools.ffmpeg, "-v", "error", *engine._input_arguments(project, include_titles=False),  # noqa: SLF001
             filter_complex_file_option(), str(script), "-map", "[aout]", "-ac", "1",
             "-ar", "48000", "-f", "f32le", "-"], capture_output=True, check=True)
        return np.frombuffer(out.stdout, np.float32).astype(np.float64)

    def _preview_audio(self) -> np.ndarray:
        from cuvio.services.live_preview_service import LivePreviewService

        prepared = LivePreviewService().build_audio_command(
            self.controller.project, 0, sample_rate=48_000, channel_count=1, pcm_format="f32")
        try:
            out = subprocess.run(prepared.command, capture_output=True, check=True)
        finally:
            prepared.filter_script_path.unlink(missing_ok=True)
        return np.frombuffer(out.stdout, np.float32).astype(np.float64)

    # -- tests ----------------------------------------------------------------
    def test_1_hum_is_found(self) -> None:
        from cuvio.controllers.voice_controller import VoiceWorker

        worker = VoiceWorker(self.controller.project, "analyze", [self.voice_clip.id])
        results = []
        worker.done.connect(lambda _task, result: results.append(result))
        worker.run()
        self.assertEqual(results[0]["hum_hz"], 50)

    def test_2_clean_voice_removes_hum_and_matches_preview(self) -> None:
        before = self._export_audio()
        count = self.controller.apply_clean_voice(
            [self.voice_clip.id], {"intensity": "normal", "hum": True, "hum_hz": 50})
        self.assertEqual(count, 1)
        clip = self.controller.project.timeline.clips[
            self.controller.project.timeline.clip_index(self.voice_clip.id)]
        self.assertTrue(clip.voice_settings["hum"])
        # Musique coupée pour mesurer la voix seule.
        music = self.controller.project.timeline.clips[
            self.controller.project.timeline.clip_index(self.music_clip.id)]
        music.muted = True
        try:
            after = self._export_audio()
            preview = self._preview_audio()
        finally:
            music.muted = False
        self.assertLess(_hum_db(after, 48_000, 50) - _hum_db(before, 48_000, 50), -20.0)
        # Lecteur = export, à l'échantillon près.
        size = min(len(after), len(preview))
        self.assertLess(float(np.abs(after[:size] - preview[:size]).max()), 0.002)
        self.controller.undo()
        self.assertFalse(self.controller.project.timeline.clips[
            self.controller.project.timeline.clip_index(self.voice_clip.id)].voice_enhancement_enabled)

    def test_3_music_ducks_under_the_voice(self) -> None:
        from cuvio.controllers.voice_controller import VoiceWorker

        voice = self.controller.project.timeline.clips[
            self.controller.project.timeline.clip_index(self.voice_clip.id)]
        voice.muted = True                     # on écoute la musique seule
        try:
            worker = VoiceWorker(self.controller.project, "speech", [])
            results = []
            worker.done.connect(lambda _task, result: results.append(result))
            worker.run()
            ranges = results[0]["ranges"]
            self.assertEqual(results[0]["source"], "sous-titres")
            plain = self._export_audio()
            self.assertEqual(self.controller.apply_music_ducking(ranges), 1)
            music = self.controller.project.timeline.clips[
                self.controller.project.timeline.clip_index(self.music_clip.id)]
            self.assertTrue(music.ducked_under_voice)
            self.assertTrue(music.property_changes_over_time("volume_db"))
            audio = self._export_audio()
            preview = self._preview_audio()
        finally:
            voice.muted = False
        first, last = self.words[0][0], self.words[-1][1]
        window = slice(int((first / S + 1.0) * 48_000), int((first / S + 2.0) * 48_000))
        self.assertAlmostEqual(_db(plain[window]) - _db(audio[window]), 15.0, delta=0.5)
        # Après la dernière syllabe + le fondu, la musique est revenue.
        tail = slice(int((last / S + 0.9) * 48_000), int((last / S + 1.4) * 48_000))
        if len(plain[tail]) > 1000:
            self.assertAlmostEqual(_db(plain[tail]), _db(audio[tail]), delta=0.5)
        size = min(len(audio), len(preview))
        self.assertLess(float(np.abs(audio[:size] - preview[:size]).max()), 0.002)
        self.assertGreater(last, first)
        # Retirer remet le volume ; un Ctrl+Z refait la baisse.
        self.assertEqual(self.controller.remove_music_ducking(), 1)
        self.assertFalse(music.keyframes_for("volume_db"))
        self.controller.undo()
        music = self.controller.project.timeline.clips[
            self.controller.project.timeline.clip_index(self.music_clip.id)]
        self.assertTrue(music.ducked_under_voice)

    def test_4_loudness_is_equalised(self) -> None:
        from cuvio.controllers.voice_controller import VoiceWorker
        from cuvio.services.voice_audio import measure_loudness

        worker = VoiceWorker(self.controller.project, "loudness", [self.music_clip.id])
        results = []
        worker.done.connect(lambda _task, result: results.append(result))
        worker.run()
        measured = results[0][self.music_clip.id]
        self.assertIsNotNone(measured)
        self.assertEqual(self.controller.apply_loudness(results[0]), 1)
        music = self.controller.project.timeline.clips[
            self.controller.project.timeline.clip_index(self.music_clip.id)]
        self.assertAlmostEqual(music.loudness_lufs, measured)
        self.assertAlmostEqual(measured + music.volume_db, -24.0, delta=0.2)
        self.assertIsNotNone(measure_loudness(self.controller.project, music))


@unittest.skipUnless(HAS_FFMPEG and (DATA / "voix_3_personnes.wav").is_file(),
                     "FFmpeg ou données absents")
class SpeechWithoutSubtitlesTests(unittest.TestCase):
    def test_voice_is_found_without_transcription(self) -> None:
        from cuvio.core.models import Project
        from cuvio.engines.timeline_engine import TimelineEngine
        from cuvio.services.media_library import MediaLibrary
        from cuvio.services.voice_audio import speech_ranges_from_audio

        _app()
        project = Project()
        asset, _ = MediaLibrary().import_file(project, str(DATA / "voix_3_personnes.wav"))
        TimelineEngine(project.timeline).insert_media(asset, 0).voice_enhancement_enabled = True
        ranges = speech_ranges_from_audio(project)
        data = json.loads((DATA / "voix_3_personnes.json").read_text(encoding="utf-8"))
        words = [(a * S, b * S) for u in data for _w, a, b in u["words"]]
        covered = sum(1 for a, b in words if any(s <= a and b <= e for s, e in ranges))
        self.assertGreaterEqual(covered / len(words), 0.97)


class DuckingPointsTests(unittest.TestCase):
    def test_fades_and_bridges(self) -> None:
        from cuvio.core.models import TimelineClip
        from cuvio.services.voice_audio import ducking_points

        clip = TimelineClip(id="m", media_id="x", timeline_start_us=0,
                            source_in_us=0, source_out_us=20 * S)
        points = ducking_points(clip, [(2 * S, 4 * S), (4_500_000, 6 * S), (12 * S, 13 * S)],
                                base_db=0.0)
        self.assertEqual(points, [(1_200_000, 0.0), (2 * S, -15.0), (6 * S, -15.0),
                                  (6_800_000, 0.0), (11_200_000, 0.0), (12 * S, -15.0),
                                  (13 * S, -15.0), (13_800_000, 0.0)])
        # Voix dès le début : la musique commence déjà basse.
        start = ducking_points(clip, [(0, S)], base_db=-3.0)
        self.assertEqual(start[0], (0, -18.0))


class SidechainTests(unittest.TestCase):
    def test_old_projects_keep_automatic_ducking(self) -> None:
        from cuvio.core.audio_enhancement import uses_sidechain_ducking, voice_enhancement_filter
        from cuvio.core.models import TimelineClip

        old = TimelineClip(id="v", media_id="x", timeline_start_us=0, source_in_us=0,
                           source_out_us=S, voice_enhancement_enabled=True)
        self.assertTrue(uses_sidechain_ducking([old]))
        self.assertIn("afftdn=nr=10", voice_enhancement_filter(old))
        new = TimelineClip(id="w", media_id="x", timeline_start_us=0, source_in_us=0,
                           source_out_us=S, voice_enhancement_enabled=True,
                           voice_settings={"intensity": "strong", "hum": True, "hum_hz": 60})
        self.assertFalse(uses_sidechain_ducking([new]))
        chain = voice_enhancement_filter(new)
        for part in ("bandreject=f=60", "bandreject=f=120", "afftdn=nr=16", "deesser",
                     "agate", "equalizer=f=3500", "acompressor"):
            self.assertIn(part, chain)
        music = TimelineClip(id="m", media_id="y", timeline_start_us=0, source_in_us=0,
                             source_out_us=S, ducked_under_voice=True)
        self.assertFalse(uses_sidechain_ducking([old, music]))
        restored = TimelineClip.from_dict(new.to_dict())
        self.assertEqual(restored.voice_settings["hum_hz"], 60)


class MeterTests(unittest.TestCase):
    def test_levels_follow_what_is_heard(self) -> None:
        from cuvio.services.audio_levels import AudioLevels, pcm_levels
        from cuvio.ui.level_meter import LevelMeter

        loud = (np.sin(np.linspace(0, 200, 960)) * 0.5).astype(np.float32)
        stereo = np.stack([loud, loud * 0.1], axis=1).reshape(-1)
        peak_l, peak_r, rms_l, rms_r = pcm_levels(stereo.tobytes(), "f32", 2)
        self.assertAlmostEqual(peak_l, -6.0, delta=0.2)
        self.assertAlmostEqual(peak_r, -26.0, delta=0.2)
        self.assertAlmostEqual(rms_l, -9.0, delta=0.3)
        s16 = (stereo * 32767).astype(np.int16).tobytes()
        self.assertAlmostEqual(pcm_levels(s16, "s16", 2)[0], -6.0, delta=0.2)
        levels = AudioLevels()
        levels.push(0, (-40.0, -40.0, -45.0, -45.0), 1)
        levels.push(20_000, (-3.0, -6.0, -9.0, -12.0), 1)
        self.assertEqual(levels.at(25_000)[0], -3.0)
        self.assertEqual(levels.at(10_000)[0], -40.0)
        self.assertIsNone(levels.at(900_000))
        _app()
        meter = LevelMeter()
        with mock.patch("cuvio.ui.level_meter.AUDIO_LEVELS", levels):
            meter.show_at(25_000)
        rms, peak, _hold = meter.levels()
        self.assertEqual(peak[0], -3.0)
        self.assertEqual(rms[1], -12.0)
        self.assertFalse(meter.clipped)
        meter.grab()


class PanelTests(unittest.TestCase):
    def test_panel_sends_settings_and_suggestion(self) -> None:
        from cuvio.ui.ai_panel import AIPanelWidget

        _app()
        panel = AIPanelWidget()
        voice = panel.voice_panel
        self.assertIn(panel.voice_section, panel._tool_sections)  # noqa: SLF001
        voice.suggest({"hum_hz": 60, "hum_clips": 1})
        self.assertTrue(voice.step_checks["hum"].isChecked())
        sent = []
        voice.cleanApplyRequested.connect(lambda ids, settings: sent.append(settings))
        voice.intensity_combo.setCurrentIndex(2)
        voice.clean_button.click()
        self.assertEqual(sent[0]["intensity"], "strong")
        self.assertEqual(sent[0]["hum_hz"], 60)
        ducks = []
        voice.duckRequested.connect(lambda ids, depth, fade: ducks.append((depth, fade)))
        voice.duck_button.click()
        self.assertEqual(ducks, [(-15.0, 800_000)])


if __name__ == "__main__":
    unittest.main()
