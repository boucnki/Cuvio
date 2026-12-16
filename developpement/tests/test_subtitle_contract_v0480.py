"""V0.4.8.0 — contrat graphique des sous-titres (aucun changement visuel)."""
from __future__ import annotations

import os
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from cuvio.core.exceptions import ProjectFormatError
from cuvio.core.models import (
    SUBTITLE_STYLE_IDS,
    Project,
    SubtitleCue,
    SubtitleTrackSettings,
    SubtitleWord,
)
from cuvio.core import project_schema
from cuvio.services.transcription_service import cues_from_whisper_segments


def _legacy_payload() -> dict:
    """A project as saved by V0.4.7.x: no track settings, no words."""

    project = Project()
    project.subtitles = [SubtitleCue(0, 1_500_000, "Bonjour à tous")]
    payload = project.to_dict()
    payload.pop("subtitle_track")
    return payload


def _words(*items):
    return [SubtitleWord(text, int(a * 1e6), int(b * 1e6), 0.9) for text, a, b in items]


class LegacyProjectTests(unittest.TestCase):
    def test_old_projects_open_with_burn_in_off_and_need_no_new_feature(self) -> None:
        legacy = _legacy_payload()
        project = Project.from_dict(legacy)
        self.assertFalse(project.subtitle_track.burn_in)
        self.assertTrue(project.subtitle_track.is_default())
        saved = project.to_dict()
        self.assertNotIn("subtitle_track_v1", saved["required_features"])
        self.assertNotIn("words", saved["subtitles"][0])
        self.assertEqual(saved["subtitles"], legacy["subtitles"])

    def test_round_trip_of_settings_and_words(self) -> None:
        project = Project()
        project.subtitle_track = SubtitleTrackSettings(
            burn_in=True, style_id="karaoke", position_y_percent=70, locked=True
        )
        project.subtitles = [
            SubtitleCue(0, 1_000_000, "Salut toi", words=_words(("Salut", 0, .4), ("toi", .5, .9)))
        ]
        payload = project.to_dict()
        self.assertIn("subtitle_track_v1", payload["required_features"])
        restored = Project.from_dict(payload)
        self.assertEqual(restored.subtitle_track.to_dict(), project.subtitle_track.to_dict())
        self.assertEqual(restored.subtitles[0].words, project.subtitles[0].words)

    def test_older_build_refuses_instead_of_losing_words(self) -> None:
        project = Project()
        project.subtitles = [SubtitleCue(0, 1_000_000, "Mot", words=_words(("Mot", 0, .5)))]
        payload = project.to_dict()
        older = project_schema.SUPPORTED_PROJECT_FEATURES - {"subtitle_track_v1"}
        with mock.patch.object(project_schema, "SUPPORTED_PROJECT_FEATURES", older):
            with self.assertRaises(ProjectFormatError):
                project_schema.validate_required_features(payload)


class TrackSettingsTests(unittest.TestCase):
    def test_seventeen_styles_and_clamping(self) -> None:
        self.assertEqual(len(SUBTITLE_STYLE_IDS), 29)
        settings = SubtitleTrackSettings.from_dict(
            {"style_id": "inconnu", "position_y_percent": 400, "max_lines": 9,
             "word_timing_mode": "?"}
        )
        self.assertEqual(settings.style_id, "clean")
        self.assertEqual(settings.position_y_percent, 95.0)
        self.assertEqual(settings.max_lines, 4)
        self.assertEqual(settings.word_timing_mode, "cue")

    def test_size_follows_vertical_and_4k(self) -> None:
        settings = SubtitleTrackSettings()
        self.assertAlmostEqual(settings.scaled_font_size_px(1920, 1080), 64.0)
        self.assertAlmostEqual(settings.scaled_font_size_px(1080, 1920), 64.0)
        self.assertAlmostEqual(settings.scaled_font_size_px(2160, 3840), 128.0)


class WordTimingTests(unittest.TestCase):
    def _segments(self):
        word = lambda text, a, b: SimpleNamespace(word=f" {text}", start=a, end=b, probability=0.8)
        return [SimpleNamespace(
            start=0.0, end=3.0, text="",
            words=[word("Bonjour", 0.0, 0.4), word("à", 0.45, 0.55),
                   word("tous,", 0.6, 1.0), word("ça", 1.6, 1.8), word("va", 1.85, 2.2)],
        )]

    def test_transcription_keeps_whisper_words(self) -> None:
        cues = cues_from_whisper_segments(self._segments(), duration_us=10_000_000)
        words = [word for cue in cues for word in cue.words]
        self.assertEqual([w.text for w in words], ["Bonjour", "à", "tous,", "ça", "va"])
        self.assertEqual(words[0].start_us, 0)
        self.assertEqual(words[-1].end_us, 2_200_000)
        self.assertTrue(all(cue.words_match_text() for cue in cues))
        self.assertAlmostEqual(words[1].probability, 0.8)

    def test_timing_edit_retimes_words_and_text_edit_drops_them(self) -> None:
        cue = SubtitleCue(0, 1_000_000, "Salut toi", words=_words(("Salut", 0, .4), ("toi", .5, 1)))
        moved = cue.edited(start_us=2_000_000, end_us=4_000_000)
        self.assertEqual([(w.start_us, w.end_us) for w in moved.words],
                         [(2_000_000, 2_800_000), (3_000_000, 4_000_000)])
        # V0.4.8.4: a corrected word takes the timing of the word it replaces.
        retyped = cue.edited(text="Salut vous")
        self.assertEqual([(w.text, w.start_us, w.end_us) for w in retyped.words],
                         [("Salut", 0, 400_000), ("vous", 500_000, 1_000_000)])
        self.assertTrue(retyped.words_match_text())
        relined = cue.edited(text="Salut\ntoi")
        self.assertEqual(len(relined.words), 2)

    def test_split_follows_spoken_words_and_merge_keeps_them(self) -> None:
        cue = SubtitleCue(0, 3_000_000, "un deux trois quatre",
                          words=_words(("un", 0, .5), ("deux", .6, 1), ("trois", 1.1, 1.4),
                                       ("quatre", 2.2, 2.9)))
        first, second = cue.split_at(1_800_000)
        self.assertEqual(first.text, "un deux trois")
        self.assertEqual(second.text, "quatre")
        merged = SubtitleCue.merged([second, first])
        self.assertEqual(merged.text, "un deux trois quatre")
        self.assertEqual(len(merged.words), 4)
        self.assertEqual(merged.id, cue.id)


class ControllerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def test_settings_are_undoable_and_lock_protects_the_style(self) -> None:
        from cuvio.controllers.app_controller import AppController

        playback = mock.MagicMock()
        playback.timeline_position_us = 0
        controller = AppController(playback)
        self.assertTrue(controller.set_subtitle_track_settings(
            {"burn_in": True, "style": {"font_size_px": 80.0}}
        ))
        track = controller.project.subtitle_track
        self.assertTrue(track.burn_in)
        self.assertEqual(track.style.font_size_px, 80.0)
        self.assertEqual(track.style.font_family, "Inter")  # partial style merge
        controller.undo()
        self.assertFalse(controller.project.subtitle_track.burn_in)
        controller.redo()
        self.assertTrue(controller.project.subtitle_track.burn_in)
        controller.set_subtitle_track_settings({"locked": True})
        self.assertFalse(controller.set_subtitle_track_settings({"style_id": "block"}))
        self.assertTrue(controller.set_subtitle_track_settings({"visible": False}))
        self.assertEqual(controller.project.subtitle_track.style_id, "clean")


if __name__ == "__main__":
    unittest.main()
