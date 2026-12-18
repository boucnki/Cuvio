"""V0.13.1 : montage par le texte, « euh », pauses, coupes recalées sur le son."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from cuvio.core.models import Project, SubtitleCue, SubtitleWord, TimelineClip  # noqa: E402
from cuvio.core.models.media import MediaAsset  # noqa: E402

S = 1_000_000


def _media(project: Project) -> None:
    project.media["m"] = MediaAsset.from_dict({
        "id": "m", "source_path": __file__, "filename": "v.mp4", "duration_us": 60 * S,
        "width": 1920, "height": 1080, "fps_numerator": 30, "fps_denominator": 1,
        "has_video": True, "has_audio": True})


def _speech(texts_and_gaps) -> list[SubtitleCue]:
    """[(mot, pause après en µs)] → un sous-titre avec les temps des mots."""

    words, t = [], 0
    for text, gap in texts_and_gaps:
        words.append(SubtitleWord(text, t, t + 300_000))
        t += 300_000 + gap
    return [SubtitleCue(start_us=0, end_us=t, text=" ".join(w for w, _ in texts_and_gaps),
                        words=words)]


class EngineRangeTests(unittest.TestCase):
    def _project(self) -> tuple[Project, object]:
        from cuvio.engines.timeline_engine import TimelineEngine

        project = Project()
        _media(project)
        project.timeline.clips.append(TimelineClip(
            id="v", media_id="m", timeline_start_us=0, source_in_us=0, source_out_us=10 * S))
        project.timeline.clips.append(TimelineClip(
            id="w", media_id="m", timeline_start_us=10 * S, source_in_us=20 * S,
            source_out_us=25 * S))
        engine = TimelineEngine(project.timeline)
        engine.insert_title("Titre", 1 * S, 4 * S)
        return project, engine

    def test_ranges_are_cut_everywhere_and_the_rest_follows(self) -> None:
        project, engine = self._project()
        removed = engine.remove_time_ranges([(2 * S, 3 * S), (8 * S, 11 * S)])
        self.assertEqual(removed, 4 * S)
        clips = sorted(project.timeline.clips, key=lambda c: c.timeline_start_us)
        self.assertEqual([(c.timeline_start_us, c.source_in_us, c.source_out_us) for c in clips],
                         [(0, 0, 2 * S), (2 * S, 3 * S, 8 * S), (7 * S, 21 * S, 25 * S)])
        title = project.timeline.title_clips[0]
        self.assertEqual((title.timeline_start_us, title.duration_us), (1 * S, 3 * S))
        self.assertEqual(project.timeline.duration_us, 11 * S)

    def test_locked_track_is_left_alone(self) -> None:
        project, engine = self._project()
        music = TimelineClip(id="a", media_id="m", timeline_start_us=0, source_in_us=0,
                             source_out_us=15 * S, track=2)
        project.timeline.clips.append(music)
        project.timeline.track_state(music.track).locked = True
        engine.remove_time_ranges([(2 * S, 3 * S)])
        kept = next(c for c in project.timeline.clips if c.id == "a")
        self.assertEqual((kept.timeline_start_us, kept.source_out_us), (0, 15 * S))


class SpeechTests(unittest.TestCase):
    def _project(self) -> Project:
        project = Project()
        project.subtitle_language = "fr"
        project.subtitles = _speech([("Bonjour", 50_000), ("euh,", 50_000), ("à", 50_000),
                                     ("tous.", 1_500_000), ("Ah", 50_000), ("voilà", 0)])
        return project

    def test_fillers_and_pauses(self) -> None:
        from cuvio.services.speech_edit import find_fillers, find_pauses, spoken_words

        words = spoken_words(self._project())
        self.assertEqual([words[i].text for i in find_fillers(words)], ["euh,"])   # « Ah » gardé
        pauses = find_pauses(words, 1_000_000)
        self.assertEqual(len(pauses), 1)
        self.assertEqual(pauses[0].duration_us, 1_500_000)

    def test_removal_ranges_keep_air(self) -> None:
        from cuvio.services.speech_edit import find_pauses, removal_ranges, spoken_words

        words = spoken_words(self._project())
        ranges = removal_ranges(words, {1}, find_pauses(words, 1_000_000), air_us=150_000)
        euh = words[1]
        self.assertEqual(ranges[0], (euh.start_us - 40_000, euh.end_us + 40_000))
        self.assertEqual(ranges[1], (words[3].end_us + 150_000, words[4].start_us - 150_000))

    def test_cuts_snap_to_the_quietest_sound(self) -> None:
        from cuvio.services.speech_edit import ENVELOPE_STEP_US, SpokenWord, refine_ranges

        energy = np.full(300, 0.5, dtype=np.float32)
        energy[48:55] = 0.01     # vrai silence de 0,48 à 0,55 s
        energy[118:124] = 0.02   # et de 1,18 à 1,24 s
        words = [SpokenWord(0, "a", 0, 450_000), SpokenWord(2, "c", 1_250_000, 1_600_000)]
        refined = refine_ranges([(420_000, 1_200_000)], energy, words)
        start, end = refined[0]
        self.assertTrue(480_000 <= start <= 550_000, start)
        self.assertTrue(1_180_000 <= end <= 1_240_000 + ENVELOPE_STEP_US, end)

    def test_translated_track_cannot_be_edited(self) -> None:
        from cuvio.services.speech_edit import can_edit_by_text

        project = self._project()
        self.assertTrue(can_edit_by_text(project)[0])
        project.subtitle_translated_from = "en"
        self.assertFalse(can_edit_by_text(project)[0])
        self.assertFalse(can_edit_by_text(Project())[0])

    def test_fillers_hint_when_asked(self) -> None:
        from cuvio.services import transcription_service as ts

        calls = []

        class Model:
            def transcribe(self, _path, **options):
                calls.append(options)
                word = SimpleNamespace(word=" euh", start=0.0, end=0.4, probability=0.9)
                return iter([SimpleNamespace(start=0, end=0.5, text="euh", words=[word])]), \
                    SimpleNamespace(language="fr", language_probability=1)

        class Export:
            def render_audio_mix(self, project, path, **_kwargs):
                Path(path).write_bytes(b"RIFF")

            def cancel(self):
                pass

        service = ts.TranscriptionService(model_directory=Path(tempfile.mkdtemp()),
                                          export_engine=Export(),
                                          model_factory=lambda *a, **k: Model())
        service.keep_fillers = True
        service.transcribe_project(Project(), language="fr")
        self.assertIn("Euh", calls[-1]["hotwords"])
        service.keep_fillers = False
        service.transcribe_project(Project(), language="fr")
        self.assertNotIn("Euh", calls[-1].get("hotwords", ""))


class ControllerTests(unittest.TestCase):
    def test_cut_words_vanish_from_subtitles_in_one_undo(self) -> None:
        from cuvio.controllers.app_controller import AppController

        QApplication.instance() or QApplication([])
        playback = mock.MagicMock()
        playback.timeline_position_us = 0
        controller = AppController(playback)
        project = controller.project
        _media(project)
        project.timeline.clips.append(TimelineClip(
            id="v", media_id="m", timeline_start_us=0, source_in_us=0, source_out_us=6 * S))
        project.subtitles = _speech([("Bonjour", 100_000), ("euh", 100_000), ("à", 100_000),
                                     ("tous", 0)])
        project.subtitle_language = "fr"
        euh = project.subtitles[0].words[1]
        self.assertTrue(controller.remove_spoken_ranges(
            [(euh.start_us - 40_000, euh.end_us + 40_000)], words=1))
        texts = [w.text for cue in project.subtitles for w in cue.words]
        self.assertEqual(texts, ["Bonjour", "à", "tous"])
        self.assertLess(project.timeline.duration_us, 6 * S)
        controller.undo()
        self.assertEqual(controller.project.timeline.duration_us, 6 * S)


class WindowTests(unittest.TestCase):
    def test_strike_words_and_apply(self) -> None:
        from PySide6.QtGui import QTextCursor

        from cuvio.ui.text_edit_window import TextEditWindow

        QApplication.instance() or QApplication([])
        project = Project()
        project.subtitle_language = "fr"
        project.subtitles = _speech([("Bonjour", 50_000), ("hum", 50_000), ("tous", 1_200_000),
                                     ("fin", 0)])
        window = TextEditWindow()
        window.set_project(project)
        window.mark_fillers()
        self.assertEqual(len(window.ranges()), 1)
        window.mark_pauses()
        self.assertEqual(len(window.ranges()), 2)
        # Sélection du premier mot puis Suppr : barré ; encore : gardé.
        cursor = window.text.textCursor()
        cursor.setPosition(0)
        cursor.setPosition(3, QTextCursor.MoveMode.KeepAnchor)
        window.text.setTextCursor(cursor)
        window.toggle_selection()
        self.assertIn(0, window._cut_words)  # noqa: SLF001
        window.toggle_selection()
        self.assertNotIn(0, window._cut_words)  # noqa: SLF001
        window.clear_marks()
        self.assertEqual(window.ranges(), [])
        self.assertIn("Rien", window.cut_label.text())


if __name__ == "__main__":
    unittest.main()
